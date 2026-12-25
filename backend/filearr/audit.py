"""Security audit log (Phase 6, P6-T9).

An append-only ``security_events`` trail for auth-relevant actions: login /
logout, account lifecycle (create / disable / enable / role-change / delete),
grant & group changes, lockouts, session revocation, and — opt-in — reads.

Design rules (all load-bearing):

* **Own transaction.** Every write opens its OWN ``SessionLocal`` session and
  commits independently, so an audit write is never rolled back by (nor rolls
  back) the request that triggered it.
* **Never break auth.** ``emit`` catches and logs every exception and swallows
  it. A broken audit sink must never turn a good login into a 500.
* **Secret scrub.** ``details`` is passed through a defensive recursive scrubber
  that redacts any key whose name looks like a secret (password / token / key /
  secret / cookie / authorization) before it ever reaches the row — belt-and-
  braces so a careless caller can't leak a credential into the log.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from fastapi import Request

logger = logging.getLogger("filearr.audit")

# --- event-type vocabulary (stable strings; also the audit-feed filter values) -
LOGIN_SUCCESS = "login_success"
LDAP_LOGIN = "ldap_login"
OIDC_LOGIN = "oidc_login"
LOGIN_FAILURE = "login_failure"
LOCKOUT = "lockout"
LOGOUT = "logout"
BOOTSTRAP = "bootstrap"
PASSWORD_CHANGE = "password_change"
USER_CREATED = "user_created"
USER_DISABLED = "user_disabled"
USER_ENABLED = "user_enabled"
ROLE_CHANGED = "role_changed"
USER_DELETED = "user_deleted"
GRANT_CREATED = "grant_created"
GRANT_DELETED = "grant_deleted"
GROUP_CREATED = "group_created"
GROUP_DELETED = "group_deleted"
GROUP_MEMBERSHIP_CHANGED = "group_membership_changed"
SESSION_REVOKED = "session_revoked"
PROFILE_UPDATED = "profile_updated"
SESSION_SETTINGS_CHANGED = "session_settings_changed"
# Auth-provider config edited from the console (LDAP / directory / OIDC).
AUTH_CONFIG_CHANGED = "auth_config_changed"
ROLE_CREATED = "role_created"
ROLE_UPDATED = "role_updated"
ROLE_DELETED = "role_deleted"
# An LDAP/OIDC login's group → role map would have demoted the last enabled
# admin; the current role was kept (fix wave I-4).
ROLE_DEMOTION_REFUSED = "role_demotion_refused"
SEARCH = "search"
# P11-T10 report export artifact download (data-exfiltration-shaped; audited
# unconditionally, mirroring the transfer download carve-out).
REPORT_EXPORT_DOWNLOADED = "report_export_downloaded"
# BK-T3 in-app backup bundle download. The most exfiltration-shaped action the
# API offers — one request carries the entire catalogue, every user_metadata
# edit and every alert-channel ciphertext — so it is audited unconditionally,
# on the same reasoning as the export/transfer downloads above.
BACKUP_DOWNLOADED = "backup_downloaded"
# P5-T1 distributed-agent enrollment (fleet trust root)
AGENT_TOKEN_MINTED = "agent_token_minted"
AGENT_TOKEN_REVOKED = "agent_token_revoked"
AGENT_REGISTERED = "agent_registered"
AGENT_CERT_BOUND = "agent_cert_bound"
AGENT_CERT_REBOUND = "agent_cert_rebound"
# P5-T2 (central half): step-ca JWK one-time token minted at register / re-issue
# (records agent_id + jti only -- NEVER the token itself).
AGENT_CA_OTT_MINTED = "agent_ca_ott_minted"
AGENT_REVOKED = "agent_revoked"
# Hard delete (?purge=true): the cleanup path for failed-enrollment pending rows
# and data-free decommissions. Refused while libraries/items reference the agent.
AGENT_DELETED = "agent_deleted"
# P5-T5 full-manifest reconciliation sweep (records agent_id + the anti-join
# counters on a mismatch finish, or the in-sync status on a start-match).
AGENT_RECONCILED = "agent_reconciled"
# W6-D2 agent configuration groups (remote configuration), unified in P13.
# Create/update/delete record the group id + name (delete also records the member
# count that lost the group); assign records the agent + old/new membership. The
# settings/policy bodies are NEVER recorded. installer_config_issued records an
# installer-sidecar mint (token hash + config groups only — never the raw
# enrollment token).
AGENT_CONFIG_GROUP_CREATED = "agent_config_group_created"
AGENT_CONFIG_GROUP_UPDATED = "agent_config_group_updated"
AGENT_CONFIG_GROUP_DELETED = "agent_config_group_deleted"
# P8 I19: the whole non-system group order was replaced in one transaction
# (records the ordered ids + each group's old/new priority — one entry, not one
# per group).
AGENT_CONFIG_GROUPS_REORDERED = "agent_config_groups_reordered"
# P13: an agent's group MEMBERSHIP was replaced (records the agent + the old/new
# group id sets). Keeps its historic event name — the trail is continuous with
# the pre-P13 single-group assignment it generalises.
AGENT_CONFIG_GROUP_ASSIGNED = "agent_config_group_assigned"
# P13 versioned configuration history: a new immutable snapshot was published for
# one group (records group + per-group version + generation + whether it went
# live immediately or behind a rollout; NEVER the document body).
AGENT_CONFIG_VERSION_PUBLISHED = "agent_config_version_published"
# P13 phased rollouts, replacing the release canary. Created/promoted/cancelled
# are operator actions; completed is stamped by the worker tick when the last
# (100%) tier lands. All record group + rollout id + tier only.
AGENT_CONFIG_ROLLOUT_CREATED = "agent_config_rollout_created"
AGENT_CONFIG_ROLLOUT_PROMOTED = "agent_config_rollout_promoted"
AGENT_CONFIG_ROLLOUT_CANCELLED = "agent_config_rollout_cancelled"
AGENT_CONFIG_ROLLOUT_COMPLETED = "agent_config_rollout_completed"
# Phased binary-release rollouts (roadmap §23, 2026-08-19).
AGENT_RELEASE_ROLLOUT_CREATED = "agent_release_rollout_created"
AGENT_RELEASE_ROLLOUT_PROMOTED = "agent_release_rollout_promoted"
AGENT_RELEASE_ROLLOUT_CANCELLED = "agent_release_rollout_cancelled"
AGENT_RELEASE_ROLLOUT_COMPLETED = "agent_release_rollout_completed"
# 2026-08-10: an operator renamed an enrolled agent via PATCH /agents/{id}.
# (Until P13 this endpoint also moved an agent between rollout groups; that
# column is gone — membership is edited via PUT /agents/{id}/config-groups,
# audited as agent_config_group_assigned.)
AGENT_UPDATED = "agent_updated"
AGENT_INSTALLER_CONFIG_ISSUED = "agent_installer_config_issued"
# P10-T1 on-demand agent command primitive (admin enqueue/cancel; NOT per-poll)
AGENT_COMMAND_ENQUEUED = "agent_command_enqueued"
AGENT_COMMAND_CANCELLED = "agent_command_cancelled"
# P10-T9 verification data-access: a completed rehash_check reads the file's full
# CONTENT on the agent (records kind + item/agent + outcome incl. any hash-mismatch
# correction). Audited UNCONDITIONALLY (regardless of FILEARR_AUDIT_READS) like the
# transfer download — bytes read off another machine (R2). A stat_check is a
# metadata-only existence probe and is NOT audited here.
AGENT_VERIFY_COMPLETED = "agent_verify_completed"
# P10-T5 staging integrity verification: a staged file whose hash/size disagrees
# with the catalog (records expected vs computed; the bytes are never served).
AGENT_TRANSFER_VERIFY_FAILED = "agent_transfer_verify_failed"
# P10-T13 RBAC-gated transfer API. Retrieve initiation + the completed download
# are audited UNCONDITIONALLY (bytes leaving the system, R2 / brief §4), i.e.
# regardless of FILEARR_AUDIT_READS. Cancel records the operator teardown.
AGENT_TRANSFER_INITIATED = "agent_transfer_initiated"
AGENT_TRANSFER_DOWNLOADED = "agent_transfer_downloaded"
AGENT_TRANSFER_CANCELLED = "agent_transfer_cancelled"
AGENT_SHARE_MAP_CREATED = "agent_share_map_created"
AGENT_SHARE_MAP_UPDATED = "agent_share_map_updated"
AGENT_SHARE_MAP_DELETED = "agent_share_map_deleted"
# P5-T7 signed update manifest: an operator uploads a release (records the
# version + artifact count only, never the artifacts). P13 removed the
# canary->general promote action along with release staging, and with it the
# former agent_release_promoted event.
AGENT_RELEASE_UPLOADED = "agent_release_uploaded"
# 2026-08-05: an operator queues a self_update command for one agent from the
# console (records agent_id + target/current versions only).
AGENT_UPDATE_TRIGGERED = "agent_update_triggered"
# FIX-15 operator repair action: force-clearing a stuck ScanRun terminal.
SCAN_FORCE_CLEARED = "scan_force_cleared"
# W9 targeted (file / directory, optionally recursive) rescan trigger. Records the
# library + the rel path + recursion mode + whether it coalesced onto an in-flight
# scan of the same scope. A write-scoped, automation-facing action worth auditing.
SCAN_TARGETED = "scan_targeted"
# Sonarr/Radarr/Lidarr connections: admin changes only, not the messages received.
CHANGE_WARNING_CHECKED = "change_warning_checked"
DAMAGED_FILES_CHECKED = "damaged_files_checked"
MISSING_REMOVED = "missing_removed"
MISSING_REMOVAL_UNDONE = "missing_removal_undone"
IMPORT_CONNECTION_CREATED = "import_connection_created"
IMPORT_CONNECTION_UPDATED = "import_connection_updated"
IMPORT_CONNECTION_KEY_REPLACED = "import_connection_key_replaced"
IMPORT_CONNECTION_DELETED = "import_connection_deleted"
# W8-A File Extension Similarity Taxonomy edits (admin CRUD). Each records the
# affected category/group key or extension + the new taxonomy version; never the
# whole taxonomy body.
TAXONOMY_CATEGORY_CREATED = "taxonomy_category_created"
TAXONOMY_CATEGORY_UPDATED = "taxonomy_category_updated"
TAXONOMY_CATEGORY_DELETED = "taxonomy_category_deleted"
TAXONOMY_GROUP_CREATED = "taxonomy_group_created"
TAXONOMY_GROUP_UPDATED = "taxonomy_group_updated"
TAXONOMY_GROUP_DELETED = "taxonomy_group_deleted"
TAXONOMY_EXTENSION_ADDED = "taxonomy_extension_added"
TAXONOMY_EXTENSION_REMOVED = "taxonomy_extension_removed"
TAXONOMY_SEED_SYNCED = "taxonomy_seed_synced"
# P2-T7 exclusion preset bundles as data (2026-08-19).
PRESET_CREATED = "preset_created"
PRESET_UPDATED = "preset_updated"
PRESET_DELETED = "preset_deleted"
# LLM facade (M1/M3). The key id rides in details["key_id"] — an ApiKey uuid
# must NEVER go into principal_id (FK to principals; the insert would fail and
# emit() swallows it). Uppercase values match what llm_keys shipped emitting.
LLM_TOOL_CALL = "LLM_TOOL_CALL"
LLM_TOOL_WRITE = "LLM_TOOL_WRITE"
LLM_KEY_MINTED = "LLM_KEY_MINTED"
LLM_KEY_REVOKED = "LLM_KEY_REVOKED"
# Ordinary (read/write/admin) API keys, admin-minted (2026-08-17).
API_KEY_MINTED = "API_KEY_MINTED"
# P6-T10 service accounts (2026-08-19).
SERVICE_ACCOUNT_CREATED = "service_account_created"
SERVICE_ACCOUNT_UPDATED = "service_account_updated"
SERVICE_ACCOUNT_DELETED = "service_account_deleted"
API_KEY_REVOKED = "API_KEY_REVOKED"

#: The complete vocabulary above, for the audit-feed filter (P8 I13,
#: ``GET /audit/event-types``). Derived from the module's constants so a new
#: event type is listed the moment it is declared — declare every event type
#: here as an UPPER_CASE string constant.
EVENT_TYPES: tuple[str, ...] = tuple(
    sorted(
        {
            v
            for k, v in dict(globals()).items()
            if k.isupper() and not k.startswith("_") and isinstance(v, str)
        }
    )
)

_SECRET_SUBSTRINGS = (
    "password",
    "passwd",
    "secret",
    "token",
    "apikey",
    "api_key",
    "authorization",
    "cookie",
    "credential",
    "private",
    "session_hash",
)

_UA_MAX = 512
_USERNAME_MAX = 256


def _scrub(value: Any) -> Any:
    """Recursively redact secret-looking keys from a details payload."""
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            kl = str(k).lower()
            if any(s in kl for s in _SECRET_SUBSTRINGS):
                out[str(k)] = "__redacted__"
            else:
                out[str(k)] = _scrub(v)
        return out
    if isinstance(value, (list, tuple)):
        return [_scrub(v) for v in value]
    return value


def actor_id(request: Request | None) -> str | None:
    """The acting principal's uuid parsed from ``request.state.actor`` (set to
    ``principal:<uuid>`` by the auth gate), or ``None`` for an API-key / anon
    actor (whose identifier is recorded in ``details`` instead)."""
    if request is None:
        return None
    actor = getattr(request.state, "actor", None)
    if isinstance(actor, str) and actor.startswith("principal:"):
        return actor.split(":", 1)[1]
    return None


async def emit(
    event_type: str,
    *,
    request: Request | None = None,
    principal_id: str | uuid.UUID | None = None,
    username_attempted: str | None = None,
    details: dict | None = None,
) -> None:
    """Write one security event (own transaction; never raises)."""
    try:
        from filearr import db
        from filearr.models import SecurityEvent

        ip: str | None = None
        ua: str | None = None
        if request is not None:
            from filearr.ratelimit import client_ip

            ip = client_ip(request)
            ua = request.headers.get("user-agent")
            if ua and len(ua) > _UA_MAX:
                ua = ua[:_UA_MAX]

        pid: uuid.UUID | None = None
        if principal_id is not None:
            pid = (
                principal_id
                if isinstance(principal_id, uuid.UUID)
                else uuid.UUID(str(principal_id))
            )

        uname = username_attempted
        if uname is not None and len(uname) > _USERNAME_MAX:
            uname = uname[:_USERNAME_MAX]

        row = SecurityEvent(
            event_type=event_type,
            principal_id=pid,
            username_attempted=uname or None,
            ip=ip,
            user_agent=ua,
            details=_scrub(details) if details else None,
        )
        async with db.SessionLocal() as s:
            s.add(row)
            await s.commit()
    except Exception:  # noqa: BLE001 — audit must never break the auth path
        logger.warning("audit emit failed for event_type=%s", event_type, exc_info=True)
