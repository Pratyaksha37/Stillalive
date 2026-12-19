"""Phase 4: Railway, Atlas and Neon adapters, expiry checks, demo login, digest, badge, config."""

from datetime import UTC, datetime, timedelta

import httpx
import respx
from sqlalchemy import select

from stillalive import certs, config_file, digest, healthcheck, lifecycle
from stillalive.adapters import adapter_for
from stillalive.db import utcnow
from stillalive.models import Event, Job, Resource
from stillalive.models import ResourceStateValue as S

from .conftest import make_connection, make_resource


def res(**kw) -> Resource:
    kw.setdefault("settings", {})
    return Resource(id="r1", project_id="p1", name="x", depends_on=[], **kw)


# --- adapters ---------------------------------------------------------------------------


@respx.mock
def test_railway_reads_sleeping_deployment():
    respx.post("https://backboard.railway.com/graphql/v2").mock(
        return_value=httpx.Response(
            200, json={"data": {"deployments": {"edges": [{"node": {"id": "d1", "status": "SLEEPING"}}]}}}
        )
    )
    obs = adapter_for("railway", {"token": "t"}).observe(
        res(provider="railway", kind="web_service", external_id="s1")
    )
    assert obs.state is S.sleeping


@respx.mock
def test_railway_graphql_errors_surface():
    respx.post("https://backboard.railway.com/graphql/v2").mock(
        return_value=httpx.Response(200, json={"errors": [{"message": "Not Authorized"}]})
    )
    try:
        adapter_for("railway", {"token": "t"}).verify()
    except Exception as exc:
        assert "Not Authorized" in str(exc)
    else:
        raise AssertionError("expected an error")


@respx.mock
def test_atlas_paused_cluster_uses_digest_and_versioned_accept():
    route = respx.get("https://cloud.mongodb.com/api/atlas/v2/groups/g1/clusters/c0").mock(
        return_value=httpx.Response(200, json={"name": "c0", "paused": True, "stateName": "IDLE"})
    )
    adapter = adapter_for("mongodb_atlas", {"public_key": "pub", "private_key": "priv", "group_id": "g1"})
    obs = adapter.observe(res(provider="mongodb_atlas", kind="mongodb", external_id="c0"))
    assert obs.state is S.suspended
    assert route.calls.last.request.headers["accept"] == "application/vnd.atlas.2023-02-01+json"


@respx.mock
def test_atlas_resume_requires_owner_action(session, user, project):
    conn = make_connection(
        session, user, "mongodb_atlas", {"public_key": "a", "private_key": "b", "group_id": "g1"}
    )
    r = make_resource(session, project, conn, "mongodb_atlas", "mongodb", external_id="c0")
    patch = respx.patch("https://cloud.mongodb.com/api/atlas/v2/groups/g1/clusters/c0").mock(
        return_value=httpx.Response(200, json={})
    )
    assert "resume" in lifecycle.recover(session, r)
    assert patch.called
    assert session.scalar(select(Event).where(Event.type == "recovery_requested")).actor.value == "user"


@respx.mock
def test_neon_is_healthy_and_warns_near_compute_limit(session, user, project, sent):
    conn = make_connection(session, user, "neon", {"api_key": "k"})
    r = make_resource(session, project, conn, "neon", "postgres", external_id="np-1")
    respx.get("https://console.neon.tech/api/v2/projects/np-1").mock(
        return_value=httpx.Response(200, json={"project": {"id": "np-1", "compute_time_seconds": 42 * 3600}})
    )
    a = lifecycle.refresh(session, r)
    assert a.state is S.active and a.next_risk is None
    assert any("free compute" in m[2] for m in sent)
    assert not session.scalars(select(Job).where(Job.type == "keep_safe")).all()


# --- expiry checks ----------------------------------------------------------------------


def test_registrable_domain():
    assert certs.registrable_domain("api.demo.example.com") == "example.com"
    assert certs.registrable_domain("shop.example.co.uk") == "example.co.uk"


@respx.mock
def test_tls_and_domain_expiry_alerts(session, project, sent, monkeypatch):
    project.redirect_url = "https://demo.example.com"
    now = datetime(2026, 12, 19, tzinfo=UTC)
    monkeypatch.setattr(
        certs,
        "tls_expiry",
        lambda host: certs.Expiry(host, "tls", now + timedelta(days=5), "Cert ends soon."),
    )
    respx.get("https://rdap.org/domain/example.com").mock(
        return_value=httpx.Response(
            200, json={"events": [{"eventAction": "expiration", "eventDate": "2027-06-01T00:00:00Z"}]}
        )
    )
    results = certs.check_project(session, project, now)
    assert {r.kind for r in results} == {"tls", "domain"}
    assert [m for m in sent if "TLS certificate" in m[2]]
    assert not [m for m in sent if "Domain" in m[2]]  # months away


