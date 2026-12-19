"""`.lifecycle.yml`: projects, resources, dependencies and warm windows as versioned config.

Applied through the public API, so the CLI and the GitHub Action never touch the database.
Matching is by name: projects by name, resources by name within their project.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import yaml
from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator

DAY_NAMES = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}


class ResourceSpec(BaseModel):
    name: str
    provider: str
    kind: str
    connection: str | None = None  # connection label
    external_id: str | None = None
    url: str | None = None
    depends_on: list[str] = []
    settings: dict[str, Any] = {}

    @model_validator(mode="after")
    def needs_target(self) -> ResourceSpec:
        if not self.external_id and not self.url:
            raise ValueError(f"resource '{self.name}' needs external_id or url")
        return self


class WindowSpec(BaseModel):
    label: str = ""
    days: list[str | int] = ["mon", "tue", "wed", "thu", "fri"]
    start: str = "09:00"
    end: str = "18:00"

    @field_validator("days")
    @classmethod
    def to_numbers(cls, v: list[str | int]) -> list[int]:
        out = []
        for d in v:
            if isinstance(d, int) and 0 <= d <= 6:
                out.append(d)
            elif isinstance(d, str) and d[:3].lower() in DAY_NAMES:
                out.append(DAY_NAMES[d[:3].lower()])
            else:
                raise ValueError(f"unknown day '{d}'")
        return sorted(set(out))


class ProjectSpec(BaseModel):
    name: str
    smart_link: str | None = None
    redirect_url: str | None = None
    fallback_url: str | None = None
    priority: int = 100
    health_check: dict[str, Any] = {}
    resources: list[ResourceSpec] = []
    warm_windows: list[WindowSpec] = []

    @model_validator(mode="after")
    def deps_exist(self) -> ProjectSpec:
        names = [r.name for r in self.resources]
        if len(names) != len(set(names)):
            raise ValueError(f"project '{self.name}' has duplicate resource names")
        for r in self.resources:
            missing = [d for d in r.depends_on if d not in names]
            if missing:
                raise ValueError(f"'{r.name}' depends on unknown resources: {missing}")
        return self


class LifecycleFile(BaseModel):
    version: int = Field(1, ge=1, le=1)
    projects: list[ProjectSpec]


def load(path: str | Path) -> LifecycleFile:
    raw = yaml.safe_load(Path(path).read_text()) or {}
    return LifecycleFile.model_validate(raw)


def validate(path: str | Path) -> list[str]:
    try:
        load(path)
    except FileNotFoundError:
        return [f"{path} not found"]
    except (ValidationError, yaml.YAMLError) as exc:
        return [str(exc)]
    return []


class Applier:
    def __init__(self, client: httpx.Client, dry_run: bool = False):
        self.client = client
        self.dry_run = dry_run
        self.changes: list[str] = []

    def _call(self, method: str, path: str, **kwargs) -> Any:
        resp = self.client.request(method, f"/api{path}", **kwargs)
        if resp.status_code >= 400:
            raise RuntimeError(f"{method} {path} failed ({resp.status_code}): {resp.text[:300]}")
        return resp.json() if resp.content else None

    def _write(self, method: str, path: str, summary: str, **kwargs) -> Any:
        self.changes.append(summary)
        if self.dry_run:
            return None
        return self._call(method, path, **kwargs)

    def apply(self, spec: LifecycleFile, prune: bool = False) -> list[str]:
        connections = {c["label"]: c for c in self._call("GET", "/connections")}
        existing = {p["name"]: p for p in self._call("GET", "/projects")}
        for ps in spec.projects:
            self._apply_project(ps, existing.get(ps.name), connections, prune)
        if prune:
            wanted = {p.name for p in spec.projects}
            for name, p in existing.items():
                if name not in wanted:
                    self._write("DELETE", f"/projects/{p['id']}", f"delete project {name}")
        return self.changes

    def _apply_project(self, ps: ProjectSpec, current: dict | None, connections: dict, prune: bool) -> None:
        body = {
            "name": ps.name,
            "smart_link_slug": ps.smart_link,
            "redirect_url": ps.redirect_url,
            "fallback_url": ps.fallback_url,
            "priority": ps.priority,
            "health_check": ps.health_check,
        }
        if current is None:
            current = self._write("POST", "/projects", f"create project {ps.name}", json=body) or {
                "id": f"<new:{ps.name}>",
                "resources": [],
            }
        else:
            changed = {k: v for k, v in body.items() if current.get(k) != v}
            if changed:
                self._write(
                    "PATCH",
                    f"/projects/{current['id']}",
                    f"update project {ps.name}: {sorted(changed)}",
                    json=changed,
                )
        pid = current["id"]
        by_name = {r["name"]: r for r in current.get("resources", [])}

        # Pass 1: create or update resources without dependencies.
        for rs in ps.resources:
            conn_id = None
            if rs.connection:
                if rs.connection not in connections:
                    raise RuntimeError(
                        f"no connection labelled '{rs.connection}'; add it in the dashboard first"
                    )
                conn_id = connections[rs.connection]["id"]
            if rs.name not in by_name:
                created = self._write(
                    "POST",
                    f"/projects/{pid}/resources",
                    f"add {rs.provider} {rs.kind} {rs.name} to {ps.name}",
                    json={
                        "provider": rs.provider,
                        "kind": rs.kind,
                        "name": rs.name,
                        "connection_id": conn_id,
                        "external_id": rs.external_id,
                        "url": rs.url,
                        "settings": rs.settings,
                    },
                )
                by_name[rs.name] = created or {"id": f"<new:{rs.name}>", "depends_on": []}
            else:
                cur = by_name[rs.name]
                patch = {k: v for k, v in {"url": rs.url, "settings": rs.settings}.items() if cur.get(k) != v}
                if patch:
                    self._write(
                        "PATCH", f"/resources/{cur['id']}", f"update {rs.name}: {sorted(patch)}", json=patch
                    )

        # Pass 2: dependencies by name.
        for rs in ps.resources:
            cur = by_name[rs.name]
            wanted = sorted(by_name[d]["id"] for d in rs.depends_on)
            if sorted(cur.get("depends_on") or []) != wanted:
                self._write(
                    "PATCH",
                    f"/resources/{cur['id']}",
                    f"{rs.name} depends on {rs.depends_on or 'nothing'}",
                    json={"depends_on": wanted},
                )

        if prune:
            wanted_names = {r.name for r in ps.resources}
            for name, r in by_name.items():
                if name not in wanted_names:
                    self._write("DELETE", f"/resources/{r['id']}", f"stop watching {name}")

        # Warm windows: replace scheduled windows when they differ (boosts are left alone).
        if pid.startswith("<new"):
            current_windows = []
        else:
            current_windows = [
                w for w in self._call("GET", f"/projects/{pid}/windows") if w["kind"] == "schedule"
            ]
        want = [
            {"label": w.label, "days": w.days, "start_local": w.start, "end_local": w.end}
            for w in ps.warm_windows
        ]
        have = [
            {
                "label": w["label"],
                "days": w["days"],
                "start_local": w["start_local"],
                "end_local": w["end_local"],
            }
            for w in current_windows
        ]
        if sorted(map(str, want)) != sorted(map(str, have)):
            for w in current_windows:
                self._write("DELETE", f"/windows/{w['id']}", f"remove warm window {w['label'] or w['id']}")
            for w in want:
                self._write("POST", f"/projects/{pid}/windows", f"add warm window {w['label']}", json=w)
