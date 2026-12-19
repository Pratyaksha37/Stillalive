from fastapi import Depends, Header, HTTPException, status
from sqlalchemy.orm import Session

from stillalive.db import get_session, utcnow
from stillalive.models import AuthSession, Project, Resource, User
from stillalive.security.passwords import token_hash


def current_user(
    authorization: str | None = Header(default=None),
    session: Session = Depends(get_session),
) -> User:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "missing bearer token")
    auth = session.get(AuthSession, token_hash(authorization[7:].strip()))
    if auth is None or auth.expires_at < utcnow():
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "session expired")
    user = session.get(User, auth.user_id)
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "unknown user")
    return user


def owned_project(project_id: str, user: User, session: Session) -> Project:
    project = session.get(Project, project_id)
    if project is None or project.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "project not found")
    return project


def owned_resource(resource_id: str, user: User, session: Session) -> Resource:
    resource = session.get(Resource, resource_id)
    if resource is None or resource.project.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "resource not found")
    return resource
