from fastapi import APIRouter
from sqlalchemy import text

from stillalive import __version__
from stillalive.adapters import ADAPTERS
from stillalive.db import session_scope, utcnow
from stillalive.rules import load_rules
from stillalive.schemas import RuleOut

router = APIRouter(tags=["meta"])


@router.get("/health")
def health() -> dict:
    with session_scope() as session:
        session.execute(text("select 1"))
    return {"ok": True, "version": __version__}


@router.get("/providers")
def providers() -> list[dict]:
    return [{"provider": name, "kinds": list(cls.kinds)} for name, cls in sorted(ADAPTERS.items())]


@router.get("/rules", response_model=list[RuleOut])
def rules() -> list[RuleOut]:
    now = utcnow()
    return [
        RuleOut(
            provider=r.provider,
            kind=r.kind,
            version=r.version,
            source_url=r.source_url,
            verified_at=r.verified_at,
            stale=r.is_stale(now),
            rule=r.data,
        )
        for r in sorted(load_rules().values(), key=lambda r: (r.provider, r.kind))
    ]
