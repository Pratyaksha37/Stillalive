"""Provider status pages (Atlassian Statuspage format), used to tell an outage from a broken
resource before alerting or acting."""

import time

import httpx

_CACHE: dict[str, tuple[float, str]] = {}
TTL = 300.0


def indicator(url: str, http: httpx.Client | None = None) -> str:
    """Return 'none', 'minor', 'major', 'critical' or 'unknown'."""
    cached = _CACHE.get(url)
    if cached and time.monotonic() - cached[0] < TTL:
        return cached[1]
    client = http or httpx.Client(timeout=5)
    try:
        value = client.get(url).json().get("status", {}).get("indicator", "unknown")
    except (httpx.HTTPError, ValueError):
        value = "unknown"
    _CACHE[url] = (time.monotonic(), value)
    return value


def is_incident(url: str | None, http: httpx.Client | None = None) -> bool:
    if not url:
        return False
    return indicator(url, http) in {"major", "critical"}


def clear_cache() -> None:
    _CACHE.clear()
