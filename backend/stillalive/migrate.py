"""Survive a fixed expiry: back up, create a replacement, restore, verify, then switch.

Each step commits before the next, so a worker restart resumes where it stopped. The old
database is never modified; it stays untouched until row counts and checksums match, and a
failed verification deletes only the replacement Stillalive created. Creating the replacement
and switching the app's connection string each need the owner's approval.
"""

import logging
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy.orm import Session

from stillalive import alerts, events, lifecycle
from stillalive.adapters.render import RenderAdapter
from stillalive.config import get_settings
from stillalive.db import session_scope, utcnow
from stillalive.dbops import DbOps, PgDbOps, compare
from stillalive.jobs import queue
from stillalive.models import Actor, Migration, Resource, ResourceState
from stillalive.models import MigrationState as M
from stillalive.rules import get_rule
from stillalive.security.crypto import open_sealed, seal

log = logging.getLogger(__name__)

ACTIVE = {M.backing_up, M.creating_target, M.restoring, M.verifying, M.switching}
TARGET_READY_TIMEOUT = timedelta(minutes=15)


class MigrationError(Exception):
    pass


def backup_dir() -> Path:
    return Path(get_settings().backup_dir)


def _log(m: Migration, message: str) -> None:
    m.log = [*m.log, {"at": utcnow().isoformat(), "message": message}]
    m.detail = message


def _render(session: Session, resource: Resource, purpose: str) -> RenderAdapter:
    adapter = lifecycle.get_adapter(session, resource, purpose)
    if not isinstance(adapter, RenderAdapter):
        raise MigrationError("migrations currently support Render Postgres only")
    return adapter


def _enqueue_step(session: Session, m: Migration) -> None:
    queue.enqueue(
        session,
        "migration_step",
        key=f"migration:{m.id}:{m.state.value}:{len(m.log)}",
        resource_id=m.resource_id,
        payload={"migration_id": m.id},
    )


# --- owner-facing actions ---------------------------------------------------------------


def plan(session: Session, resource: Resource, switch_target: dict, ops: DbOps | None = None) -> Migration:
    """Check the migration can work, then ask the owner to approve creating a replacement."""
    if resource.provider != "render" or resource.kind != "postgres":
        raise MigrationError("only Render Postgres has a fixed expiry to migrate away from")
    ops = ops or PgDbOps()
    m = Migration(resource_id=resource.id, switch_target=switch_target or {})
    session.add(m)
    session.flush()
    adapter = _render(session, resource, "migration_plan")
    stats = ops.stats(adapter.connection_string(resource.external_id))
    m.source_stats = stats
    rule = get_rule("render", "postgres")
    limit = float(rule.get("free_storage_gb", 1)) * 1024**3 if rule else None
    if limit and stats["size_bytes"] > limit * 0.9:
        m.state = M.refused
        _log(
            m,
            f"Refused: the database is {stats['size_bytes'] / 1024**2:.0f} MB, too close to the free "
            f"{limit / 1024**3:.0f} GB limit. Move it to a provider without a fixed expiry, such as "
            "Neon or Supabase.",
        )
        events.record(session, "migration_refused", resource=resource, detail=m.detail)
        return m
    m.state = M.awaiting_create_approval
    tables = len(stats["tables"])
    _log(
        m,
        f"Ready: {tables} tables, {stats['size_bytes'] / 1024**2:.1f} MB. Approve to back up and create "
        "a new free database.",
    )
    events.record(session, "approval_requested", resource=resource, migration_id=m.id, step="create")
    alerts.dispatch(
        session,
        resource.project.user,
        alerts.Alert(
            subject=f"{resource.name}: approve migration before expiry",
            body=(
                f"Stillalive is ready to back up '{resource.name}' and copy it to a new free database. "
                "Nothing changes for your app until you approve the switch separately.\n\n"
                f"Review: {get_settings().dashboard_url}/resources/{resource.id}"
            ),
            dedupe_key=f"migration-approve-create:{m.id}",
        ),
        resource=resource,
    )
    return m


