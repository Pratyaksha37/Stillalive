"""TLS certificate and domain expiry for every URL a project depends on."""

import socket
import ssl
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import urlparse

import httpx
from sqlalchemy.orm import Session

from stillalive import alerts, events
from stillalive.models import Project

THRESHOLDS = (("14d", timedelta(days=14)), ("7d", timedelta(days=7)), ("72h", timedelta(hours=72)))
# Platform-managed domains renew automatically and are not the owner's to renew.
MANAGED_SUFFIXES = (
    ".onrender.com",
    ".vercel.app",
    ".up.railway.app",
    ".supabase.co",
    ".qdrant.io",
    ".neon.tech",
    ".mongodb.net",
    ".github.io",
    ".netlify.app",
    ".pages.dev",
    ".workers.dev",
)


@dataclass
class Expiry:
    host: str
    kind: str  # tls | domain
    expires_at: datetime | None
    detail: str = ""


def hosts_for(project: Project) -> set[str]:
    urls = [project.redirect_url, (project.health_check or {}).get("url")]
    urls += [r.url for r in project.resources]
    return {
        urlparse(u).hostname for u in urls if u and urlparse(u).scheme == "https" and urlparse(u).hostname
    }


def tls_expiry(host: str, port: int = 443, timeout: float = 10.0) -> Expiry:
    ctx = ssl.create_default_context()
    try:
        with socket.create_connection((host, port), timeout=timeout) as sock:
            with ctx.wrap_socket(sock, server_hostname=host) as tls:
                cert = tls.getpeercert()
    except (OSError, ssl.SSLError) as exc:
        return Expiry(host, "tls", None, f"TLS check failed: {exc}")
    not_after = datetime.fromtimestamp(ssl.cert_time_to_seconds(cert["notAfter"]), UTC)
    return Expiry(host, "tls", not_after, f"Certificate valid until {not_after:%b %d, %Y}.")


def registrable_domain(host: str) -> str:
    parts = host.split(".")
    # Good enough for common TLDs; two-part public suffixes like .co.uk keep three labels.
    if len(parts) >= 3 and len(parts[-1]) == 2 and parts[-2] in {"co", "com", "org", "net", "ac", "gov"}:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def domain_expiry(host: str, http: httpx.Client | None = None) -> Expiry | None:
    if host.endswith(MANAGED_SUFFIXES):
        return None
    domain = registrable_domain(host)
    client = http or httpx.Client(timeout=15, follow_redirects=True)
    try:
        data = client.get(f"https://rdap.org/domain/{domain}").json()
    except (httpx.HTTPError, ValueError) as exc:
        return Expiry(domain, "domain", None, f"RDAP lookup failed: {exc}")
    for event in data.get("events", []):
        if event.get("eventAction") == "expiration":
            at = datetime.fromisoformat(event["eventDate"].replace("Z", "+00:00"))
            return Expiry(domain, "domain", at, f"Domain registered until {at:%b %d, %Y}.")
    return Expiry(domain, "domain", None, "Registry did not publish an expiry date.")


def check_project(
    session: Session, project: Project, now: datetime, http: httpx.Client | None = None
) -> list[Expiry]:
    results: list[Expiry] = []
    for host in sorted(hosts_for(project)):
        results.append(tls_expiry(host))
        dom = domain_expiry(host, http)
        if dom:
            results.append(dom)
    seen = set()
    for exp in results:
        if exp.expires_at is None or (exp.kind, exp.host) in seen:
            continue
        seen.add((exp.kind, exp.host))
        remaining = exp.expires_at - now
        crossed = [label for label, delta in THRESHOLDS if remaining <= delta]
        if not crossed:
            continue
        what = "TLS certificate" if exp.kind == "tls" else "Domain"
        days = max(remaining.days, 0)
        alerts.dispatch(
            session,
            project.user,
            alerts.Alert(
                subject=f"{what} for {exp.host} expires in {days} days",
                body=(
                    f"{exp.detail} Project: {project.name}.\n\n"
                    + (
                        "Check that automatic renewal is working for this certificate."
                        if exp.kind == "tls"
                        else "Renew the domain with your registrar before it lapses."
                    )
                ),
                dedupe_key=f"{exp.kind}:{exp.host}:{exp.expires_at:%Y%m%d}:{crossed[-1]}",
                priority="high" if remaining <= timedelta(hours=72) else "normal",
            ),
        )
    events.record(
        session,
        "expiry_check",
        user_id=project.user_id,
        project_id=project.id,
        detail="; ".join(f"{e.host} ({e.kind}): {e.detail}" for e in results) or "No HTTPS hosts.",
    )
    return results
