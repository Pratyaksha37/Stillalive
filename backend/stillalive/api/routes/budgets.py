from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from stillalive import budget, events, migrate
from stillalive.adapters.base import AdapterError, AuthError, ProviderUnavailable
from stillalive.api.deps import current_user, owned_project, owned_resource
from stillalive.db import get_session, utcnow
from stillalive.models import Actor, Migration, User, WarmWindow

router = APIRouter(tags=["budgets and migrations"])


# --- warm windows -----------------------------------------------------------------------


class WindowIn(BaseModel):
    label: str = ""
    days: list[int] = Field(default=[0, 1, 2, 3, 4])
    start_local: str = Field(default="09:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    end_local: str = Field(default="18:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    enabled: bool = True

    @field_validator("days")
    @classmethod
    def valid_days(cls, v: list[int]) -> list[int]:
        if not v or any(d not in range(7) for d in v):
            raise ValueError("days are 0 (Monday) to 6 (Sunday)")
        return sorted(set(v))


class WindowOut(BaseModel):
    id: str
    project_id: str
    kind: str
    label: str
    days: list[int]
    start_local: str
    end_local: str
    starts_at: datetime | None
    ends_at: datetime | None
    enabled: bool

    model_config = {"from_attributes": True}


def _owned_window(session: Session, user: User, window_id: str) -> WarmWindow:
    window = session.get(WarmWindow, window_id)
    if window is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "window not found")
    owned_project(window.project_id, user, session)
    return window


@router.get("/projects/{project_id}/windows", response_model=list[WindowOut])
def list_windows(
    project_id: str, user: User = Depends(current_user), session: Session = Depends(get_session)
):
    project = owned_project(project_id, user, session)
    return session.scalars(select(WarmWindow).where(WarmWindow.project_id == project.id)).all()


@router.post("/projects/{project_id}/windows", response_model=WindowOut, status_code=201)
def add_window(
    project_id: str,
    body: WindowIn,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
):
    project = owned_project(project_id, user, session)
    window = WarmWindow(project_id=project.id, kind="schedule", **body.model_dump())
    session.add(window)
    session.flush()
    events.record(session, "warm_window_added", user_id=user.id, actor=Actor.user, window_id=window.id)
    return window


@router.post("/projects/{project_id}/boost", response_model=WindowOut, status_code=201)
def applied_today(
    project_id: str, user: User = Depends(current_user), session: Session = Depends(get_session)
):
    """'Applied today': keep the project warm in recruiter hours for 72 hours."""
    project = owned_project(project_id, user, session)
    window = budget.boost_window(project, utcnow())
    session.add(window)
    session.flush()
    events.record(
        session,
        "warm_window_added",
        user_id=user.id,
        actor=Actor.user,
        window_id=window.id,
        detail="Applied today: warm 09:00-18:00 for 72 hours.",
    )
    return window


@router.patch("/windows/{window_id}", response_model=WindowOut)
def update_window(
    window_id: str,
    body: WindowIn,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
):
    window = _owned_window(session, user, window_id)
    for key, value in body.model_dump(exclude_unset=True).items():
        setattr(window, key, value)
    return window


@router.delete("/windows/{window_id}", status_code=204)
def delete_window(
    window_id: str, user: User = Depends(current_user), session: Session = Depends(get_session)
):
    session.delete(_owned_window(session, user, window_id))


@router.get("/budget")
def get_budget(user: User = Depends(current_user), session: Session = Depends(get_session)) -> list[dict]:
    plans = budget.plan_user(session, user, utcnow())
    return [
        {
            "pool": p.key,
            "provider": p.provider,
            "allowance_hours": p.allowance,
            "cap_hours": round(p.cap, 1),
            "used_hours": p.used,
            "background_forecast_hours": p.background_forecast,
            "planned_window_hours": p.planned,
            "projected_hours": p.projected,
            "resources": p.resources,
            "windows": [w.__dict__ for w in p.windows],
        }
        for p in plans
    ]


# --- migrations -------------------------------------------------------------------------


class MigrationIn(BaseModel):
    switch_target: dict = {}


class MigrationOut(BaseModel):
    id: str
    resource_id: str
    state: str
    target_external_id: str | None
    switch_target: dict
    backup_sha256: str | None
    log: list[dict]
    detail: str | None
    can_undo: bool = False
    created_at: datetime

    model_config = {"from_attributes": True}


def _out(m: Migration) -> MigrationOut:
    out = MigrationOut.model_validate(m)
    out.can_undo = m.state.value == "completed" and m.undo_ciphertext is not None
    return out


def _owned_migration(session: Session, user: User, migration_id: str) -> Migration:
    m = session.get(Migration, migration_id)
    if m is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "migration not found")
    owned_resource(m.resource_id, user, session)
    return m


def _guard(fn):
    try:
        return fn()
    except migrate.MigrationError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    except (AdapterError, AuthError) as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    except ProviderUnavailable as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from exc


@router.get("/resources/{resource_id}/migrations", response_model=list[MigrationOut])
def list_migrations(
    resource_id: str, user: User = Depends(current_user), session: Session = Depends(get_session)
):
    resource = owned_resource(resource_id, user, session)
    stmt = select(Migration).where(Migration.resource_id == resource.id).order_by(Migration.created_at.desc())
    return [_out(m) for m in session.scalars(stmt)]


@router.post("/resources/{resource_id}/migrations", response_model=MigrationOut, status_code=201)
def plan_migration(
    resource_id: str,
    body: MigrationIn,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
):
    resource = owned_resource(resource_id, user, session)
    return _out(_guard(lambda: migrate.plan(session, resource, body.switch_target)))


@router.patch("/migrations/{migration_id}", response_model=MigrationOut)
def set_switch_target(
    migration_id: str,
    body: MigrationIn,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
):
    m = _owned_migration(session, user, migration_id)
    if m.state.value in ("switching", "completed"):
        raise HTTPException(status.HTTP_409_CONFLICT, "switch already happened")
    m.switch_target = body.switch_target
    return _out(m)


@router.post("/migrations/{migration_id}/approve", response_model=MigrationOut)
def approve_migration(
    migration_id: str, user: User = Depends(current_user), session: Session = Depends(get_session)
):
    m = _owned_migration(session, user, migration_id)
    return _out(_guard(lambda: migrate.approve(session, m, user.id)))


@router.post("/migrations/{migration_id}/cancel", response_model=MigrationOut)
def cancel_migration(
    migration_id: str, user: User = Depends(current_user), session: Session = Depends(get_session)
):
    m = _owned_migration(session, user, migration_id)
    return _out(_guard(lambda: migrate.cancel(session, m)))


@router.post("/migrations/{migration_id}/undo", response_model=MigrationOut)
def undo_migration(
    migration_id: str, user: User = Depends(current_user), session: Session = Depends(get_session)
):
    m = _owned_migration(session, user, migration_id)
    return _out(_guard(lambda: migrate.undo_switch(session, m)))
