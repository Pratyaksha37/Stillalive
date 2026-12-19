from stillalive.adapters.base import Adapter, DiscoveredResource, Observation
from stillalive.models import Resource
from stillalive.models import ResourceStateValue as S
from stillalive.rules import get_rule


class NeonAdapter(Adapter):
    """Neon scales compute to zero after 5 idle minutes and resumes in milliseconds: no action."""

    provider = "neon"
    kinds = ("postgres",)
    api_base = "https://console.neon.tech/api/v2"

    def auth_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.credential['api_key']}", "Accept": "application/json"}

    def verify(self) -> None:
        self.api("GET", "/projects", params={"limit": 1})

    def discover(self) -> list[DiscoveredResource]:
        return [
            DiscoveredResource(kind="postgres", name=p.get("name", p["id"]), external_id=p["id"])
            for p in self.api("GET", "/projects").get("projects", [])
        ]

    def observe(self, resource: Resource) -> Observation:
        project = self.api("GET", f"/projects/{resource.external_id}").get("project", {})
        seconds = project.get("compute_time_seconds") or 0
        hours = round(seconds / 3600, 1)
        rule = get_rule("neon", "postgres")
        allowance = rule.get("free_compute_hours_per_month") if rule else None
        detail = f"Healthy; scales to zero. {hours} compute hours used this period"
        raw = {"compute_hours": hours}
        if allowance:
            share = hours / allowance
            raw["compute_share"] = round(share, 3)
            detail += f" of {allowance}"
            if share >= 0.8:
                detail += f" ({share:.0%}: close to the free limit)"
        return Observation(state=S.active, detail=detail + ".", raw=raw)
