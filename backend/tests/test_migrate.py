import json
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
import respx
from sqlalchemy import select

from stillalive import lifecycle, migrate
from stillalive.config import get_settings
from stillalive.db import utcnow
from stillalive.dbops import compare
from stillalive.models import Event, Job, Migration
from stillalive.models import MigrationState as M

from .conftest import make_connection, make_resource

API = "https://api.render.com/v1"
TABLES = {"public.docs": {"rows": 42, "checksum": "abc"}, "public.users": {"rows": 3, "checksum": "def"}}


class FakeOps:
    def __init__(self, target_tables=None, size=50 * 1024**2, extensions=("vector",), available=("vector",)):
        self.dumped: list[str] = []
        self.restored: list[str] = []
        self.size = size
        self.extensions = list(extensions)
        self.available = set(available)
        self.target_tables = target_tables if target_tables is not None else TABLES

    def stats(self, dsn):
        tables = self.target_tables if "new" in dsn else TABLES
        return {"size_bytes": self.size, "extensions": self.extensions, "tables": tables}

    def available_extensions(self, dsn):
        return self.available

    def dump(self, dsn, path: Path):
        self.dumped.append(dsn)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"dump")
        return "f" * 64

    def restore(self, dsn, path):
        self.restored.append(dsn)


@pytest.fixture
def render_db(session, user, project, tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "backup_dir", str(tmp_path / "backups"))
    conn = make_connection(session, user, "render", {"api_key": "rnd"})
    r = make_resource(session, project, conn, "render", "postgres", external_id="dpg-old", name="db")
    session.commit()
    return r


def mock_render(new_status="available"):
    respx.get(f"{API}/postgres/dpg-old/connection-info").mock(
        return_value=httpx.Response(200, json={"externalConnectionString": "postgres://old"})
    )
    respx.get(f"{API}/postgres/dpg-new/connection-info").mock(
        return_value=httpx.Response(200, json={"externalConnectionString": "postgres://new"})
    )
    respx.get(f"{API}/postgres/dpg-old").mock(
        return_value=httpx.Response(
            200, json={"id": "dpg-old", "name": "db", "owner": {"id": "tea-1"}, "version": "16"}
        )
    )
    respx.get(f"{API}/postgres/dpg-new").mock(
        return_value=httpx.Response(200, json={"id": "dpg-new", "status": new_status})
    )
    create = respx.post(f"{API}/postgres").mock(return_value=httpx.Response(201, json={"id": "dpg-new"}))
    delete = respx.delete(f"{API}/postgres/dpg-new").mock(return_value=httpx.Response(204))
    return create, delete


@respx.mock
def test_full_migration_with_two_approvals(session, user, render_db):
    create, delete = mock_render()
    respx.get(f"{API}/services/srv-1/env-vars/DATABASE_URL").mock(
        return_value=httpx.Response(200, json={"key": "DATABASE_URL", "value": "postgres://old"})
    )
    put = respx.put(f"{API}/services/srv-1/env-vars/DATABASE_URL").mock(
        return_value=httpx.Response(200, json={})
    )
    deploy = respx.post(f"{API}/services/srv-1/deploys").mock(
        return_value=httpx.Response(201, json={"id": "dep-1"})
    )
    ops = FakeOps()

    m = migrate.plan(
        session, render_db, {"provider": "render", "service_id": "srv-1", "env_key": "DATABASE_URL"}, ops
    )
    assert m.state is M.awaiting_create_approval
    assert not create.called  # nothing is created before approval
    migrate.approve(session, m, user.id)
    session.commit()

    assert migrate.run(m.id, ops) is M.awaiting_switch_approval
    assert create.called and ops.restored == ["postgres://new"]
    assert not put.called  # the app is untouched until the second approval

    session.expire_all()
    m = session.get(Migration, m.id)
    migrate.approve(session, m, user.id)
    session.commit()
    assert migrate.run(m.id, ops) is M.completed
    assert json.loads(put.calls.last.request.read())["value"] == "postgres://new"
    assert deploy.called and not delete.called

    session.expire_all()
    m = session.get(Migration, m.id)
    assert m.undo_ciphertext and b"postgres://old" not in m.undo_ciphertext
    assert session.get(type(render_db), render_db.id).external_id == "dpg-new"

    migrate.undo_switch(session, m)
    assert json.loads(put.calls.last.request.read())["value"] == "postgres://old"
    assert m.state is M.rolled_back


@respx.mock
def test_checksum_mismatch_rolls_back_and_keeps_original(session, user, render_db, sent):
    _, delete = mock_render()
    ops = FakeOps(target_tables={**TABLES, "public.docs": {"rows": 41, "checksum": "zzz"}})
    m = migrate.plan(session, render_db, {}, ops)
    migrate.approve(session, m, user.id)
    session.commit()
    assert migrate.run(m.id, ops) is M.rolled_back
    assert delete.called
    session.expire_all()
    m = session.get(Migration, m.id)
    assert "42 rows on source, 41 on target" in m.detail and "original is untouched" in m.detail
    assert any("rolled back" in s[2] for s in sent)


@respx.mock
def test_missing_extension_is_refused_before_restore(session, user, render_db):
    _, delete = mock_render()
    ops = FakeOps(available=())
    m = migrate.plan(session, render_db, {}, ops)
    migrate.approve(session, m, user.id)
    session.commit()
    assert migrate.run(m.id, ops) is M.rolled_back
    assert ops.restored == [] and delete.called


@respx.mock
def test_too_large_for_free_tier_is_refused(session, render_db):
    mock_render()
    m = migrate.plan(session, render_db, {}, FakeOps(size=int(0.95 * 1024**3)))
    assert m.state is M.refused and "Neon" in m.detail


@respx.mock
def test_waits_for_replacement_without_blocking(session, user, render_db):
    mock_render(new_status="creating")
    ops = FakeOps()
    m = migrate.plan(session, render_db, {}, ops)
    migrate.approve(session, m, user.id)
    session.commit()
    assert migrate.run(m.id, ops) is M.creating_target
    delayed = session.scalars(select(Job).where(Job.type == "migration_step")).all()
    assert any(j.run_at > utcnow() for j in delayed)


def test_compare_reports_missing_tables():
    assert compare({"tables": TABLES}, {"tables": {}}) == [
        "public.docs missing on target",
        "public.users missing on target",
    ]


@respx.mock
def test_expiry_soon_proposes_a_migration(session, user, render_db):
    respx.get(f"{API}/postgres/dpg-old").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": "dpg-old",
                "status": "available",
                "expiresAt": (utcnow() + timedelta(days=6)).isoformat(),
            },
        )
    )
    lifecycle.refresh(session, render_db)
    assert session.scalar(select(Job).where(Job.type == "migration_plan")) is not None
    assert session.scalar(select(Event).where(Event.type == "alert_sent")) is not None