def approve(session: Session, m: Migration, user_id: str) -> Migration:
    resource = session.get(Resource, m.resource_id)
    if m.state is M.awaiting_create_approval:
        m.state = M.backing_up
        step = "create"
    elif m.state is M.awaiting_switch_approval:
        m.state = M.switching
        step = "switch"
    else:
        raise MigrationError(f"nothing to approve in state {m.state.value}")
    _log(m, f"Owner approved the {step} step.")
    events.record(
        session, "approval_granted", resource=resource, actor=Actor.user, migration_id=m.id, step=step
    )
    _enqueue_step(session, m)
    return m


def cancel(session: Session, m: Migration, ops: DbOps | None = None) -> Migration:
    """Abandon before the switch: delete the replacement if one was created."""
    if m.state in (M.completed, M.rolled_back, M.refused, M.switching):
        raise MigrationError(f"cannot cancel in state {m.state.value}")
    _rollback(session, m, "Cancelled by owner.")
    return m


def undo_switch(session: Session, m: Migration) -> Migration:
    """Put the previous connection string back and redeploy."""
    if m.state is not M.completed or not m.undo_ciphertext:
        raise MigrationError("there is no switch to undo")
    resource = session.get(Resource, m.resource_id)
    adapter = _render(session, resource, "migration_undo")
    target = m.switch_target
    old = open_sealed(m.undo_ciphertext, m.undo_wrapped_key)["value"]
    adapter.set_env_var(target["service_id"], target["env_key"], old)
    adapter.deploy(target["service_id"])
    resource.external_id = m.source_stats.get("source_external_id", resource.external_id)
    m.state = M.rolled_back
    _log(m, "Switch undone: previous connection string restored and a redeploy started.")
    events.record(session, "migration_step", resource=resource, actor=Actor.user, detail=m.detail)
    return m


# --- worker steps -----------------------------------------------------------------------


def run(migration_id: str, ops: DbOps | None = None) -> M:
    """Advance a migration as far as it can go without the owner. Resumable after a crash."""
    ops = ops or PgDbOps()
    while True:
        with session_scope() as session:
            m = session.get(Migration, migration_id)
            if m is None or m.state not in ACTIVE:
                return m.state if m else M.failed
            try:
                wait = _step(session, m, ops)
                if wait:
                    queue.enqueue(
                        session,
                        "migration_step",
                        key=f"migration:{m.id}:wait:{utcnow():%Y%m%d%H%M%S}",
                        resource_id=m.resource_id,
                        run_at=utcnow() + timedelta(seconds=wait),
                        payload={"migration_id": m.id},
                    )
                    return m.state
            except Exception as exc:  # any failure: keep the old database, remove the new one
                log.exception("migration %s failed in %s", m.id, m.state)
                session.rollback()
                m = session.get(Migration, migration_id)
                if m.state is M.switching:
                    m.state = M.failed
                    _log(m, f"Switch failed: {exc}. The app still uses the previous database.")
                else:
                    _rollback(session, m, f"Failed during {m.state.value}: {exc}")
                return m.state


