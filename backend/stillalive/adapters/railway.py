from stillalive.adapters.base import (
    ActionResult,
    Adapter,
    AdapterError,
    DiscoveredResource,
    Observation,
)
from stillalive.models import Resource
from stillalive.models import ResourceStateValue as S

_DEPLOY_STATE = {
    "SUCCESS": S.active,
    "SLEEPING": S.sleeping,
    "REMOVED": S.deleted,
    "BUILDING": S.sleeping,
    "DEPLOYING": S.sleeping,
    "INITIALIZING": S.sleeping,
    "QUEUED": S.sleeping,
}


class RailwayAdapter(Adapter):
    """Railway services sleep after minutes without outbound traffic; databases keep their data."""

    provider = "railway"
    kinds = ("web_service", "database")
    api_base = "https://backboard.railway.com/graphql/v2"

    def auth_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.credential['token']}"}

    def gql(self, query: str, variables: dict | None = None) -> dict:
        resp = self.request("POST", self.api_base, json={"query": query, "variables": variables or {}})
        body = resp.json() if resp.content else {}
        if resp.status_code >= 400 or body.get("errors"):
            raise AdapterError(f"railway: {body.get('errors') or resp.status_code}")
        return body["data"]

    def verify(self) -> None:
        self.gql("query { me { id } }")

    def discover(self) -> list[DiscoveredResource]:
        data = self.gql(
            "query { me { projects { edges { node { id name services { edges { node { id name } } } } } } } }"
        )
        found = []
        for p in data["me"]["projects"]["edges"]:
            for s in p["node"]["services"]["edges"]:
                svc = s["node"]
                found.append(
                    DiscoveredResource(
                        kind="web_service",
                        name=f"{p['node']['name']}/{svc['name']}",
                        external_id=svc["id"],
                    )
                )
        return found

    def observe(self, resource: Resource) -> Observation:
        if not resource.external_id:
            return Observation(state=S.unknown, detail="Added by URL; state inferred from activity.")
        data = self.gql(
            "query($id: String!) { deployments(first: 1, input: {serviceId: $id}) "
            "{ edges { node { id status } } } }",
            {"id": resource.external_id},
        )
        edges = data["deployments"]["edges"]
        if not edges:
            return Observation(state=S.unknown, detail="No deployments found.")
        status = edges[0]["node"]["status"]
        state = _DEPLOY_STATE.get(status, S.unknown)
        return Observation(
            state=state, detail=f"Latest deployment is {status.lower()}.", raw={"status": status}
        )

    def wake(self, resource: Resource) -> ActionResult:
        if not resource.url:
            return ActionResult(ok=True, detail="No public URL; Railway wakes it on the next connection.")
        return self.probe_origin(resource.url, (resource.settings or {}).get("wake_path", ""))
