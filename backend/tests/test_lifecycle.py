from datetime import timedelta

import httpx
import respx
from sqlalchemy import select

from stillalive import lifecycle
from stillalive.db import utcnow
from stillalive.jobs import queue, worker
from stillalive.models import ConnectionStatus, Event, Job, JobStatus
from stillalive.models import ResourceStateValue as S

from .conftest import make_connection, make_resource

SUPA = "https://api.supabase.com/v1/projects/abc"


def _supabase(session, user, project, status="ACTIVE_HEALTHY"):
    conn = make_connection(session, user, "supabase", {"access_token": "t"})
    r = make_resource(session, project, conn, "supabase", "postgres", external_id="abc")
    respx.get(SUPA).mock(return_value=httpx.Response(200, json={"id": "abc", "status": status}))
    return r


@respx.mock
def test_refresh_schedules_one_keep_safe_job(session, user, project):
    r = _supabase(session, user, project)
    lifecycle.refresh(session, r)
    lifecycle.refresh(session, r)  # idempotent: same window, same key
    jobs = session.scalars(select(Job).where(Job.type == "keep_safe")).all()
    assert len(jobs) == 1
    assert r.state.state is S.active and r.state.next_risk == "suspension"
    assert session.scalar(select(Event).where(Event.type == "credential_used")) is not None


@respx.mock
def test_keep_safe_moves_last_activity_and_logs_undo(session, user, project):
    r = _supabase(session, user, project)
    respx.post(f"{SUPA}/database/query").mock(return_value=httpx.Response(201, json=[{"now": "x"}]))
    lifecycle.refresh(session, r)
    lifecycle.keep_safe(session, r, reason="test")
    assert r.state.last_activity_at is not None
    ev = session.scalar(select(Event).where(Event.type == "keep_safe"))
    assert ev.payload["ok"] and ev.payload["undo"] and ev.payload["reason"] == "test"
    # The next keep-safe is now scheduled 3 days after that activity.
    due = sorted(j.run_at for j in session.scalars(select(Job).where(Job.type == "keep_safe")))
    assert due[-1] - r.state.last_activity_at >= timedelta(days=3) - timedelta(seconds=1)


@respx.mock
def test_paused_resource_skips_actions(session, user, project):
    r = _supabase(session, user, project)
    r.actions_paused = True
    try:
        lifecycle.keep_safe(session, r, reason="test")
    except lifecycle.ActionsPaused:
        pass
    assert session.scalar(select(Event).where(Event.type == "action_skipped")) is not None


@respx.mock
def test_revoked_credential_breaks_connection_and_alerts_once(session, user, project, sent):
    conn = make_connection(session, user, "supabase", {"access_token": "t"})
    r = make_resource(session, project, conn, "supabase", "postgres", external_id="abc")
    respx.get(SUPA).mock(return_value=httpx.Response(401))
    lifecycle.refresh(session, r)
    lifecycle.refresh(session, r)
    assert conn.status is ConnectionStatus.broken
    assert len([m for m in sent if "Reconnect" in m[2]]) == 1
    assert not session.scalars(select(Job).where(Job.type == "keep_safe")).all()


@respx.mock
def test_suspended_qdrant_sends_one_urgent_alert(session, user, project, sent):
    conn = make_connection(
        session, user, "qdrant", {"api_key": "k", "management_key": "m", "account_id": "a"}
    )
    r = make_resource(
        session, project, conn, "qdrant", "vector_db", url="https://q", external_id="c1", name="legal-rag"
    )
    respx.get("https://api.cloud.qdrant.io/api/cluster/v1/accounts/a/clusters/c1").mock(
        return_value=httpx.Response(200, json={"cluster": {"state": {"phase": "Suspended"}}})
    )
    now = utcnow()
    lifecycle.refresh(session, r, now)
    r.state.state_since = now - timedelta(days=19)
    lifecycle.refresh(session, r, now)
    lifecycle.refresh(session, r, now + timedelta(minutes=15))
    urgent = [m for m in sent if m[2].startswith("[URGENT]")]
    assert len(urgent) == 1
    assert "deletion" in urgent[0][2]


@respx.mock
def test_worker_retries_transient_failures_then_alerts(session, user, project, sent, monkeypatch):
    monkeypatch.setattr(queue, "backoff_seconds", lambda attempts, retry_after=None: 0)
    r = _supabase(session, user, project)
    respx.post(f"{SUPA}/database/query").mock(return_value=httpx.Response(503))
    queue.enqueue(session, "keep_safe", key="ks-1", resource_id=r.id, payload={"reason": "t"})
    session.commit()
    for _ in range(10):
        worker.tick()
    job = session.scalar(select(Job).where(Job.idempotency_key == "ks-1"))
    session.refresh(job)
    assert job.status is JobStatus.failed and job.attempts == 6
    assert any("keeps failing" in m[2] for m in sent)


def test_enqueue_is_idempotent(session):
    assert queue.enqueue(session, "plan", key="k") is not None
    assert queue.enqueue(session, "plan", key="k") is None