def _step(session: Session, m: Migration, ops: DbOps) -> float | None:
    """Run one step. Returns seconds to wait before the next try, or None to continue now."""
    resource = session.get(Resource, m.resource_id)
    adapter = _render(session, resource, f"migration_{m.state.value}")

    if m.state is M.backing_up:
        path = backup_dir() / f"{resource.id}-{m.id}.dump"
        m.backup_sha256 = ops.dump(adapter.connection_string(resource.external_id), path)
        m.backup_path = str(path)
        m.source_stats = {**m.source_stats, "source_external_id": resource.external_id}
        m.state = M.creating_target
        _log(m, f"Backup written ({m.backup_sha256[:12]}).")

    elif m.state is M.creating_target:
        if not m.target_external_id:
            source = adapter.postgres(resource.external_id)
            created = adapter.create_postgres(f"{source.get('name', resource.name)}-{utcnow():%m%d}", source)
            m.target_external_id = created["id"]
            m.target_stats = {"created_at": utcnow().isoformat()}
            _log(m, f"Created replacement database {created['id']}.")
            return None
        status = (adapter.postgres(m.target_external_id).get("status") or "").lower()
        if status != "available":
            created_at = datetime.fromisoformat(m.target_stats.get("created_at", utcnow().isoformat()))
            if utcnow() - created_at > TARGET_READY_TIMEOUT:
                raise MigrationError("replacement database did not become available in 15 minutes")
            m.detail = f"Waiting for the replacement to be available (status: {status or 'unknown'})."
            return 20.0
        dsn = adapter.connection_string(m.target_external_id)
        missing = set(m.source_stats.get("extensions", [])) - ops.available_extensions(dsn)
        if missing:
            raise MigrationError(f"replacement lacks extensions: {', '.join(sorted(missing))}")
        m.state = M.restoring
        _log(m, "Replacement is available.")

    elif m.state is M.restoring:
        ops.restore(adapter.connection_string(m.target_external_id), Path(m.backup_path))
        m.state = M.verifying
        _log(m, "Restore finished.")

    elif m.state is M.verifying:
        source = ops.stats(adapter.connection_string(resource.external_id))
        target = ops.stats(adapter.connection_string(m.target_external_id))
        m.source_stats = {**source, "source_external_id": resource.external_id}
        m.target_stats = target
        problems = compare(source, target)
        if problems:
            raise MigrationError("verification failed: " + "; ".join(problems[:5]))
        m.state = M.awaiting_switch_approval
        _log(m, f"Verified: {len(source['tables'])} tables match on row counts and checksums.")
        events.record(session, "approval_requested", resource=resource, migration_id=m.id, step="switch")
        alerts.dispatch(
            session,
            resource.project.user,
            alerts.Alert(
                subject=f"{resource.name}: copy verified, approve the switch",
                body=(
                    "Every table matches on row counts and checksums. Approve the switch to point your "
                    "app at the new database.\n\n"
                    f"Review: {get_settings().dashboard_url}/resources/{resource.id}"
                ),
                dedupe_key=f"migration-approve-switch:{m.id}",
            ),
            resource=resource,
        )

    elif m.state is M.switching:
        _switch(session, m, resource, adapter)

    session.flush()
    return None


def _switch(session: Session, m: Migration, resource: Resource, adapter: RenderAdapter) -> None:
    new_dsn = adapter.connection_string(m.target_external_id)
    target = m.switch_target or {}
    if target.get("provider") == "render" and target.get("service_id") and target.get("env_key"):
        old = adapter.get_env_var(target["service_id"], target["env_key"])
        if old is not None:
            sealed = seal({"value": old})
            m.undo_ciphertext, m.undo_wrapped_key = sealed.ciphertext, sealed.wrapped_key
        adapter.set_env_var(target["service_id"], target["env_key"], new_dsn)
        deploy_id = adapter.deploy(target["service_id"])
        detail = (
            f"Updated {target['env_key']} on service {target['service_id']} and started deploy "
            f"{deploy_id or ''}. Undo restores the previous value."
        )
    else:
        detail = (
            "Copy is ready. Update your app's DATABASE_URL to the new database's external connection "
            "string from the Render dashboard, then redeploy."
        )
    resource.external_id = m.target_external_id
    state = session.get(ResourceState, resource.id)
    if state is not None:
        state.expires_at = None
    m.state = M.completed
    _log(m, detail)
    events.record(
        session,
        "migration_step",
        resource=resource,
        detail=detail,
        undo="Undo the switch from the migration panel." if m.undo_ciphertext else "Revert DATABASE_URL.",
    )


def _rollback(session: Session, m: Migration, reason: str) -> None:
    resource = session.get(Resource, m.resource_id)
    if m.target_external_id:
        try:
            _render(session, resource, "migration_rollback").delete_postgres(m.target_external_id)
            reason += f" Deleted the replacement {m.target_external_id}; the original is untouched."
        except Exception as exc:  # report, never touch the original
            reason += f" Could not delete the replacement {m.target_external_id}: {exc}."
    else:
        reason += " The original database is untouched."
    m.state = M.rolled_back
    _log(m, reason)
    events.record(session, "migration_rolled_back", resource=resource, detail=reason)
    alerts.dispatch(
        session,
        resource.project.user,
        alerts.Alert(
            subject=f"{resource.name}: migration rolled back",
            body=reason,
            dedupe_key=f"migration-rollback:{m.id}",
            priority="high",
        ),
        resource=resource,
    )
