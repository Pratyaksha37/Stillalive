"""Adapter contract. Adapters are the only code that talks to providers or holds credentials."""

import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, ClassVar

import httpx

from stillalive.db import utcnow
from stillalive.models import Resource, ResourceStateValue


class AdapterError(Exception):
    """A provider call failed in a way that will not fix itself on retry."""


class AuthError(AdapterError):
    """The credential is expired, revoked or lacks the needed scope."""


class ProviderUnavailable(Exception):
    """Transient: outage, 5xx, timeout or rate limit. Safe to retry with backoff."""

    def __init__(self, message: str, retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after


@dataclass
class Observation:
    state: ResourceStateValue
    last_activity_at: datetime | None = None
    expires_at: datetime | None = None
    detail: str = ""
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class ActionResult:
    ok: bool
    detail: str
    response: dict[str, Any] = field(default_factory=dict)
    activity_at: datetime | None = None
    undo: str = "No undo needed: the action only read data."


@dataclass
class DiscoveredResource:
    kind: str
    name: str
    external_id: str
    url: str | None = None
    settings: dict[str, Any] = field(default_factory=dict)


class TokenBucket:
    """Simple per-provider rate limiter shared by all adapter instances in a process."""

    def __init__(self, rate_per_sec: float, capacity: int):
        self.rate = rate_per_sec
        self.capacity = capacity
        self.tokens = float(capacity)
        self.updated = time.monotonic()
        self._lock = threading.Lock()

    def acquire(self) -> None:
        while True:
            with self._lock:
                now = time.monotonic()
                self.tokens = min(self.capacity, self.tokens + (now - self.updated) * self.rate)
                self.updated = now
                if self.tokens >= 1:
                    self.tokens -= 1
                    return
                wait = (1 - self.tokens) / self.rate
            time.sleep(wait)


_buckets: dict[str, TokenBucket] = {}


def bucket_for(provider: str, rate: float = 2.0, capacity: int = 10) -> TokenBucket:
    if provider not in _buckets:
        _buckets[provider] = TokenBucket(rate, capacity)
    return _buckets[provider]


class Adapter:
    provider: ClassVar[str]
    kinds: ClassVar[tuple[str, ...]]
    api_base: ClassVar[str] = ""
    timeout: ClassVar[float] = 20.0

    def __init__(self, credential: dict[str, Any], http: httpx.Client | None = None):
        self.credential = credential
        self.http = http or httpx.Client(timeout=self.timeout, follow_redirects=True)

    # --- provider API helpers -----------------------------------------------------------

    def auth_headers(self) -> dict[str, str]:
        return {}

    def request(self, method: str, url: str, **kwargs) -> httpx.Response:
        bucket_for(self.provider).acquire()
        headers = {**self.auth_headers(), **kwargs.pop("headers", {})}
        try:
            resp = self.http.request(method, url, headers=headers, **kwargs)
        except httpx.TimeoutException as exc:
            raise ProviderUnavailable(f"{self.provider} timed out: {exc}") from exc
        except httpx.TransportError as exc:
            raise ProviderUnavailable(f"{self.provider} unreachable: {exc}") from exc
        if resp.status_code in (401, 403):
            raise AuthError(f"{self.provider} rejected the credential ({resp.status_code})")
        if resp.status_code == 429:
            retry_after = resp.headers.get("retry-after")
            raise ProviderUnavailable(
                f"{self.provider} rate limited", float(retry_after) if retry_after else None
            )
        if resp.status_code >= 500:
            raise ProviderUnavailable(f"{self.provider} returned {resp.status_code}")
        return resp

    def api(self, method: str, path: str, **kwargs) -> Any:
        resp = self.request(method, self.api_base + path, **kwargs)
        if resp.status_code == 404:
            raise AdapterError(f"{self.provider}: not found ({path})")
        if resp.status_code >= 400:
            raise AdapterError(f"{self.provider} returned {resp.status_code}: {resp.text[:200]}")
        return resp.json() if resp.content else {}

    # --- contract ------------------------------------------------------------------------

    def verify(self) -> None:
        """Raise AuthError if the credential does not work."""
        raise NotImplementedError

    def discover(self) -> list[DiscoveredResource]:
        return []

    def observe(self, resource: Resource) -> Observation:
        raise NotImplementedError

    def keep_safe(self, resource: Resource) -> ActionResult:
        return ActionResult(ok=True, detail="No keep-safe action needed for this platform.")

    def wake(self, resource: Resource) -> ActionResult:
        return ActionResult(ok=True, detail="This resource does not need waking.")

    # --- shared helpers ------------------------------------------------------------------

    def probe_origin(self, url: str, path: str = "") -> ActionResult:
        """Send a real, uncached request to the origin and reject edge-cache hits."""
        target = url.rstrip("/") + (path or "")
        sep = "&" if "?" in target else "?"
        target = f"{target}{sep}_stillalive={int(time.time() * 1000)}"
        started = time.monotonic()
        try:
            resp = self.http.get(
                target,
                headers={"Cache-Control": "no-cache", "Pragma": "no-cache"},
                timeout=httpx.Timeout(10.0, read=180.0),
            )
        except httpx.HTTPError as exc:
            raise ProviderUnavailable(f"origin unreachable: {exc}") from exc
        elapsed = round(time.monotonic() - started, 2)
        cache = (resp.headers.get("cf-cache-status") or resp.headers.get("x-cache") or "").lower()
        if "hit" in cache:
            return ActionResult(
                ok=False,
                detail="Response came from an edge cache and never reached the origin.",
                response={"status": resp.status_code, "cache": cache, "seconds": elapsed},
            )
        return ActionResult(
            ok=resp.status_code < 500,
            detail=f"Origin answered {resp.status_code} in {elapsed}s.",
            response={"status": resp.status_code, "seconds": elapsed},
            activity_at=utcnow() if resp.status_code < 500 else None,
        )
