"""End-to-end health check: one real request through the whole chain, not a 200 on one URL.

Project `health_check` config:
    url             request target, usually a frontend or API route that touches the database
    method          GET (default) or POST
    json / headers  optional request body and headers
    expect_status   default 200
    expect_text     text the response must contain (e.g. a field only a real answer has)
    reject_text     list of texts that mean the demo is broken even with a 200
    timeout_seconds default 60
"""

import time
from dataclasses import dataclass, field

import httpx

from stillalive.models import Project


@dataclass
class CheckResult:
    ok: bool
    detail: str
    status: int | None = None
    seconds: float = 0.0
    configured: bool = True
    reason: str = ""
    data: dict = field(default_factory=dict)


def run_check(project: Project, http: httpx.Client | None = None) -> CheckResult:
    cfg = project.health_check or {}
    url = cfg.get("url") or project.redirect_url
    if not url:
        return CheckResult(
            ok=False,
            detail="No health check URL or redirect URL configured.",
            configured=False,
            reason="not_configured",
        )
    configured = bool(cfg.get("url"))
    client = http or httpx.Client(follow_redirects=True)
    timeout = float(cfg.get("timeout_seconds", 60))
    started = time.monotonic()
    try:
        resp = client.request(
            cfg.get("method", "GET").upper(),
            url,
            json=cfg.get("json"),
            headers={"Cache-Control": "no-cache", **(cfg.get("headers") or {})},
            timeout=httpx.Timeout(10.0, read=timeout),
        )
    except httpx.HTTPError as exc:
        return CheckResult(
            ok=False,
            detail=f"Request failed: {exc}",
            seconds=round(time.monotonic() - started, 2),
            configured=configured,
            reason="unreachable",
        )
    seconds = round(time.monotonic() - started, 2)
    body = resp.text[:20000]
    expect_status = int(cfg.get("expect_status", 200))

    for marker in cfg.get("reject_text") or []:
        if marker.lower() in body.lower():
            return CheckResult(
                ok=False,
                detail=f"Response contains '{marker}'.",
                status=resp.status_code,
                seconds=seconds,
                configured=configured,
                reason="rejected_text",
                data={"marker": marker},
            )
    if resp.status_code != expect_status:
        return CheckResult(
            ok=False,
            detail=f"Expected HTTP {expect_status}, got {resp.status_code}.",
            status=resp.status_code,
            seconds=seconds,
            configured=configured,
            reason="status",
        )
    expect_text = cfg.get("expect_text")
    if expect_text and expect_text not in body:
        return CheckResult(
            ok=False,
            detail=f"Response is missing '{expect_text}'.",
            status=resp.status_code,
            seconds=seconds,
            configured=configured,
            reason="missing_text",
        )
    detail = f"Passed in {seconds}s."
    if not configured:
        detail += " Only the redirect URL was checked; configure an end-to-end check for a real test."
    return CheckResult(
        ok=True, detail=detail, status=resp.status_code, seconds=seconds, configured=configured
    )
