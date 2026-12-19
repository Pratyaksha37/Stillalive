from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from stillalive import events
from stillalive.adapters import ADAPTERS, adapter_for
from stillalive.adapters.base import AdapterError, AuthError, ProviderUnavailable
from stillalive.api.deps import current_user
from stillalive.db import get_session
from stillalive.models import Actor, ConnectionStatus, ProviderConnection, Resource, User
from stillalive.schemas import ConnectionIn, ConnectionOut, DiscoveredOut
from stillalive.security.crypto import open_sealed, seal

router = APIRouter(prefix="/connections", tags=["connections"])


def _owned(session: Session, user: User, connection_id: str) -> ProviderConnection:
    conn = session.get(ProviderConnection, connection_id)
    if conn is None or conn.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "connection not found")
    return conn


def _verify(provider: str, credential: dict) -> None:
    try:
        adapter_for(provider, credential).verify()
    except AuthError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"credential rejected: {exc}") from exc
    except ProviderUnavailable as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"credential is missing {exc}") from exc


@router.get("", response_model=list[ConnectionOut])
def list_connections(user: User = Depends(current_user), session: Session = Depends(get_session)):
    return session.scalars(select(ProviderConnection).where(ProviderConnection.user_id == user.id)).all()


@router.post("", response_model=ConnectionOut, status_code=201)
def create_connection(
    body: ConnectionIn, user: User = Depends(current_user), session: Session = Depends(get_session)
):
    if body.provider not in ADAPTERS:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"unsupported provider '{body.provider}'")
    _verify(body.provider, body.credential)
    sealed = seal(body.credential)
    conn = ProviderConnection(
        user_id=user.id,
        provider=body.provider,
        label=body.label or body.provider,
        encrypted_credential=sealed.ciphertext,
        wrapped_key=sealed.wrapped_key,
        scopes=body.scopes,
    )
    session.add(conn)
    session.flush()
    events.record(
        session,
        "connection_added",
        user_id=user.id,
        actor=Actor.user,
        connection_id=conn.id,
        provider=conn.provider,
    )
    return conn


@router.put("/{connection_id}/credential", response_model=ConnectionOut)
def reconnect(
    connection_id: str,
    body: ConnectionIn,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
):
    conn = _owned(session, user, connection_id)
    _verify(conn.provider, body.credential)
    sealed = seal(body.credential)
    conn.encrypted_credential, conn.wrapped_key = sealed.ciphertext, sealed.wrapped_key
    conn.status = ConnectionStatus.ok
    conn.scopes = body.scopes or conn.scopes
    events.record(session, "connection_restored", user_id=user.id, actor=Actor.user, connection_id=conn.id)
    return conn


@router.delete("/{connection_id}", status_code=204)
def delete_connection(
    connection_id: str, user: User = Depends(current_user), session: Session = Depends(get_session)
):
    conn = _owned(session, user, connection_id)
    events.record(
        session,
        "connection_deleted",
        user_id=user.id,
        actor=Actor.user,
        connection_id=conn.id,
        provider=conn.provider,
    )
    session.delete(conn)


@router.get("/{connection_id}/discover", response_model=list[DiscoveredOut])
def discover(connection_id: str, user: User = Depends(current_user), session: Session = Depends(get_session)):
    conn = _owned(session, user, connection_id)
    credential = open_sealed(conn.encrypted_credential, conn.wrapped_key)
    events.record(
        session,
        "credential_used",
        user_id=user.id,
        connection_id=conn.id,
        provider=conn.provider,
        purpose="discover",
    )
    try:
        found = adapter_for(conn.provider, credential).discover()
    except AuthError as exc:
        conn.status = ConnectionStatus.broken
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    except (AdapterError, ProviderUnavailable) as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
    existing = set(
        session.scalars(select(Resource.external_id).where(Resource.connection_id == conn.id)).all()
    )
    return [
        DiscoveredOut(
            kind=d.kind,
            name=d.name,
            external_id=d.external_id,
            url=d.url,
            already_added=d.external_id in existing,
        )
        for d in found
    ]
