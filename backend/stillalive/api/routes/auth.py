from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from stillalive import events
from stillalive.api.deps import current_user
from stillalive.config import get_settings
from stillalive.db import get_session, utcnow
from stillalive.models import Actor, AuthSession, User
from stillalive.schemas import LoginIn, SignupIn, TokenOut, UserOut, UserUpdate
from stillalive.security.passwords import (
    hash_password,
    new_token,
    new_totp_secret,
    token_hash,
    verify_password,
    verify_totp,
)

router = APIRouter(prefix="/auth", tags=["auth"])


def _issue(session: Session, user: User) -> TokenOut:
    token = new_token()
    expires = utcnow() + timedelta(hours=get_settings().session_ttl_hours)
    session.add(AuthSession(token_hash=token_hash(token), user_id=user.id, expires_at=expires))
    return TokenOut(token=token, expires_at=expires)


def user_out(user: User) -> UserOut:
    out = UserOut.model_validate(user)
    out.totp_enabled = bool(user.totp_secret)
    return out


@router.post("/signup", response_model=TokenOut, status_code=201)
def signup(body: SignupIn, session: Session = Depends(get_session)) -> TokenOut:
    email = body.email.lower()
    if session.scalar(select(User.id).where(User.email == email)):
        raise HTTPException(status.HTTP_409_CONFLICT, "email already registered")
    user = User(
        email=email,
        password_hash=hash_password(body.password),
        timezone=body.timezone,
        alert_channels={"email": email},
    )
    session.add(user)
    session.flush()
    events.record(session, "user_signed_up", user_id=user.id, actor=Actor.user)
    return _issue(session, user)


@router.post("/login", response_model=TokenOut)
def login(body: LoginIn, session: Session = Depends(get_session)) -> TokenOut:
    user = session.scalar(select(User).where(User.email == body.email.lower()))
    if user is None or not verify_password(body.password, user.password_hash):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid email or password")
    if user.totp_secret and not (body.totp and verify_totp(user.totp_secret, body.totp)):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "two-factor code required")
    return _issue(session, user)


@router.post("/logout", status_code=204)
def logout(user: User = Depends(current_user), session: Session = Depends(get_session)) -> None:
    session.execute(delete(AuthSession).where(AuthSession.user_id == user.id))


@router.get("/me", response_model=UserOut)
def me(user: User = Depends(current_user)) -> UserOut:
    return user_out(user)


@router.patch("/me", response_model=UserOut)
def update_me(
    body: UserUpdate, user: User = Depends(current_user), session: Session = Depends(get_session)
) -> UserOut:
    data = body.model_dump(exclude_none=True)
    for key, value in data.items():
        setattr(user, key, value)
    if "actions_paused" in data:
        events.record(
            session,
            "actions_paused" if user.actions_paused else "actions_resumed",
            user_id=user.id,
            actor=Actor.user,
            scope="global",
        )
    return user_out(user)


@router.post("/tokens", response_model=TokenOut, status_code=201)
def create_api_token(
    days: int = 365, user: User = Depends(current_user), session: Session = Depends(get_session)
) -> TokenOut:
    """Long-lived token for the CLI and the GitHub Action."""
    days = max(1, min(days, 730))
    token = new_token()
    expires = utcnow() + timedelta(days=days)
    session.add(AuthSession(token_hash=token_hash(token), user_id=user.id, expires_at=expires))
    events.record(session, "api_token_created", user_id=user.id, actor=Actor.user, days=days)
    return TokenOut(token=token, expires_at=expires)


@router.post("/totp/setup")
def totp_setup(user: User = Depends(current_user)) -> dict:
    """Returns a secret to add to an authenticator app; confirm with /totp/enable."""
    secret = new_totp_secret()
    uri = f"otpauth://totp/Stillalive:{user.email}?secret={secret}&issuer=Stillalive"
    return {"secret": secret, "otpauth_uri": uri}


@router.post("/totp/enable", response_model=UserOut)
def totp_enable(
    body: dict, user: User = Depends(current_user), session: Session = Depends(get_session)
) -> UserOut:
    secret, code = body.get("secret", ""), body.get("code", "")
    if not secret or not verify_totp(secret, code):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "code does not match")
    user.totp_secret = secret
    events.record(session, "totp_enabled", user_id=user.id, actor=Actor.user)
    return user_out(user)


@router.delete("/me", status_code=204)
def delete_account(user: User = Depends(current_user), session: Session = Depends(get_session)) -> None:
    """Delete the account now: credentials, projects, resources, jobs and events go with it."""
    from stillalive.models import Event, Job, Project, ProviderConnection, Resource

    resource_ids = select(Resource.id).join(Project).where(Project.user_id == user.id)
    session.execute(delete(Job).where(Job.resource_id.in_(resource_ids)))
    session.execute(delete(Event).where(Event.user_id == user.id))
    for project in list(user.projects):
        session.delete(project)
    session.execute(delete(ProviderConnection).where(ProviderConnection.user_id == user.id))
    session.execute(delete(AuthSession).where(AuthSession.user_id == user.id))
    session.delete(user)
