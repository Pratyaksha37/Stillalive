from datetime import datetime, timedelta

from stillalive.adapters.base import (
    ActionResult,
    Adapter,
    AdapterError,
    DiscoveredResource,
    Observation,
)
from stillalive.db import utcnow
from stillalive.models import Resource
from stillalive.models import ResourceStateValue as S


def _parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


class RenderAdapter(Adapter):
    """Render web services (sleep after 15 min idle) and Postgres (expires after 30 days)."""

    provider = "render"
    kinds = ("web_service", "postgres")
    api_base = "https://api.render.com/v1"

    def auth_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.credential['api_key']}", "Accept": "application/json"}

    def verify(self) -> None:
        self.api("GET", "/owners", params={"limit": 1})

    def discover(self) -> list[DiscoveredResource]:
        found: list[DiscoveredResource] = []
        for item in self.api("GET", "/services", params={"limit": 100}):
            svc = item.get("service", item)
            if svc.get("type") != "web_service":
                continue
            found.append(
                DiscoveredResource(
                    kind="web_service",
                    name=svc.get("name", svc["id"]),
                    external_id=svc["id"],
                    url=(svc.get("serviceDetails") or {}).get("url"),
                    settings={"plan": (svc.get("serviceDetails") or {}).get("plan")},
                )
            )
        for item in self.api("GET", "/postgres", params={"limit": 100}):
            db = item.get("postgres", item)
            found.append(
                DiscoveredResource(
                    kind="postgres",
                    name=db.get("name", db["id"]),
                    external_id=db["id"],
                    settings={"plan": db.get("plan"), "version": db.get("version")},
                )
            )
        return found

    def observe(self, resource: Resource) -> Observation:
        if resource.kind == "postgres":
            return self._observe_postgres(resource)
        return self._observe_web(resource)

    def _observe_web(self, resource: Resource) -> Observation:
        if not resource.external_id:
            # URL-only resource: no API view, state comes from the policy engine's idle clock.
            return Observation(state=S.unknown, detail="Added by URL; state inferred from activity.")
        svc = self.api("GET", f"/services/{resource.external_id}")
        if svc.get("suspended") == "suspended":
            return Observation(state=S.suspended, detail="Service is suspended on Render.", raw=svc)
        # Render's API does not expose free-tier sleep; the policy engine derives it from
        # the last real request and the 15-minute idle rule.
        return Observation(state=S.active, detail="Service is deployed.", raw={"id": svc.get("id")})

    def _observe_postgres(self, resource: Resource) -> Observation:
        db = self.api("GET", f"/postgres/{resource.external_id}")
        expires_at = _parse_ts(db.get("expiresAt"))
        status = (db.get("status") or "").lower()
        if status in {"suspended", "unavailable"}:
            state = S.suspended
        elif expires_at and expires_at <= utcnow():
            state = S.deleted
        elif expires_at and expires_at - utcnow() <= timedelta(days=7):
            state = S.expiring
        else:
            state = S.active
        detail = f"Expires {expires_at:%b %d, %Y}." if expires_at else "No expiry date reported."
        return Observation(
            state=state,
            expires_at=expires_at,
            detail=detail,
            raw={"status": status, "plan": db.get("plan")},
        )

    def wake(self, resource: Resource) -> ActionResult:
        if resource.kind != "web_service":
            return super().wake(resource)
        if not resource.url:
            raise AdapterError("Render web service has no URL to wake")
        path = (resource.settings or {}).get("wake_path", "")
        result = self.probe_origin(resource.url, path)
        if resource.external_id and self.credential:
            # Tag the wake with the live deploy so a slow boot can be traced to a commit.
            try:
                deploys = self.api("GET", f"/services/{resource.external_id}/deploys", params={"limit": 1})
                deploy = (deploys[0].get("deploy", deploys[0])) if deploys else {}
                result.response["deploy_id"] = deploy.get("id")
                result.response["commit"] = ((deploy.get("commit") or {}).get("id") or "")[:7]
            except Exception:  # the wake itself succeeded; the tag is best effort
                pass
        return result

    # --- migration support (owner-approved actions only) ---------------------------------

    def postgres(self, postgres_id: str) -> dict:
        return self.api("GET", f"/postgres/{postgres_id}")

    def connection_string(self, postgres_id: str) -> str:
        info = self.api("GET", f"/postgres/{postgres_id}/connection-info")
        value = info.get("externalConnectionString")
        if not value:
            raise AdapterError("Render did not return an external connection string")
        return value

    def create_postgres(self, name: str, like: dict) -> dict:
        owner = (like.get("owner") or {}).get("id") or like.get("ownerId")
        if not owner:
            raise AdapterError("cannot tell which Render workspace owns the source database")
        body = {"name": name, "plan": "free", "ownerId": owner, "version": like.get("version")}
        if like.get("region"):
            body["region"] = like["region"]
        return self.api("POST", "/postgres", json=body)

    def delete_postgres(self, postgres_id: str) -> None:
        self.api("DELETE", f"/postgres/{postgres_id}")

    def get_env_var(self, service_id: str, key: str) -> str | None:
        try:
            return self.api("GET", f"/services/{service_id}/env-vars/{key}").get("value")
        except AdapterError:
            return None

    def set_env_var(self, service_id: str, key: str, value: str) -> None:
        self.api("PUT", f"/services/{service_id}/env-vars/{key}", json={"value": value})

    def deploy(self, service_id: str) -> str:
        return self.api("POST", f"/services/{service_id}/deploys", json={}).get("id", "")
