from stillalive.adapters.base import (
    ActionResult,
    Adapter,
    AdapterError,
    Observation,
    ProviderUnavailable,
)
from stillalive.db import utcnow
from stillalive.models import Resource
from stillalive.models import ResourceStateValue as S

CLOUD_API = "https://api.cloud.qdrant.io/api/cluster/v1"


class QdrantAdapter(Adapter):
    """Qdrant Cloud free clusters: suspended after a week unused, deleted 3 weeks later.

    Credential: {"api_key": cluster key} and optionally {"management_key", "account_id"} for
    the Qdrant Cloud API, which reports suspension directly instead of inferring it.
    """

    provider = "qdrant"
    kinds = ("vector_db",)

    def _cluster_headers(self) -> dict[str, str]:
        return {"api-key": self.credential["api_key"]}

    def _cluster(self, method: str, resource: Resource, path: str, **kwargs):
        if not resource.url:
            raise AdapterError("Qdrant resource needs the cluster URL")
        resp = self.request(
            method, resource.url.rstrip("/") + path, headers=self._cluster_headers(), **kwargs
        )
        if resp.status_code >= 400:
            raise AdapterError(f"qdrant returned {resp.status_code}: {resp.text[:200]}")
        return resp.json()

    def verify(self) -> None:
        pass  # cluster keys are verified per resource on first observation

    def observe(self, resource: Resource) -> Observation:
        if self.credential.get("management_key") and resource.external_id:
            return self._observe_cloud(resource)
        try:
            data = self._cluster("GET", resource, "/collections")
        except ProviderUnavailable as exc:
            # Without the management API an unreachable cluster could be suspended or an
            # outage; report unknown and let the policy engine use the inactivity clock.
            return Observation(state=S.unknown, detail=f"Cluster unreachable: {exc}")
        count = len(data.get("result", {}).get("collections", []))
        return Observation(state=S.active, detail=f"Cluster reachable, {count} collections.")

    def _observe_cloud(self, resource: Resource) -> Observation:
        url = f"{CLOUD_API}/accounts/{self.credential['account_id']}/clusters/{resource.external_id}"
        resp = self.request(
            "GET", url, headers={"Authorization": f"apikey {self.credential['management_key']}"}
        )
        if resp.status_code == 404:
            return Observation(state=S.deleted, detail="Qdrant Cloud no longer lists the cluster.")
        if resp.status_code >= 400:
            raise AdapterError(f"qdrant cloud returned {resp.status_code}")
        body = resp.json()
        cluster = body.get("cluster", body)
        phase = str((cluster.get("state") or {}).get("phase", "")).lower()
        if "suspend" in phase:
            state = S.suspended
        elif phase in {"healthy", "running", "ready"}:
            state = S.active
        elif "delet" in phase:
            state = S.deleted
        else:
            state = S.unknown
        return Observation(state=state, detail=f"Qdrant Cloud phase: {phase or 'unknown'}.")

    def keep_safe(self, resource: Resource) -> ActionResult:
        data = self._cluster("GET", resource, "/collections")
        collections = [c["name"] for c in data.get("result", {}).get("collections", [])]
        target = (resource.settings or {}).get("collection") or (collections[0] if collections else None)
        if target:
            self._cluster(
                "POST",
                resource,
                f"/collections/{target}/points/scroll",
                json={"limit": 1, "with_payload": False, "with_vector": False},
            )
            detail = f"Listed collections and read one point from '{target}'."
        else:
            detail = "Listed collections (cluster has none to read from)."
        return ActionResult(
            ok=True,
            detail=detail,
            response={"collections": len(collections)},
            activity_at=utcnow(),
        )
