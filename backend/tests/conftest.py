import os
from datetime import UTC, datetime

import pytest

os.environ.setdefault("STILLALIVE_MASTER_KEY", "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY=")
os.environ.setdefault("STILLALIVE_DATABASE_URL", "sqlite://")

from fastapi.testclient import TestClient  # noqa: E402

from stillalive import db, status_pages  # noqa: E402
from stillalive.adapters.base import TokenBucket  # noqa: E402
from stillalive.alerts import channels  # noqa: E402
from stillalive.db import Base  # noqa: E402
from stillalive.models import Project, Resource, User  # noqa: E402
from stillalive.security.crypto import seal  # noqa: E402

NOW = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def database(tmp_path):
    engine = db.configure(f"sqlite:///{tmp_path / 'test.db'}")
    Base.metadata.create_all(engine)
    status_pages.clear_cache()
    yield engine
    engine.dispose()


@pytest.fixture(autouse=True)
def sent(monkeypatch):
    """Capture alerts instead of sending them; no status-page lookups during tests."""
    outbox: list[tuple[str, str, str]] = []
    monkeypatch.setattr(
        channels, "send_email", lambda to, subject, body: outbox.append(("email", to, subject))
    )
    monkeypatch.setattr(
        channels, "send_telegram", lambda chat, text, http=None: outbox.append(("telegram", chat, text))
    )
    monkeypatch.setattr(status_pages, "indicator", lambda url, http=None: "none")
    # Provider rate limiting has its own test; don't sleep through it everywhere else.
    monkeypatch.setattr(TokenBucket, "acquire", lambda self: None)
    return outbox


@pytest.fixture
def session():
    with db.session_scope() as s:
        yield s


@pytest.fixture
def user(session):
    u = User(email="owner@example.com", password_hash="x", alert_channels={"email": "owner@example.com"})
    session.add(u)
    session.flush()
    return u


@pytest.fixture
def project(session, user):
    p = Project(user_id=user.id, name="legal-rag")
    session.add(p)
    session.flush()
    return p


def make_connection(session, user, provider, credential):
    from stillalive.models import ProviderConnection

    sealed = seal(credential)
    conn = ProviderConnection(
        user_id=user.id,
        provider=provider,
        label=provider,
        encrypted_credential=sealed.ciphertext,
        wrapped_key=sealed.wrapped_key,
    )
    session.add(conn)
    session.flush()
    return conn


def make_resource(session, project, conn, provider, kind, **kw):
    r = Resource(
        project_id=project.id,
        connection_id=conn.id if conn else None,
        provider=provider,
        kind=kind,
        name=kw.pop("name", f"{provider}-{kind}"),
        **kw,
    )
    session.add(r)
    session.flush()
    session.refresh(project)
    return r


@pytest.fixture
def client():
    from stillalive.api.app import create_app

    with TestClient(create_app()) as c:
        yield c


@pytest.fixture
def auth(client):
    resp = client.post(
        "/api/auth/signup", json={"email": "dev@example.com", "password": "correct horse battery"}
    )
    assert resp.status_code == 201, resp.text
    return {"Authorization": f"Bearer {resp.json()['token']}"}
