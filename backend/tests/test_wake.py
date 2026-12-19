from datetime import timedelta

import httpx
import pytest
import respx
from sqlalchemy import select

from stillalive import healthcheck, smartlinks
from stillalive import wake as wakes
from stillalive.db import utcnow
from stillalive.graph import CycleError, wake_levels, wake_order
from stillalive.models import Event, Job, Project, Visit, Wake, WakeStatus

from .conftest import make_connection, make_resource

CHROME = "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/537.36 Chrome/131.0 Safari/537.36"


class FakeClock:
    def __init__(self):
        self.t = 0.0

    def __call__(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.t += seconds


# --- graph ------------------------------------------------------------------------------


def test_wake_order_puts_dependencies_first():
    graph = {"web": ["api"], "api": ["db", "vectors"], "db": [], "vectors": []}
    order = wake_order(graph)
    assert order.index("db") < order.index("api") < order.index("web")
    assert wake_levels(graph) == [["db", "vectors"], ["api"], ["web"]]


def test_cycles_are_rejected():
    with pytest.raises(CycleError):
        wake_order({"a": ["b"], "b": ["a"]})


# --- health check -----------------------------------------------------------------------


@respx.mock
def test_health_check_requires_real_answer(session, project):
    project.health_check = {
        "url": "https://web.example/api/ask",
        "method": "POST",
        "json": {"q": "ping"},
        "expect_text": '"answer"',
    }
    respx.post("https://web.example/api/ask").mock(
        return_value=httpx.Response(200, text="<html>loading</html>")
    )
    result = healthcheck.run_check(project)
    assert not result.ok and result.reason == "missing_text"


@respx.mock
def test_health_check_detects_quota_errors_behind_200(session, project):
    project.health_check = {"url": "https://web.example/api/ask"}
    respx.get("https://web.example/api/ask").mock(
        return_value=httpx.Response(200, json={"error": {"code": "insufficient_quota"}})
    )
    result = healthcheck.run_check(project)
    assert not result.ok and result.reason == "model_quota"
    assert "model quota" in result.detail


# --- wake orchestration -----------------------------------------------------------------


def _chain(session, user, project):
    project.redirect_url = "https://web.example"
    project.smart_link_slug = "rag"
    project.health_check = {"url": "https://web.example/api/ask", "expect_text": "answer"}
    conn = make_connection(session, user, "supabase", {"access_token": "t"})
    db = make_resource(session, project, conn, "supabase", "postgres", external_id="abc", name="db")
    api = make_resource(
        session,
        project,
        None,
        "render",
        "web_service",
        url="https://api.example",
        name="api",
        depends_on=[db.id],
    )
    session.commit()
    return db, api


@respx.mock
def test_wake_runs_in_dependency_order_and_waits_for_check(session, user, project):
    db, api = _chain(session, user, project)
    calls: list[str] = []
    respx.get(url__startswith="https://api.example").mock(
        side_effect=lambda req: calls.append("api") or httpx.Response(200)
    )
    check = respx.get("https://web.example/api/ask").mock(
        side_effect=[
            httpx.Response(502),
            httpx.Response(200, text="no"),
            httpx.Response(200, text='{"answer":1}'),
        ]
    )
    wake, created = wakes.start_wake(session, project)
    session.commit()
    assert created
    clock = FakeClock()
    status = wakes.run_wake(wake.id, sleep=clock.sleep, clock=clock)
    assert status is WakeStatus.ready
    assert check.call_count == 3
    session.expire_all()
    w = session.get(Wake, wake.id)
    assert [s["name"] for s in w.steps] == ["db", "api", "end-to-end check"]
    assert w.steps[-1]["status"] == "passed"
    assert session.get(type(api), api.id).state.last_activity_at is not None


@respx.mock
def test_wake_times_out_after_three_minutes(session, user, project):
    _chain(session, user, project)
    respx.get(url__startswith="https://api.example").mock(return_value=httpx.Response(200))
    respx.get("https://web.example/api/ask").mock(return_value=httpx.Response(503))
    wake, _ = wakes.start_wake(session, project)
    session.commit()
    clock = FakeClock()
    assert wakes.run_wake(wake.id, sleep=clock.sleep, clock=clock) is WakeStatus.timeout
    assert clock.t <= 180
    assert session.scalar(select(Event).where(Event.type == "wake_finished")).payload["status"] == "timeout"


def test_concurrent_visitors_join_one_wake(session, user, project):
    _chain(session, user, project)
    first, created1 = wakes.start_wake(session, project)
    second, created2 = wakes.start_wake(session, project)
    assert created1 and not created2 and first.id == second.id
    assert len(session.scalars(select(Job).where(Job.type == "wake")).all()) == 1


# --- smart links ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "ua",
    [
        "Slackbot-LinkExpanding 1.0 (+https://api.slack.com/robots)",
        "facebookexternalhit/1.1",
        "Mozilla/5.0 (compatible; Googlebot/2.1)",
        "Microsoft Office/16.0 (Windows NT 10.0; Microsoft Outlook 16.0)",
        "",
    ],
)
def test_bot_detection(ua):
    assert smartlinks.is_bot(ua)


