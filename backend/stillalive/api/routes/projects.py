from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from stillalive import events, healthcheck, lifecycle, smartlinks
from stillalive import wake as wakes
from stillalive.adapters import ADAPTERS
from stillalive.api.deps import current_user, owned_project, owned_resource
from stillalive.db import get_session, utcnow
from stillalive.graph import CycleError, wake_levels, wake_order
from stillalive.jobs import queue
from stillalive.models import Actor, Event, Project, ProviderConnection, Resource, User, Wake
from stillalive.rules import get_rule
from stillalive.schemas import (
    CheckOut,
    EventOut,
    LastAction,
    ProjectIn,
    ProjectOut,
    ProjectUpdate,
    ResourceIn,
    ResourceOut,
    ResourceUpdate,
    WakeOut,
)

router = APIRouter(tags=["projects"])

ACTION_EVENTS = ("keep_safe", "wake", "alert_sent", "migration_step", "warm")


def resource_out(session: Session, resource: Resource) -> ResourceOut:
    out = ResourceOut.model_validate(resource)
    last = session.scalars(
        select(Event)
        .where(Event.resource_id == resource.id, Event.type.in_(ACTION_EVENTS))
        .order_by(Event.created_at.desc())
        .limit(1)
    ).first()
    if last is not None:
        summary = last.payload.get("detail") or last.payload.get("subject") or last.type
        out.last_action = LastAction(type=last.type, at=last.created_at, summary=summary)
    return out


def project_out(session: Session, project: Project) -> ProjectOut:
    out = ProjectOut.model_validate(project)
    out.resources = [resource_out(session, r) for r in project.resources]
    return out


def _check_slug(session: Session, slug: str | None, project_id: str | None = None) -> None:
    if not slug:
        return
    clash = session.scalar(select(Project.id).where(Project.smart_link_slug == slug))
    if clash and clash != project_id:
        raise HTTPException(status.HTTP_409_CONFLICT, "smart link slug is taken")


def _validate_dependencies(project: Project, resource_id: str | None, depends_on: list[str]) -> None:
    ids = {r.id for r in project.resources}
    unknown = [d for d in depends_on if d not in ids]
    if unknown:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"dependencies not in this project: {unknown}")
    if resource_id and resource_id in depends_on:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "a resource cannot depend on itself")
    graph = {r.id: list(r.depends_on or []) for r in project.resources}
    if resource_id:
        graph[resource_id] = depends_on
    try:
        wake_order(graph)
    except CycleError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc


# --- projects ---------------------------------------------------------------------------


@router.get("/projects", response_model=list[ProjectOut])
def list_projects(user: User = Depends(current_user), session: Session = Depends(get_session)):
    projects = session.scalars(
        select(Project).where(Project.user_id == user.id).order_by(Project.priority, Project.name)
    )
    return [project_out(session, p) for p in projects]


@router.post("/projects", response_model=ProjectOut, status_code=201)
def create_project(
    body: ProjectIn, user: User = Depends(current_user), session: Session = Depends(get_session)
):
    _check_slug(session, body.smart_link_slug)
    data = body.model_dump(mode="json")
    project = Project(user_id=user.id, **data)
    session.add(project)
    session.flush()
    events.record(session, "project_created", user_id=user.id, actor=Actor.user, project_id=project.id)
    return project_out(session, project)


@router.get("/projects/{project_id}", response_model=ProjectOut)
def get_project(project_id: str, user: User = Depends(current_user), session: Session = Depends(get_session)):
    return project_out(session, owned_project(project_id, user, session))


@router.patch("/projects/{project_id}", response_model=ProjectOut)
def update_project(
    project_id: str,
    body: ProjectUpdate,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
):
    project = owned_project(project_id, user, session)
    data = body.model_dump(mode="json", exclude_unset=True)
    if "smart_link_slug" in data:
        _check_slug(session, data["smart_link_slug"], project.id)
    for key, value in data.items():
        setattr(project, key, value)
    events.record(
        session,
        "project_updated",
        user_id=user.id,
        actor=Actor.user,
        project_id=project.id,
        fields=sorted(data),
    )
    return project_out(session, project)


@router.delete("/projects/{project_id}", status_code=204)
def delete_project(
    project_id: str, user: User = Depends(current_user), session: Session = Depends(get_session)
):
    project = owned_project(project_id, user, session)
    events.record(session, "project_deleted", user_id=user.id, actor=Actor.user, name=project.name)
    session.delete(project)


# --- resources --------------------------------------------------------------------------


