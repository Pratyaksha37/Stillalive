"""Versioned free-tier rules. YAML is the source; the `provider_rules` table holds every version."""

from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from sqlalchemy import select
from sqlalchemy.orm import Session

from stillalive.models import ProviderRule

RULES_FILE = Path(__file__).with_name("rules.yaml")
STALE_AFTER = timedelta(days=30)


@dataclass(frozen=True)
class Rule:
    provider: str
    kind: str
    version: int
    source_url: str
    verified_at: datetime
    status_page: str | None = None
    data: dict[str, Any] = field(default_factory=dict)

    def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, default)

    @property
    def failure_class(self) -> str:
        return self.data["failure_class"]

    def is_stale(self, now: datetime) -> bool:
        return now - self.verified_at > STALE_AFTER


def _to_dt(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=UTC)
    return datetime.fromisoformat(str(value)).replace(tzinfo=UTC)


def _parse(entry: dict) -> Rule:
    return Rule(
        provider=entry["provider"],
        kind=entry["kind"],
        version=int(entry["version"]),
        source_url=entry["source_url"],
        verified_at=_to_dt(entry["verified_at"]),
        status_page=entry.get("status_page"),
        data=dict(entry["rule"]),
    )


@lru_cache
def load_rules(path: str | None = None) -> dict[tuple[str, str], Rule]:
    raw = yaml.safe_load(Path(path or RULES_FILE).read_text())
    rules: dict[tuple[str, str], Rule] = {}
    for entry in raw:
        rule = _parse(entry)
        key = (rule.provider, rule.kind)
        if key not in rules or rules[key].version < rule.version:
            rules[key] = rule
    return rules


def get_rule(provider: str, kind: str) -> Rule | None:
    return load_rules().get((provider, kind))


def sync_rules(session: Session) -> int:
    """Insert any rule version from the YAML file that the database does not have yet."""
    added = 0
    for rule in load_rules().values():
        exists = session.scalar(
            select(ProviderRule.id).where(
                ProviderRule.provider == rule.provider,
                ProviderRule.kind == rule.kind,
                ProviderRule.version == rule.version,
            )
        )
        if exists:
            continue
        payload = dict(rule.data)
        if rule.status_page:
            payload["status_page"] = rule.status_page
        session.add(
            ProviderRule(
                provider=rule.provider,
                kind=rule.kind,
                version=rule.version,
                rule=payload,
                source_url=rule.source_url,
                verified_at=rule.verified_at,
            )
        )
        added += 1
    return added


def stale_rules(now: datetime) -> list[Rule]:
    return [r for r in load_rules().values() if r.is_stale(now)]
