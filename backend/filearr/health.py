"""What needs the operator's attention, in one answer (the console's Health page).

Each check reads state the server already has and returns one verdict:

* ``ok``       nothing to do
* ``warn``     look at it when convenient
* ``problem``  something is not working
* ``unknown``  the check itself could not run: never shown as ``ok``

A check that is ``warn`` or ``problem`` lists its findings, each with what happened,
since when, and what to do about it. Every check runs on its own session under its
own time limit, so one slow or broken check costs only its own line.

The nav bar of every open console asks for this, so the API serves it from a
:class:`~filearr.swrcache.SWRCache`.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from filearr.config import get_settings
from filearr.errors import sanitize_error

log = logging.getLogger("filearr.health")

OK = "ok"
WARN = "warn"
PROBLEM = "problem"
UNKNOWN = "unknown"
_SEVERITY = {OK: 0, UNKNOWN: 1, WARN: 2, PROBLEM: 3}

CHECK_TIMEOUT_S = 10.0
#: An agent offline this long is more than a laptop that was closed for a few days.
OFFLINE_PROBLEM = timedelta(days=7)
#: A scheduled run this late has been missed, not delayed.
SCHEDULE_GRACE = timedelta(hours=6)
BACKUP_MAX_AGE = timedelta(days=7)
#: Some files can never be read (damaged, encrypted), so a few errors are normal.
FILE_ERRORS_MIN = 100
FILE_ERRORS_SHARE = 0.01
DRIFT_MIN = 1000
DRIFT_SHARE = 0.01


@dataclass
class Finding:
    status: str
    text: str
    detail: str = ""
    since: datetime | None = None
    #: A finding that stays until someone marks this ``change_warnings`` row as checked.
    warning_id: str | None = None
    #: Where "Mark as checked" posts to (relative to /api/v1), when it has the button.
    checked_url: str | None = None


@dataclass
class Check:
    key: str
    title: str
    summary: str
    findings: list[Finding] = field(default_factory=list)
    unknown: bool = False

    @property
    def status(self) -> str:
        if self.unknown:
            return UNKNOWN
        return max((f.status for f in self.findings), key=_SEVERITY.__getitem__, default=OK)

    def as_dict(self) -> dict:
        return {
            "key": self.key,
            "title": self.title,
            "status": self.status,
            "summary": self.summary,
            "findings": [
                {
                    "status": f.status,
                    "text": f.text,
                    "detail": f.detail,
                    "since": f.since.isoformat() if f.since else None,
                    "warning_id": f.warning_id,
                    "checked_url": f.checked_url,
                }
                for f in sorted(self.findings, key=lambda f: -_SEVERITY[f.status])
            ],
        }


def _n(count: int, one: str, many: str) -> str:
    return f"{count:,} {one if count == 1 else many}"


async def check_agents(session: AsyncSession, now: datetime) -> Check | None:
    from filearr.models import Agent, AgentReplicationLog
    from filearr.tasks.agentmon import _health_time

    settings = get_settings()
    if not settings.agents_enabled:
        return None
    newest = (
        select(AgentReplicationLog.applied_at)
        .where(AgentReplicationLog.agent_id == Agent.id)
        .order_by(AgentReplicationLog.seq_no.desc())
        .limit(1)
        .correlate(Agent)
        .scalar_subquery()
    )
    rows = (
        await session.execute(
            select(Agent, newest)
            .where(Agent.cert_fingerprint.is_not(None), Agent.revoked_at.is_(None))
            .order_by(Agent.name)
        )
    ).all()
    offline_after = timedelta(seconds=settings.agent_offline_alert_seconds)
    stall_after = timedelta(seconds=settings.agent_replication_stall_alert_seconds)
    found: list[Finding] = []
    for agent, applied_at in rows:
        health = agent.health if isinstance(agent.health, dict) else {}
        seen = agent.last_seen_at
        if seen is None or now - seen >= offline_after:
            since = seen or agent.created_at
            if now - since < offline_after:
                continue  # just enrolled
            found.append(
                Finding(
                    PROBLEM if now - since >= OFFLINE_PROBLEM else WARN,
                    f"{agent.name} is offline" if seen else f"{agent.name} has never called in",
                    "Its files are not being updated. If the machine is on, its certificate may "
                    'have expired: run "filearr-agent reissue" there. If the machine is gone, '
                    "revoke the agent.",
                    since,
                )
            )
            continue
        failing = _health_time(health, "cert_renew_failing_since")
        if failing is not None:
            end = _health_time(health, "cert_not_after")
            soon = end is not None and end - now < timedelta(
                seconds=settings.agent_cert_alert_seconds
            )
            found.append(
                Finding(
                    PROBLEM if soon else WARN,
                    f"{agent.name} cannot renew its certificate",
                    "It goes offline when the certificate expires. Check that it can reach the "
                    "certificate server.",
                    failing,
                )
            )
        rejected = health.get("update_rejected")
        if isinstance(rejected, dict) and isinstance(rejected.get("version"), str):
            found.append(
                Finding(
                    WARN,
                    f"{agent.name} undid its update to {sanitize_error(rejected['version'])}",
                    sanitize_error(rejected.get("reason") or ""),
                )
            )
        quiet_since = max(t for t in (applied_at, agent.last_reconcile_at, agent.created_at) if t)
        if now - quiet_since >= stall_after:
            found.append(
                Finding(
                    WARN,
                    f"{agent.name} is online but sends no changes",
                    "Its part of the catalog may be out of date. Check its logs.",
                    quiet_since,
                )
            )
    if not rows:
        summary = "No agents are enrolled."
    elif not found:
        summary = f"{_n(len(rows), 'agent is', 'agents are')} working."
    else:
        summary = f"{_n(len(rows), 'agent', 'agents')} enrolled."
    return Check("agents", "Agents", summary, found)


async def check_scans(session: AsyncSession, now: datetime) -> Check:
    from filearr import maintmode
    from filearr.models import Library, ScanRun
    from filearr.schedule import due_occurrence

    libraries = (
        (
            await session.execute(
                select(Library)
                .where(Library.enabled.is_(True), Library.source_agent_id.is_(None))
                .order_by(Library.name)
            )
        )
        .scalars()
        .all()
    )
    paused = await maintmode.is_active(session)
    found: list[Finding] = []
    for lib in libraries:
        runs = (
            await session.execute(
                select(ScanRun.status, ScanRun.started_at, ScanRun.stats)
                .where(ScanRun.library_id == lib.id, ScanRun.rel_path.is_(None))
                .order_by(ScanRun.started_at.desc())
                .limit(10)
            )
        ).all()
        running = any(r.status in ("running", "stopping") for r in runs)
        done = [r for r in runs if r.status not in ("running", "stopping")]
        if done and done[0].status == "failed":
            failed = 0
            for r in done:
                if r.status != "failed":
                    break
                failed += 1
            error = sanitize_error((done[0].stats or {}).get("error") or "")
            times = "" if failed == 1 else f" {failed} times in a row"
            found.append(
                Finding(
                    PROBLEM,
                    f"The scan of {lib.name} failed{times}",
                    error,
                    done[0].started_at,
                )
            )
        # Without a first run there is no telling when the schedule was set.
        if lib.scan_cron and lib.last_cron_fired_at and not running and not paused:
            missed = due_occurrence(lib.scan_cron, now - SCHEDULE_GRACE, lib.last_cron_fired_at)
            if missed is not None:
                found.append(
                    Finding(
                        WARN,
                        f"The scheduled scan of {lib.name} did not start",
                        "Check that the worker is running.",
                        missed,
                    )
                )
    if not libraries:
        summary = "This server has no libraries to scan."
    else:
        summary = f"{_n(len(libraries), 'library', 'libraries')} scanned by this server."
    return Check("scans", "Scans", summary, found)


async def check_changes(session: AsyncSession, now: datetime) -> Check:
    from filearr.change_watch import describe
    from filearr.models import ChangeWarning, Item, ItemStatus, Library

    rows = (
        await session.execute(
            select(ChangeWarning, Library.name)
            .join(Library, Library.id == ChangeWarning.library_id)
            .where(ChangeWarning.checked_at.is_(None))
            .order_by(Library.name)
        )
    ).all()
    found = [
        Finding(
            PROBLEM if w.severity == PROBLEM else WARN,
            *describe(name, w.facts),
            w.created_at,
            str(w.id),
            f"/system/change-warnings/{w.id}/checked",
        )
        for w, name in rows
    ]
    summary = "Waiting for someone to look." if found else "No scan found very many at once."
    # Not a warning: whether to remove them is a decision, and it can wait.
    gone = await session.scalar(
        select(func.count()).where(
            Item.status == ItemStatus.missing,
            Item.sidecar_of.is_(None),
            Item.missing_since < now - LONG_MISSING,
        )
    )
    if gone:
        summary += (
            f" {_n(gone, 'file has', 'files have')} been missing for over "
            f"{LONG_MISSING.days} days; Browse can remove them from the catalog."
        )
    return Check("changes", "Unusual changes", summary, found)


#: Missing for longer than this: probably gone for good.
LONG_MISSING = timedelta(days=30)

#: Paths shown per library on the Health page.
DAMAGE_EXAMPLES = 5


async def check_damage(session: AsyncSession, now: datetime) -> Check:
    from filearr import app_settings
    from filearr.alerts.ops import file_damage_message, file_first_check_message
    from filearr.file_check import coverage_text
    from filearr.models import DamagedFile, Item, ItemStatus, Library

    checked = (
        await session.execute(select(func.count()).where(Library.verify_files.is_(True)))
    ).scalar_one()
    if not checked:
        return Check("damage", "Changed file contents", "No library is checked.")
    rows = (
        await session.execute(
            select(
                Library.id, Library.name, DamagedFile.rel_path, DamagedFile.found_at,
                DamagedFile.first_check,
            )
            .join(DamagedFile, DamagedFile.library_id == Library.id)
            # A new size or date: someone edited the file, and the scan takes over.
            .join(Item, (Item.id == DamagedFile.item_id)
                  & (Item.size == DamagedFile.size) & (Item.mtime == DamagedFile.mtime))
            .where(
                DamagedFile.checked_at.is_(None),
                Library.verify_files.is_(True),
                Item.status == ItemStatus.active,
            )
            .order_by(Library.name, DamagedFile.rel_path)
        )
    ).all()
    groups: dict = {}
    for lib_id, name, rel, found_at, first in rows:
        entry = groups.setdefault(
            (lib_id, first), {"name": name, "paths": [], "since": found_at}
        )
        entry["paths"].append(rel)
        entry["since"] = min(entry["since"], found_at)
    found = []
    for (lib_id, first), e in groups.items():
        shown = e["paths"][:DAMAGE_EXAMPLES]
        more = len(e["paths"]) - len(shown)
        detail = "\n".join(shown) + (f"\nand {more:,} more" if more else "")
        if first:
            detail += (
                "\nTheir stored checksum may be of an earlier version. Open the files: if "
                "they are fine, mark as checked. If one is damaged, restore a good copy and "
                "let the next check read it before you mark it."
            )
        else:
            detail += (
                "\nRestore a good copy and the next check clears this, or mark as checked "
                "to accept the new contents."
            )
        message = file_first_check_message if first else file_damage_message
        found.append(
            Finding(
                WARN if first else PROBLEM,
                message(len(e["paths"]), [e["name"]]),
                detail,
                e["since"],
                checked_url=f"/system/damaged-files/{lib_id}/checked?first={str(first).lower()}",
            )
        )
    summary = "Waiting for someone to look." if found else "No changed contents found."
    coverage = await app_settings.get_value(session, app_settings.KEY_FILE_CHECK_COVERAGE)
    if coverage:
        summary += f" {coverage_text(coverage)}"
    return Check("damage", "Changed file contents", summary, found)


async def check_files(session: AsyncSession, now: datetime) -> Check:
    from filearr.errors import extract_error_counts_by_library
    from filearr.models import Item, ItemStatus, Library

    errors = {k: v for k, v in (await extract_error_counts_by_library(session)).items() if v}
    found: list[Finding] = []
    suspects = [k for k, v in errors.items() if v >= FILE_ERRORS_MIN]
    if suspects:
        totals = (
            await session.execute(
                select(Library.id, Library.name, func.count(Item.id))
                .join(Item, Item.library_id == Library.id)
                .where(Library.id.in_(suspects), Item.status == ItemStatus.active)
                .group_by(Library.id, Library.name)
                .order_by(Library.name)
            )
        ).all()
        for lib_id, name, total in totals:
            bad = errors[str(lib_id)]
            if bad >= total * FILE_ERRORS_SHARE:
                found.append(
                    Finding(
                        WARN,
                        f"{_n(bad, 'file', 'files')} in {name} could not be read",
                        f"That is {min(1.0, bad / total):.0%} of the library, more than the odd "
                        "damaged file. The library's Diagnose window lists them with the reasons.",
                    )
                )
    total_bad = sum(errors.values())
    if total_bad:
        summary = f"{_n(total_bad, 'file', 'files')} could not be read in full."
    else:
        summary = "Every file could be read."
    return Check("files", "File reading", summary, found)


async def check_worker(session: AsyncSession, now: datetime) -> Check:
    from filearr import maintmode
    from filearr.maintenance import maintenance_status

    queue = await session.execute(text("SELECT to_regclass('procrastinate_workers')"))
    if queue.scalar() is None:
        return Check("worker", "Background work", "The job queue is not set up yet.", unknown=True)
    alive = (
        await session.execute(
            text(
                "SELECT count(*) FROM procrastinate_workers "
                "WHERE last_heartbeat >= now() - make_interval(secs => :hb)"
            ),
            {"hb": get_settings().job_stall_heartbeat_seconds},
        )
    ).scalar_one()
    found: list[Finding] = []
    if not alive:
        found.append(
            Finding(
                PROBLEM,
                "The worker is not running",
                "Scans, reading of new files and nightly tasks are all waiting. Start the worker "
                "container and check its log.",
            )
        )
    mode = await maintmode.get_state(session)
    if mode["active"]:
        started = mode["started_at"]
        found.append(
            Finding(
                WARN,
                "Maintenance mode is on",
                "Scheduled scans and nightly tasks are paused until it is turned off on the Jobs "
                "page.",
                datetime.fromisoformat(started) if started else None,
            )
        )
    for task in await maintenance_status(session):
        last = task["last_run"]
        if last and last["status"] == "failed":
            found.append(
                Finding(
                    WARN,
                    f"The last run of “{task['title']}” failed",
                    "The Jobs page shows the error.",
                    datetime.fromisoformat(last["at"]) if last["at"] else None,
                )
            )
    summary = "The worker is running." if alive else "Nothing is being processed."
    return Check("worker", "Background work", summary, found)


async def check_search(session: AsyncSession, now: datetime) -> Check:
    from filearr.meili_stats import meili_snapshot

    snap = await meili_snapshot(session)
    if not snap["healthy"]:
        return Check(
            "search",
            "Search",
            "Search does not answer.",
            [
                Finding(
                    PROBLEM,
                    "The search server cannot be reached",
                    "Searching does not work. No data is lost: the index is rebuilt from the "
                    "database. Check the Meilisearch container.",
                )
            ],
        )
    found: list[Finding] = []
    active, drift = snap["postgres_active"], snap["drift"] or 0
    if abs(drift) > max(DRIFT_MIN, active * DRIFT_SHARE):
        what = "are missing from" if drift > 0 else "too many are in"
        found.append(
            Finding(
                WARN,
                f"{_n(abs(drift), 'file', 'files')} {what} search",
                "Normal during a large scan. The nightly check repairs the rest.",
            )
        )
    if snap["failed_tasks"]:
        last = snap["last_failed_task"] or {}
        found.append(
            Finding(
                WARN,
                f"The search server refused {_n(snap['failed_tasks'], 'update', 'updates')} "
                "in the last 24 hours",
                sanitize_error(last.get("message") or ""),
            )
        )
    count = snap["document_count"]
    summary = "Search works." if count is None else f"{_n(count, 'file', 'files')} searchable."
    return Check("search", "Search", summary, found)


async def check_storage(session: AsyncSession, now: datetime) -> Check:
    from filearr import diskguard
    from filearr.api.system import disk_snapshot

    disk = await disk_snapshot()
    paths = disk["paths"]
    if not paths:
        return Check("storage", "Storage", "Free space could not be read.", unknown=True)
    found = [
        Finding(
            PROBLEM if p["status"] == diskguard.CRITICAL else WARN,
            f"{p['label']} is running out of space",
            f"{p['free'] / diskguard.GB:,.1f} GB free ({p['pct_free']:.0f}%) on {p['path']}.",
        )
        for p in paths
        if p["status"] != diskguard.OK
    ]
    least = min(paths, key=lambda p: p["pct_free"])
    return Check(
        "storage",
        "Storage",
        f"The fullest disk has {least['free'] / diskguard.GB:,.0f} GB free "
        f"({least['pct_free']:.0f}%).",
        found,
    )


async def check_backups(session: AsyncSession, now: datetime) -> Check:
    from filearr import backup
    from filearr.maintenance import maintenance_status
    from filearr.schedule import due_occurrence

    bundles = await asyncio.to_thread(backup.list_bundles, get_settings())
    made = [datetime.fromisoformat(b["created_at"]) for b in bundles if b["created_at"]]
    newest = max((t if t.tzinfo else t.replace(tzinfo=UTC) for t in made), default=None)
    note = "Copy .env and the step-ca volume yourself: these backups cannot include them."
    if newest is None:
        return Check(
            "backups",
            "Backups",
            "No backup has been made from the console.",
            [
                Finding(
                    WARN,
                    "There is no backup here",
                    "Set a schedule for it on the Jobs page. A backup made on the host with "
                    "scripts/backup.sh is not visible to this check.",
                )
            ],
        )
    task = next(
        (
            t
            for t in await maintenance_status(session)
            if t["key"] == "backup_now" and t["enabled"]
        ),
        None,
    )
    cron = task and task["cron"]
    found: list[Finding] = []
    missed = cron and not task["settling"] and due_occurrence(
        cron, now - SCHEDULE_GRACE,
        # A time that was changed since then was not missed before the change.
        max(newest, task["changed_at"] or newest), max_catchup_minutes=31 * 24 * 60,
        tz=ZoneInfo(task["timezone"]),
    )
    if missed:
        found.append(
            Finding(WARN, "The scheduled backup was not made", "See the Jobs page.", missed)
        )
    elif not cron and now - newest > BACKUP_MAX_AGE:
        found.append(
            Finding(WARN, "The newest backup is old", "Set a schedule on the Jobs page.", newest)
        )
    return Check(
        "backups", "Backups", f"{_n(len(bundles), 'backup', 'backups')} kept. {note}", found
    )


async def check_keys(session: AsyncSession, now: datetime) -> Check:
    from filearr import keyguard

    result = await keyguard.check_all(session)
    found = [Finding(PROBLEM, "A key has changed", r) for r in keyguard.mismatches(result).values()]
    failed = any(v.get("state") == "unknown" for v in result.values())
    if failed and not found:
        return Check("keys", "Encryption keys", "The keys could not be checked.", unknown=True)
    summary = "Stored secrets may be unreadable." if found else "The keys match the stored data."
    return Check("keys", "Encryption keys", summary, found)


async def check_alerts(session: AsyncSession, now: datetime) -> Check:
    from filearr.alerts import ops
    from filearr.models import AlertChannel, AlertEvent, AlertRule, AlertRuleChannel

    settings = get_settings()
    wanted = {ops.SCAN_FAILED_EVENT: "failed scans", ops.LOW_SPACE_EVENT: "low disk space",
              ops.MASS_CHANGE_EVENT: "unusual changes"}
    if settings.agents_enabled:
        wanted[ops.AGENT_OFFLINE_EVENT] = "offline agents"
    rows = (
        await session.execute(
            select(AlertRule.event_types)
            .join(AlertRuleChannel, AlertRuleChannel.rule_id == AlertRule.id)
            .join(AlertChannel, AlertChannel.id == AlertRuleChannel.channel_id)
            .where(
                AlertRule.is_system.is_(True),
                AlertRule.enabled.is_(True),
                AlertChannel.enabled.is_(True),
            )
        )
    ).scalars()
    covered = {e for events in rows for e in events}
    silent = [label for event, label in wanted.items() if event not in covered]
    found: list[Finding] = []
    if silent:
        found.append(
            Finding(
                WARN,
                f"Nobody is told about {', '.join(silent)}",
                "Turn on the matching system rules on the Alerts page and give them a channel.",
            )
        )
    undelivered, last_at = (
        await session.execute(
            select(func.count(), func.max(AlertEvent.occurred_at)).where(
                AlertEvent.delivered.is_(False),
                AlertEvent.delivery_attempts >= settings.alert_max_delivery_attempts,
                AlertEvent.occurred_at >= now - timedelta(days=7),
            )
        )
    ).one()
    if undelivered:
        found.append(
            Finding(
                PROBLEM,
                f"{_n(undelivered, 'alert', 'alerts')} could not be delivered this week",
                "The Alerts page shows why, and can send a test.",
                last_at,
            )
        )
    summary = "Alerts are on." if not silent else "Some important alerts are off."
    return Check("alerts", "Alerts", summary, found)


CheckFn = Callable[[AsyncSession, datetime], Awaitable[Check | None]]
CHECKS: list[tuple[str, str, CheckFn]] = [
    ("worker", "Background work", check_worker),
    ("search", "Search", check_search),
    ("scans", "Scans", check_scans),
    ("changes", "Unusual changes", check_changes),
    ("agents", "Agents", check_agents),
    ("storage", "Storage", check_storage),
    ("backups", "Backups", check_backups),
    ("files", "File reading", check_files),
    ("damage", "Changed file contents", check_damage),
    ("alerts", "Alerts", check_alerts),
    ("keys", "Encryption keys", check_keys),
]


async def _run_one(key: str, title: str, fn: CheckFn, now: datetime) -> Check | None:
    from filearr import db

    async def run() -> Check | None:
        async with db.SessionLocal() as session:
            # The server stops the query too; a cancelled client alone would not.
            await session.execute(
                text("SELECT set_config('statement_timeout', :ms, true)"),
                {"ms": str(int(CHECK_TIMEOUT_S * 1000))},
            )
            return await fn(session, now)

    try:
        return await asyncio.wait_for(run(), timeout=CHECK_TIMEOUT_S + 2)
    except Exception as exc:  # noqa: BLE001 - one broken check must not hide the others
        log.warning("health check %s could not run: %s", key, exc, exc_info=True)
        why = "it took too long" if isinstance(exc, TimeoutError) else sanitize_error(exc)
        return Check(key, title, f"This could not be checked: {why}", unknown=True)


async def run_checks(now: datetime | None = None) -> dict:
    """Every check, worst first, with the number of findings for the nav badge."""
    now = now or datetime.now(UTC)
    results = [
        c for key, title, fn in CHECKS if (c := await _run_one(key, title, fn, now)) is not None
    ]
    results.sort(key=lambda c: -_SEVERITY[c.status])  # stable: equal ones keep their order
    return {
        "status": max((c.status for c in results), key=_SEVERITY.__getitem__, default=OK),
        "attention": sum(len(c.findings) for c in results),
        "checks": [c.as_dict() for c in results],
    }