@router.post("/projects/{project_id}/resources", response_model=ResourceOut, status_code=201)
def add_resource(
    project_id: str,
    body: ResourceIn,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
):
    project = owned_project(project_id, user, session)
    if body.provider not in ADAPTERS:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"unsupported provider '{body.provider}'")
    if body.kind not in ADAPTERS[body.provider].kinds:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"{body.provider} has no kind '{body.kind}'")
    if body.connection_id:
        conn = session.get(ProviderConnection, body.connection_id)
        if conn is None or conn.user_id != user.id or conn.provider != body.provider:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "connection does not match provider")
    if not body.external_id and not body.url:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "give an external_id or a url")
    _validate_dependencies(project, None, body.depends_on)
    resource = Resource(project_id=project.id, **body.model_dump())
    session.add(resource)
    session.flush()
    session.refresh(project)
    events.record(
        session,
        "resource_added",
        resource=resource,
        actor=Actor.user,
        provider=resource.provider,
        kind=resource.kind,
    )
    rule = get_rule(resource.provider, resource.kind)
    if rule and rule.get("expires_after_days"):
        events.record(
            session,
            "advisor",
            resource=resource,
            detail=f"Free {resource.provider} {resource.kind} expires {rule.get('expires_after_days')} "
            "days after creation. Plan a migration or use a provider without a fixed expiry.",
        )
    lifecycle.ensure_state(session, resource)
    return resource_out(session, resource)


@router.get("/resources/{resource_id}", response_model=ResourceOut)
def get_resource(
    resource_id: str, user: User = Depends(current_user), session: Session = Depends(get_session)
):
    return resource_out(session, owned_resource(resource_id, user, session))


@router.patch("/resources/{resource_id}", response_model=ResourceOut)
def update_resource(
    resource_id: str,
    body: ResourceUpdate,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
):
    resource = owned_resource(resource_id, user, session)
    data = body.model_dump(exclude_unset=True)
    if "depends_on" in data:
        _validate_dependencies(resource.project, resource.id, data["depends_on"])
    for key, value in data.items():
        setattr(resource, key, value)
    if "actions_paused" in data:
        events.record(
            session,
            "actions_paused" if resource.actions_paused else "actions_resumed",
            resource=resource,
            actor=Actor.user,
            scope="resource",
        )
    return resource_out(session, resource)


@router.delete("/resources/{resource_id}", status_code=204)
def delete_resource(
    resource_id: str, user: User = Depends(current_user), session: Session = Depends(get_session)
):
    resource = owned_resource(resource_id, user, session)
    for other in resource.project.resources:
        if resource.id in (other.depends_on or []):
            other.depends_on = [d for d in other.depends_on if d != resource.id]
    events.record(session, "resource_deleted", user_id=user.id, actor=Actor.user, name=resource.name)
    session.delete(resource)


@router.post("/resources/{resource_id}/refresh", response_model=ResourceOut)
def refresh_resource(
    resource_id: str, user: User = Depends(current_user), session: Session = Depends(get_session)
):
    resource = owned_resource(resource_id, user, session)
    lifecycle.refresh(session, resource)
    return resource_out(session, resource)


@router.post("/resources/{resource_id}/keep-safe", response_model=ResourceOut)
def keep_safe_now(
    resource_id: str, user: User = Depends(current_user), session: Session = Depends(get_session)
):
    resource = owned_resource(resource_id, user, session)
    try:
        lifecycle.keep_safe(session, resource, reason="Requested by owner")
    except lifecycle.ActionsPaused as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    return resource_out(session, resource)


@router.post("/resources/{resource_id}/recover")
def recover_resource(
    resource_id: str, user: User = Depends(current_user), session: Session = Depends(get_session)
):
    """Restore a paused Supabase project or resume a paused Atlas cluster."""
    resource = owned_resource(resource_id, user, session)
    try:
        return {"detail": lifecycle.recover(session, resource)}
    except lifecycle.ActionsPaused as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc


# --- events -----------------------------------------------------------------------------


@router.get("/events", response_model=list[EventOut])
def list_events(
    resource_id: str | None = None,
    limit: int = Query(100, le=500),
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
):
    stmt = select(Event).where(Event.user_id == user.id, Event.type != "credential_used")
    if resource_id:
        stmt = stmt.where(Event.resource_id == resource_id)
    return session.scalars(stmt.order_by(Event.created_at.desc()).limit(limit)).all()


@router.get("/audit", response_model=list[EventOut])
def audit_log(
    limit: int = Query(200, le=1000),
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
):
    """Every use of a stored credential."""
    stmt = (
        select(Event)
        .where(Event.user_id == user.id, Event.type == "credential_used")
        .order_by(Event.created_at.desc())
        .limit(limit)
    )
    return session.scalars(stmt).all()