def test_real_browser_is_not_a_bot():
    assert not smartlinks.is_bot(CHROME)
    assert smartlinks.is_bot(CHROME, method="HEAD")


def test_visit_starts_wake_then_redirects_while_warm(session, user, project):
    _chain(session, user, project)
    d = smartlinks.handle_visit(session, "rag", "1.2.3.4", CHROME)
    assert d.action == "wait" and d.wake_id
    wake = session.get(Wake, d.wake_id)
    wake.status, wake.finished_at = WakeStatus.ready, utcnow()
    again = smartlinks.handle_visit(session, "rag", "5.6.7.8", CHROME)
    assert again.action == "redirect" and again.redirect_url == "https://web.example"


def test_per_ip_rate_limit(session, user, project):
    _chain(session, user, project)
    for _ in range(smartlinks.PER_IP_LIMIT):
        smartlinks.handle_visit(session, "rag", "9.9.9.9", CHROME)
    assert smartlinks.handle_visit(session, "rag", "9.9.9.9", CHROME).action == "rate_limited"
    assert smartlinks.handle_visit(session, "rag", "8.8.8.8", CHROME).action == "wait"


def test_cooldown_after_failed_wake(session, user, project):
    _chain(session, user, project)
    session.add(
        Wake(project_id=project.id, status=WakeStatus.timeout, started_at=utcnow(), finished_at=utcnow())
    )
    session.flush()
    assert smartlinks.handle_visit(session, "rag", "1.1.1.1", CHROME).action == "unavailable"


def test_analytics_excludes_bots_and_scanners(session, user, project):
    _chain(session, user, project)
    human = smartlinks.handle_visit(session, "rag", "1.1.1.1", CHROME)
    smartlinks.handle_visit(session, "rag", "2.2.2.2", "Slackbot 1.0")
    scanner = smartlinks.handle_visit(session, "rag", "3.3.3.3", CHROME)  # never runs the page's JS
    smartlinks.visit_status(session, human.visit_id)
    smartlinks.visit_left(session, human.visit_id)
    stats = smartlinks.analytics(session, session.get(Project, project.id))
    assert stats["visits"] == 1
    assert stats["bot_warmups"] == 2
    assert stats["left_during_wake"] == 1
    assert session.get(Visit, scanner.visit_id).js_confirmed is False


def test_public_endpoints_and_builtin_page(client, auth, monkeypatch):
    p = client.post(
        "/api/projects",
        headers=auth,
        json={"name": "rag", "smart_link_slug": "rag", "redirect_url": "https://web.example/"},
    ).json()
    client.post(
        f"/api/projects/{p['id']}/resources",
        headers=auth,
        json={"provider": "render", "kind": "web_service", "name": "api", "url": "https://api.example"},
    )
    page = client.get("/p/rag", headers={"User-Agent": CHROME})
    assert page.status_code == 200 and "Waking up rag" in page.text and "free hosting" in page.text
    assert client.get("/p/missing").status_code == 404
    visit_id = page.text.split("visit=")[1][:32]
    status = client.get(f"/p/rag/status?visit={visit_id}").json()
    assert status["status"] == "waking" and status["redirect_url"] == "https://web.example/"

    from stillalive.config import get_settings

    monkeypatch.setattr(get_settings(), "edge_shared_secret", "s3cret")
    body = {"ip": "1.2.3.4", "user_agent": CHROME}
    assert client.post("/api/public/links/rag/visit", json=body).status_code == 403
    ok = client.post("/api/public/links/rag/visit", json=body, headers={"X-Edge-Secret": "s3cret"})
    assert ok.json()["action"] == "wait"


def test_wake_order_endpoint(client, auth):
    p = client.post("/api/projects", headers=auth, json={"name": "x"}).json()
    db = client.post(
        f"/api/projects/{p['id']}/resources",
        headers=auth,
        json={"provider": "supabase", "kind": "postgres", "name": "db", "external_id": "abc"},
    ).json()
    client.post(
        f"/api/projects/{p['id']}/resources",
        headers=auth,
        json={
            "provider": "render",
            "kind": "web_service",
            "name": "api",
            "url": "https://a",
            "depends_on": [db["id"]],
        },
    )
    levels = client.get(f"/api/projects/{p['id']}/wake-order", headers=auth).json()
    assert [[r["name"] for r in level] for level in levels] == [["db"], ["api"]]


def test_failed_cooldown_expires(session, user, project):
    _chain(session, user, project)
    old = utcnow() - timedelta(minutes=10)
    session.add(Wake(project_id=project.id, status=WakeStatus.failed, started_at=old, finished_at=old))
    session.flush()
    assert smartlinks.handle_visit(session, "rag", "1.1.1.1", CHROME).action == "wait"
