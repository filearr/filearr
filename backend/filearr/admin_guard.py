"""Lock-out guard: at least one enabled admin-scope principal must remain (P8 I7).

"Admin" means a principal whose role carries the ``admin`` SCOPE (the builtin
``admin`` role or any custom role granted it), resolved from the ``roles`` table
rather than the literal role name, and which is not disabled. Any principal
on an admin-scope role counts, whatever its kind; in practice that is users
(service accounts are created as ``viewer`` and cannot be promoted, see
api/service_accounts.py).

LDAP/OIDC logins re-apply the directory's group → role map at every login;
they consult :func:`role_change_leaves_no_admin` and keep the current role
(with a warning + ``role_demotion_refused`` audit event) instead of demoting
the last admin over a mapping typo (fix wave I-4).

The guard refuses a change only when it would take the count from non-zero to
zero, so an instance that has no admin yet (auth off, pre-bootstrap) is never
wedged by an unrelated edit. The full candidate set (target included) is locked
``FOR UPDATE`` in id order so two concurrent demotions of the last two admins
serialise — one gets 409 — instead of both passing or deadlocking.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Iterable

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from filearr.models import Principal, RoleDef

logger = logging.getLogger("filearr.admin_guard")

LAST_ADMIN_MESSAGE = (
    "This change would leave no enabled account with the admin scope. "
    "Give another account an admin role first."
)


def coded_error(http_status: int, code: str, message: str, **extra) -> HTTPException:
    """An ``HTTPException`` whose ``detail`` is ``{code, message, ...extra}`` —
    the structured shape the console renders beside the action (P8)."""
    return HTTPException(http_status, {"code": code, "message": message, **extra})


async def admin_role_names(session: AsyncSession) -> set[str]:
    """Names of every role whose scopes include ``admin``. The builtin ``admin``
    is always included (its admin scope is undroppable, see api/roles.py)."""
    rows = await session.execute(select(RoleDef.name).where(RoleDef.scopes.any("admin")))
    return {r for (r,) in rows.all()} | {"admin"}


async def _lock_enabled_admins(
    session: AsyncSession, roles: Iterable[str]
) -> list[tuple[uuid.UUID, str]]:
    """``(id, role)`` of every enabled principal on ``roles``, locked ``FOR UPDATE``
    in stable ``ORDER BY id``.

    The WHOLE candidate set is locked in one statement — the change's own target
    included — and callers filter in Python. Locking "everyone but the target"
    let two admins demoting each other each hold their own row and wait on the
    other's (a deadlock → 500); with one id-ordered lock set the second
    transaction queues behind the first and then sees the committed demotion
    (→ 409 ``last_admin``)."""
    roles = list(roles)
    if not roles:
        return []
    stmt = (
        select(Principal.id, Principal.global_role)
        .where(Principal.global_role.in_(roles), Principal.disabled_at.is_(None))
        .order_by(Principal.id)
        .with_for_update()
    )
    return [(pid, role) for pid, role in (await session.execute(stmt)).all()]


async def ensure_admin_remains_for_principal(
    session: AsyncSession,
    principal: Principal,
    *,
    new_role: str | None = None,
    disabling: bool = False,
    deleting: bool = False,
) -> None:
    """409 ``last_admin`` when changing ``principal`` (role / disable / delete)
    would leave zero enabled admin-scope principals. Call BEFORE mutating."""
    if await role_change_leaves_no_admin(
        session, principal, new_role=new_role, disabling=disabling, deleting=deleting
    ):
        raise coded_error(status.HTTP_409_CONFLICT, "last_admin", LAST_ADMIN_MESSAGE)


async def role_change_leaves_no_admin(
    session: AsyncSession,
    principal: Principal,
    *,
    new_role: str | None = None,
    disabling: bool = False,
    deleting: bool = False,
) -> bool:
    """Whether changing ``principal`` would take the enabled admin-scope count
    from non-zero to zero (the check behind :func:`ensure_admin_remains_for_principal`,
    without raising — the SSO login paths keep the role instead of failing).
    Locks the candidate set like the API paths do, so the answer holds until
    the caller's transaction ends."""
    admin_roles = await admin_role_names(session)
    is_admin_now = principal.global_role in admin_roles and principal.disabled_at is None
    if not is_admin_now:
        return False
    role_after = new_role if new_role is not None else principal.global_role
    admin_after = not deleting and not disabling and role_after in admin_roles
    if admin_after:
        return False
    locked = await _lock_enabled_admins(session, admin_roles)
    return not [pid for pid, _ in locked if pid != principal.id]


async def ensure_admin_remains_for_role_scopes(
    session: AsyncSession, role_name: str, new_scopes: Iterable[str]
) -> None:
    """409 ``last_admin`` when dropping the admin scope from ``role_name`` would
    leave zero enabled admin-scope principals (all admins on that role)."""
    admin_roles = await admin_role_names(session)
    if role_name not in admin_roles or "admin" in set(new_scopes):
        return
    locked = await _lock_enabled_admins(session, admin_roles)
    if not any(role == role_name for _, role in locked):
        return  # nobody enabled on this role: the count does not move
    if not any(role != role_name for _, role in locked):
        raise coded_error(status.HTTP_409_CONFLICT, "last_admin", LAST_ADMIN_MESSAGE)


async def sso_role_for_login(
    session: AsyncSession, principal: Principal, mapped_role: str, *, method: str
) -> tuple[str, dict | None]:
    """The role an LDAP/OIDC login should apply: ``mapped_role``, unless that
    would demote the last enabled admin — then the current role is kept and a
    ``{"from_role", "to_role"}`` refusal is returned for the caller to audit
    after its commit (I-4). Never raises: a login must not fail over this."""
    current = principal.global_role
    if current == mapped_role or principal.disabled_at is not None:
        return mapped_role, None
    if await role_change_leaves_no_admin(session, principal, new_role=mapped_role):
        logger.warning(
            "%s login: role map would demote the last enabled admin (principal=%s, "
            "%s -> %s); keeping %r. Fix the role map, or give another account an "
            "admin role first.",
            method,
            principal.id,
            current,
            mapped_role,
            current,
        )
        return current, {"from_role": current, "to_role": mapped_role}
    return mapped_role, None
