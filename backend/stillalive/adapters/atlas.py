import httpx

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

ACCEPT = "application/vnd.atlas.2023-02-01+json"


class AtlasAdapter(Adapter):
    """MongoDB Atlas free clusters are paused after 30 days without connections.

    Credential: public_key, private_key and group_id for the Admin API (digest auth), plus an
    optional read-only connection_string used for the keep-safe read.
    """

    provider = "mongodb_atlas"
    kinds = ("mongodb",)
    api_base = "https://cloud.mongodb.com/api/atlas/v2"

    def request(self, method: str, url: str, **kwargs) -> httpx.Response:
        kwargs.setdefault(
            "auth", httpx.DigestAuth(self.credential["public_key"], self.credential["private_key"])
        )
        headers = {"Accept": ACCEPT, **kwargs.pop("headers", {})}
        if "json" in kwargs:
            headers["Content-Type"] = ACCEPT
        return super().request(method, url, headers=headers, **kwargs)

    @property
    def group(self) -> str:
        return self.credential["group_id"]

    def verify(self) -> None:
        self.api("GET", f"/groups/{self.group}")

    def discover(self) -> list[DiscoveredResource]:
        body = self.api("GET", f"/groups/{self.group}/clusters")
        return [
            DiscoveredResource(kind="mongodb", name=c["name"], external_id=c["name"])
            for c in body.get("results", [])
        ]

    def observe(self, resource: Resource) -> Observation:
        c = self.api("GET", f"/groups/{self.group}/clusters/{resource.external_id}")
        if c.get("paused"):
            return Observation(
                state=S.suspended,
                detail="Cluster is paused. Resume it from Atlas or here.",
                raw={"paused": True},
            )
        state_name = c.get("stateName", "")
        state = {"IDLE": S.active, "DELETED": S.deleted, "DELETING": S.deleted}.get(state_name, S.unknown)
        return Observation(state=state, detail=f"Atlas reports {state_name or 'unknown'}.")

    def keep_safe(self, resource: Resource) -> ActionResult:
        uri = self.credential.get("connection_string")
        if not uri:
            raise AdapterError("add a read-only connection string to keep this cluster active")
        try:
            from pymongo import MongoClient  # optional dependency: pip install stillalive[mongo]
        except ImportError as exc:
            raise AdapterError("pymongo is not installed on the worker") from exc
        client = MongoClient(uri, serverSelectionTimeoutMS=15000, appname="stillalive")
        try:
            db_name = (resource.settings or {}).get("database") or client.get_default_database().name
            db = client[db_name]
            names = db.list_collection_names()
            if names:
                db[names[0]].find_one({}, {"_id": 1})
        finally:
            client.close()
        return ActionResult(
            ok=True,
            detail=f"Connected and read from database '{db_name}'.",
            response={"collections": len(names)},
            activity_at=utcnow(),
        )

    def resume(self, resource: Resource) -> ActionResult:
        self.api("PATCH", f"/groups/{self.group}/clusters/{resource.external_id}", json={"paused": False})
        return ActionResult(
            ok=True,
            detail="Requested resume of the paused cluster.",
            undo="Pause the cluster again from Atlas.",
        )