def test_platform_domains_skip_rdap():
    assert certs.domain_expiry("api.onrender.com") is None


# --- demo login -------------------------------------------------------------------------


@respx.mock
def test_demo_login_then_check_with_cookie(project):
    project.health_check = {
        "url": "https://app.example/api/me",
        "expect_text": "demo@",
        "login": {"url": "https://app.example/login", "json": {"email": "demo@x.dev", "password": "demo"}},
    }
    respx.post("https://app.example/login").mock(
        return_value=httpx.Response(200, headers={"set-cookie": "sid=abc; Path=/"})
    )
    me = respx.get("https://app.example/api/me").mock(
        return_value=httpx.Response(200, text='{"email":"demo@x.dev"}')
    )
    assert healthcheck.run_check(project).ok
    assert "sid=abc" in me.calls.last.request.headers["cookie"]


@respx.mock
def test_broken_demo_login_is_reported(project):
    project.health_check = {
        "url": "https://app.example/api/me",
        "login": {"url": "https://app.example/login"},
    }
    respx.post("https://app.example/login").mock(return_value=httpx.Response(401))
    result = healthcheck.run_check(project)
    assert not result.ok and result.reason == "login_failed"


# --- digest and badge -------------------------------------------------------------------


def test_weekly_digest_lists_risks(session, user, project):
    r = make_resource(session, project, None, "qdrant", "vector_db", url="https://q", name="vectors")
    st = lifecycle.ensure_state(session, r)
    st.next_risk, st.next_risk_at = "suspension", utcnow() + timedelta(days=2)
    session.flush()
    subject, body = digest.build(session, user, utcnow())
    assert "1 at risk" in subject and "vectors" in body and "suspension" in body


def test_badge_shows_verification(client, auth):
    p = client.post(
        "/api/projects",
        headers=auth,
        json={"name": "rag", "smart_link_slug": "rag", "redirect_url": "https://web.example/"},
    ).json()
    svg = client.get("/badge/rag.svg")
    assert svg.headers["content-type"].startswith("image/svg+xml") and "not verified yet" in svg.text
    with respx.mock:
        respx.get("https://web.example/").mock(return_value=httpx.Response(200))
        client.post(f"/api/projects/{p['id']}/check", headers=auth)
    assert "verified" in client.get("/badge/rag.svg").text


# --- config as code ---------------------------------------------------------------------

LIFECYCLE = """
version: 1
projects:
  - name: rag
    smart_link: rag
    redirect_url: https://web.example/
    resources:
      - name: db
        provider: supabase
        kind: postgres
        external_id: abc
      - name: api
        provider: render
        kind: web_service
        url: https://api.example
        depends_on: [db]
    warm_windows:
      - label: office
        days: [mon, fri]
"""


def test_validate_catches_unknown_dependencies(tmp_path):
    path = tmp_path / ".lifecycle.yml"
    path.write_text(LIFECYCLE.replace("depends_on: [db]", "depends_on: [cache]"))
    assert "unknown resources" in config_file.validate(path)[0]


def test_apply_is_idempotent(client, auth, tmp_path):
    path = tmp_path / ".lifecycle.yml"
    path.write_text(LIFECYCLE)
    client.headers.update(auth)
    spec = config_file.load(path)

    dry = config_file.Applier(client, dry_run=True).apply(spec)
    assert any("create project rag" in c for c in dry)
    assert client.get("/api/projects").json() == []

    first = config_file.Applier(client).apply(spec)
    assert "api depends on ['db']" in first
    (project,) = client.get("/api/projects").json()
    names = {r["name"]: r for r in project["resources"]}
    assert names["api"]["depends_on"] == [names["db"]["id"]]
    assert client.get(f"/api/projects/{project['id']}/windows").json()[0]["days"] == [0, 4]

    assert config_file.Applier(client).apply(spec) == []


def test_api_tokens_are_long_lived(client, auth):
    resp = client.post("/api/auth/tokens?days=90", headers=auth)
    assert resp.status_code == 201
    token = resp.json()["token"]
    assert client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"}).status_code == 200


def test_archive_stops_actions_and_keeps_a_record(client, auth):
    p = client.post("/api/projects", headers=auth, json={"name": "old"}).json()
    client.post(
        f"/api/projects/{p['id']}/resources",
        headers=auth,
        json={"provider": "supabase", "kind": "postgres", "name": "db", "external_id": "abc"},
    )
    archived = client.post(f"/api/projects/{p['id']}/archive", headers=auth).json()
    assert archived["archived"] is True
    events = client.get("/api/events", headers=auth).json()
    record = next(e for e in events if e["type"] == "archived")
    assert record["payload"]["record"][0]["name"] == "db"
