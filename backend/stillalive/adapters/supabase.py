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

_STATUS = {
    "ACTIVE_HEALTHY": S.active,
    "ACTIVE_UNHEALTHY": S.active,
    "INACTIVE": S.suspended,
    "PAUSING": S.suspended,
    "PAUSE_FAILED": S.suspended,
    "COMING_UP": S.sleeping,
    "RESTORING": S.sleeping,
    "RESTARTING": S.sleeping,
    "UPGRADING": S.sleeping,
    "REMOVED": S.deleted,
    "GOING_DOWN": S.deleted,
}

KEEP_SAFE_QUERY = "select now() as stillalive_keep_safe"


class SupabaseAdapter(Adapter):
    """Free projects pause after 7 days of low database activity; restorable for 90 days."""

    provider = "supabase"
    kinds = ("postgres",)
    api_base = "https://api.supabase.com/v1"

    def auth_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.credential['access_token']}"}

    def verify(self) -> None:
        self.api("GET", "/projects")

    def discover(self) -> list[DiscoveredResource]:
        return [
            DiscoveredResource(
                kind="postgres",
                name=p.get("name", p["id"]),
                external_id=p["id"],
                url=f"https://{p['id']}.supabase.co",
                settings={"region": p.get("region")},
            )
            for p in self.api("GET", "/projects")
        ]

    def observe(self, resource: Resource) -> Observation:
        project = self.api("GET", f"/projects/{resource.external_id}")
        status = project.get("status", "UNKNOWN")
        state = _STATUS.get(status, S.unknown)
        detail = f"Supabase reports {status}."
        if state is S.suspended:
            detail += " Restorable for up to 90 days after pausing."
        return Observation(state=state, detail=detail, raw={"status": status})

    def keep_safe(self, resource: Resource) -> ActionResult:
        # A real database read: this is the activity Supabase counts.
        result = self.api(
            "POST",
            f"/projects/{resource.external_id}/database/query",
            json={"query": KEEP_SAFE_QUERY, "read_only": True},
        )
        if not isinstance(result, list):
            raise AdapterError(f"unexpected query response: {str(result)[:200]}")
        return ActionResult(
            ok=True,
            detail="Ran a read-only query against the project database.",
            response={"rows": len(result)},
            activity_at=utcnow(),
        )

    def restore(self, resource: Resource) -> ActionResult:
        self.api("POST", f"/projects/{resource.external_id}/restore")
        return ActionResult(
            ok=True,
            detail="Requested a restore of the paused project.",
            undo="Pause the project again from the Supabase dashboard.",
        )