# --- health checks, wakes and smart-link analytics ---------------------------------------


@router.post("/projects/{project_id}/check", response_model=CheckOut)
def check_project(
    project_id: str, user: User = Depends(current_user), session: Session = Depends(get_session)
):
    project = owned_project(project_id, user, session)
    result = healthcheck.run_check(project)
    events.record(
        session,
        "health_check",
        user_id=user.id,
        actor=Actor.user,
        project_id=project.id,
        ok=result.ok,
        detail=result.detail,
        seconds=result.seconds,
    )
    return CheckOut(**{k: getattr(result, k) for k in CheckOut.model_fields})


@router.get("/projects/{project_id}/wake-order")
def project_wake_order(
    project_id: str, user: User = Depends(current_user), session: Session = Depends(get_session)
):
    project = owned_project(project_id, user, session)
    names = {r.id: r.name for r in project.resources}
    levels = wake_levels({r.id: list(r.depends_on or []) for r in project.resources})
    return [[{"id": rid, "name": names[rid]} for rid in level] for level in levels]


@router.post("/projects/{project_id}/wake", response_model=WakeOut, status_code=202)
def wake_project(
    project_id: str, user: User = Depends(current_user), session: Session = Depends(get_session)
):
    project = owned_project(project_id, user, session)
    wake, _ = wakes.start_wake(session, project, trigger="owner")
    return wake


@router.get("/projects/{project_id}/wakes", response_model=list[WakeOut])
def list_wakes(project_id: str, user: User = Depends(current_user), session: Session = Depends(get_session)):
    project = owned_project(project_id, user, session)
    stmt = select(Wake).where(Wake.project_id == project.id).order_by(Wake.started_at.desc()).limit(50)
    return session.scalars(stmt).all()


@router.get("/projects/{project_id}/analytics")
def project_analytics(
    project_id: str,
    days: int = Query(30, ge=1, le=365),
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
):
    return smartlinks.analytics(session, owned_project(project_id, user, session), days)


@router.get("/projects/{project_id}/cold-starts")
def cold_starts(project_id: str, user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Wake time per deploy, so a slow boot introduced by a commit is visible."""
    project = owned_project(project_id, user, session)
    ids = [r.id for r in project.resources]
    rows = session.scalars(
        select(Event)
        .where(Event.resource_id.in_(ids), Event.type == "wake")
        .order_by(Event.created_at)
        .limit(2000)
    ).all()
    names = {r.id: r.name for r in project.resources}
    groups: dict[tuple[str, str], list] = {}
    for e in rows:
        response = e.payload.get("response") or {}
        if response.get("seconds") is None:
            continue
        key = (e.resource_id, response.get("deploy_id") or "unknown")
        groups.setdefault(key, []).append((e.created_at, response["seconds"], response.get("commit", "")))
    out = []
    previous: dict[str, float] = {}
    for (rid, deploy), samples in sorted(groups.items(), key=lambda kv: kv[1][0][0]):
        secs = sorted(s for _, s, _ in samples)
        median = secs[len(secs) // 2]
        prev = previous.get(rid)
        out.append(
            {
                "resource": names.get(rid, rid),
                "deploy_id": deploy,
                "commit": samples[-1][2],
                "first_seen": samples[0][0],
                "wakes": len(secs),
                "median_seconds": median,
                "regression": bool(prev and median > prev * 1.5 and median - prev > 5),
            }
        )
        previous[rid] = median
    return out


@router.post("/projects/{project_id}/archive", response_model=ProjectOut)
def archive_project(
    project_id: str, user: User = Depends(current_user), session: Session = Depends(get_session)
):
    """Retire a project cleanly: snapshot its data, stop all actions, keep a static record."""
    project = owned_project(project_id, user, session)
    project.archived = True
    record = [
        {
            "name": r.name,
            "provider": r.provider,
            "kind": r.kind,
            "external_id": r.external_id,
            "url": r.url,
            "state": r.state.state.value if r.state else "unknown",
            "last_activity_at": r.state.last_activity_at.isoformat()
            if r.state and r.state.last_activity_at
            else None,
        }
        for r in project.resources
    ]
    events.record(
        session, "archived", user_id=user.id, actor=Actor.user, project_id=project.id, record=record
    )
    for r in project.resources:
        if r.provider == "render" and r.kind == "postgres" and r.connection_id:
            queue.enqueue(session, "snapshot", key=f"snapshot:{r.id}:{utcnow():%Y%m%d}", resource_id=r.id)
    return project_out(session, project)
