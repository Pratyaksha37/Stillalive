"""Contract tests against recorded provider responses."""

import time

import httpx
import pytest
import respx

from stillalive.adapters import adapter_for
from stillalive.adapters.base import AuthError, ProviderUnavailable, TokenBucket
from stillalive.adapters.supabase import KEEP_SAFE_QUERY
from stillalive.models import Resource
from stillalive.models import ResourceStateValue as S

# Captured at import, before the test fixtures stub out rate limiting.
REAL_ACQUIRE = TokenBucket.acquire


def res(**kw) -> Resource:
    kw.setdefault("settings", {})
    return Resource(id="r1", project_id="p1", name="x", depends_on=[], **kw)


# --- Supabase ---------------------------------------------------------------------------


@respx.mock
def test_supabase_observe_maps_paused_status():
    respx.get("https://api.supabase.com/v1/projects/abc").mock(
        return_value=httpx.Response(200, json={"id": "abc", "name": "demo", "status": "INACTIVE"})
    )
    obs = adapter_for("supabase", {"access_token": "t"}).observe(
        res(provider="supabase", kind="postgres", external_id="abc")
    )
    assert obs.state is S.suspended
    assert "90 days" in obs.detail


@respx.mock
def test_supabase_keep_safe_runs_a_read_query():
    route = respx.post("https://api.supabase.com/v1/projects/abc/database/query").mock(
        return_value=httpx.Response(201, json=[{"stillalive_keep_safe": "2026-12-19"}])
    )
    result = adapter_for("supabase", {"access_token": "t"}).keep_safe(
        res(provider="supabase", kind="postgres", external_id="abc")
    )
    assert result.ok and result.activity_at is not None
    body = route.calls.last.request.read()
    assert KEEP_SAFE_QUERY.encode() in body
    assert route.calls.last.request.headers["authorization"] == "Bearer t"


@respx.mock
def test_supabase_discover():
    respx.get("https://api.supabase.com/v1/projects").mock(
        return_value=httpx.Response(200, json=[{"id": "abc", "name": "demo", "region": "us-east-1"}])
    )
    found = adapter_for("supabase", {"access_token": "t"}).discover()
    assert found[0].external_id == "abc" and found[0].url == "https://abc.supabase.co"


@respx.mock
def test_revoked_token_raises_auth_error():
    respx.get("https://api.supabase.com/v1/projects").mock(return_value=httpx.Response(401))
    with pytest.raises(AuthError):
        adapter_for("supabase", {"access_token": "bad"}).verify()


@respx.mock
def test_rate_limit_is_transient_with_retry_after():
    respx.get("https://api.supabase.com/v1/projects").mock(
        return_value=httpx.Response(429, headers={"retry-after": "30"})
    )
    with pytest.raises(ProviderUnavailable) as exc:
        adapter_for("supabase", {"access_token": "t"}).verify()
    assert exc.value.retry_after == 30


# --- Qdrant -----------------------------------------------------------------------------

CLUSTER = "https://xyz.cloud.qdrant.io:6333"


@respx.mock
def test_qdrant_keep_safe_reads_one_point():
    respx.get(f"{CLUSTER}/collections").mock(
        return_value=httpx.Response(200, json={"result": {"collections": [{"name": "laws"}]}, "status": "ok"})
    )
    scroll = respx.post(f"{CLUSTER}/collections/laws/points/scroll").mock(
        return_value=httpx.Response(200, json={"result": {"points": []}, "status": "ok"})
    )
    result = adapter_for("qdrant", {"api_key": "k"}).keep_safe(
        res(provider="qdrant", kind="vector_db", url=CLUSTER)
    )
    assert result.ok and scroll.called
    assert scroll.calls.last.request.headers["api-key"] == "k"


@respx.mock
def test_qdrant_unreachable_is_unknown_not_suspended():
    respx.get(f"{CLUSTER}/collections").mock(side_effect=httpx.ConnectError("refused"))
    obs = adapter_for("qdrant", {"api_key": "k"}).observe(
        res(provider="qdrant", kind="vector_db", url=CLUSTER)
    )
    assert obs.state is S.unknown


@respx.mock
def test_qdrant_cloud_api_reports_suspension():
    respx.get("https://api.cloud.qdrant.io/api/cluster/v1/accounts/acc/clusters/c1").mock(
        return_value=httpx.Response(200, json={"cluster": {"id": "c1", "state": {"phase": "Suspended"}}})
    )
    adapter = adapter_for("qdrant", {"api_key": "k", "management_key": "m", "account_id": "acc"})
    obs = adapter.observe(res(provider="qdrant", kind="vector_db", url=CLUSTER, external_id="c1"))
    assert obs.state is S.suspended


# --- Render -----------------------------------------------------------------------------


@respx.mock
def test_render_postgres_reads_expiry():
    respx.get("https://api.render.com/v1/postgres/dpg-1").mock(
        return_value=httpx.Response(
            200,
            json={"id": "dpg-1", "status": "available", "plan": "free", "expiresAt": "2027-01-10T00:00:00Z"},
        )
    )
    obs = adapter_for("render", {"api_key": "rnd"}).observe(
        res(provider="render", kind="postgres", external_id="dpg-1")
    )
    assert obs.expires_at is not None and obs.expires_at.year == 2027


@respx.mock
def test_render_suspended_service():
    respx.get("https://api.render.com/v1/services/srv-1").mock(
        return_value=httpx.Response(200, json={"id": "srv-1", "suspended": "suspended"})
    )
    obs = adapter_for("render", {"api_key": "rnd"}).observe(
        res(provider="render", kind="web_service", external_id="srv-1")
    )
    assert obs.state is S.suspended


@respx.mock
def test_wake_rejects_edge_cache_hits():
    respx.get(url__startswith="https://api.example.onrender.com/health").mock(
        return_value=httpx.Response(200, headers={"cf-cache-status": "HIT"})
    )
    r = res(
        provider="render",
        kind="web_service",
        url="https://api.example.onrender.com",
        settings={"wake_path": "/health"},
    )
    result = adapter_for("render", {}).wake(r)
    assert not result.ok and "cache" in result.detail


@respx.mock
def test_wake_busts_caches_and_counts_activity():
    route = respx.get(url__startswith="https://api.example.onrender.com/").mock(
        return_value=httpx.Response(200)
    )
    result = adapter_for("render", {}).wake(
        res(provider="render", kind="web_service", url="https://api.example.onrender.com")
    )
    assert result.ok and result.activity_at is not None
    req = route.calls.last.request
    assert "_stillalive=" in str(req.url) and req.headers["cache-control"] == "no-cache"


def test_token_bucket_throttles():
    bucket = TokenBucket(rate_per_sec=50, capacity=2)
    started = time.monotonic()
    for _ in range(5):
        REAL_ACQUIRE(bucket)
    # 2 tokens are free, the next 3 wait 1/50 s each.
    assert time.monotonic() - started >= 0.05
