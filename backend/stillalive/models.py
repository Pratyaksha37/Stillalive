"""Core tables. Every state change and action is also written to `events` (append-only)."""

import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    JSON,
    Boolean,
    Enum,
    Float,
    ForeignKey,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from stillalive.db import Base, UTCDateTime, utcnow


def new_id() -> str:
    return uuid.uuid4().hex


class ResourceStateValue(enum.StrEnum):
    active = "active"
    sleeping = "sleeping"
    suspended = "suspended"
    expiring = "expiring"
    deleted = "deleted"
    unknown = "unknown"


class Actor(enum.StrEnum):
    system = "system"
    user = "user"


class JobStatus(enum.StrEnum):
    queued = "queued"
    running = "running"
    succeeded = "succeeded"
    failed = "failed"
    cancelled = "cancelled"
    awaiting_approval = "awaiting_approval"


class ConnectionStatus(enum.StrEnum):
    ok = "ok"
    broken = "broken"
    revoked = "revoked"


def _enum(e: type[enum.Enum]) -> Enum:
    return Enum(e, native_enum=False, length=32, values_callable=lambda x: [m.value for m in x])


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    timezone: Mapped[str] = mapped_column(String(64), default="UTC")
    alert_channels: Mapped[dict] = mapped_column(JSON, default=dict)
    totp_secret: Mapped[str | None] = mapped_column(String(64), nullable=True)
    actions_paused: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    connections: Mapped[list["ProviderConnection"]] = relationship(back_populates="user")
    projects: Mapped[list["Project"]] = relationship(back_populates="user")


class AuthSession(Base):
    __tablename__ = "auth_sessions"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime)


class ProviderConnection(Base):
    __tablename__ = "provider_connections"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    provider: Mapped[str] = mapped_column(String(32))
    label: Mapped[str] = mapped_column(String(120), default="")
    # Envelope-encrypted credential: ciphertext plus the wrapped data key.
    encrypted_credential: Mapped[bytes] = mapped_column(LargeBinary)
    wrapped_key: Mapped[bytes] = mapped_column(LargeBinary)
    scopes: Mapped[list] = mapped_column(JSON, default=list)
    status: Mapped[ConnectionStatus] = mapped_column(_enum(ConnectionStatus), default=ConnectionStatus.ok)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    user: Mapped[User] = relationship(back_populates="connections")


class Project(Base):
    __tablename__ = "projects"
    __table_args__ = (UniqueConstraint("smart_link_slug"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    smart_link_slug: Mapped[str | None] = mapped_column(String(64), nullable=True)
    redirect_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    health_check: Mapped[dict] = mapped_column(JSON, default=dict)
    fallback_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    priority: Mapped[int] = mapped_column(Integer, default=100)
    archived: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    user: Mapped[User] = relationship(back_populates="projects")
    resources: Mapped[list["Resource"]] = relationship(back_populates="project", cascade="all, delete-orphan")


class Resource(Base):
    __tablename__ = "resources"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    connection_id: Mapped[str | None] = mapped_column(
        ForeignKey("provider_connections.id", ondelete="SET NULL"), nullable=True
    )
    provider: Mapped[str] = mapped_column(String(32))
    kind: Mapped[str] = mapped_column(String(32))
    name: Mapped[str] = mapped_column(String(120))
    external_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    url: Mapped[str | None] = mapped_column(Text, nullable=True)
    depends_on: Mapped[list] = mapped_column(JSON, default=list)
    settings: Mapped[dict] = mapped_column(JSON, default=dict)
    actions_paused: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    project: Mapped[Project] = relationship(back_populates="resources")
    connection: Mapped[ProviderConnection | None] = relationship()
    state: Mapped["ResourceState | None"] = relationship(
        back_populates="resource", uselist=False, cascade="all, delete-orphan"
    )


class ResourceState(Base):
    """Current computed view of a resource, rebuilt from events."""

    __tablename__ = "resource_state"

    resource_id: Mapped[str] = mapped_column(ForeignKey("resources.id", ondelete="CASCADE"), primary_key=True)
    state: Mapped[ResourceStateValue] = mapped_column(
        _enum(ResourceStateValue), default=ResourceStateValue.unknown
    )
    state_since: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    last_activity_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    last_checked_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    next_risk: Mapped[str | None] = mapped_column(String(32), nullable=True)
    next_risk_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    rule_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)

    resource: Mapped[Resource] = relationship(back_populates="state")


class Event(Base):
    __tablename__ = "events"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=True, index=True
    )
    resource_id: Mapped[str | None] = mapped_column(
        ForeignKey("resources.id", ondelete="CASCADE"), nullable=True, index=True
    )
    type: Mapped[str] = mapped_column(String(64), index=True)
    actor: Mapped[Actor] = mapped_column(_enum(Actor), default=Actor.system)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, index=True)


class Job(Base):
    __tablename__ = "jobs"
    __table_args__ = (UniqueConstraint("idempotency_key"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    resource_id: Mapped[str | None] = mapped_column(
        ForeignKey("resources.id", ondelete="CASCADE"), nullable=True, index=True
    )
    type: Mapped[str] = mapped_column(String(32))
    run_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, index=True)
    idempotency_key: Mapped[str] = mapped_column(String(255))
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[JobStatus] = mapped_column(_enum(JobStatus), default=JobStatus.queued, index=True)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    locked_until: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)


class ProviderRule(Base):
    __tablename__ = "provider_rules"
    __table_args__ = (UniqueConstraint("provider", "kind", "version"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    provider: Mapped[str] = mapped_column(String(32))
    kind: Mapped[str] = mapped_column(String(32))
    version: Mapped[int] = mapped_column(Integer)
    rule: Mapped[dict] = mapped_column(JSON)
    source_url: Mapped[str] = mapped_column(Text)
    verified_at: Mapped[datetime] = mapped_column(UTCDateTime)


class AlertLog(Base):
    """Which alert thresholds were already sent, so each alert goes out once."""

    __tablename__ = "alert_log"
    __table_args__ = (UniqueConstraint("dedupe_key"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    resource_id: Mapped[str | None] = mapped_column(
        ForeignKey("resources.id", ondelete="CASCADE"), nullable=True
    )
    dedupe_key: Mapped[str] = mapped_column(String(255))
    channel: Mapped[str] = mapped_column(String(32))
    sent_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class WakeStatus(enum.StrEnum):
    waking = "waking"
    ready = "ready"
    failed = "failed"
    timeout = "timeout"


class Wake(Base):
    """One dependency-ordered wake of a project. Concurrent visitors join the same wake."""

    __tablename__ = "wakes"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    status: Mapped[WakeStatus] = mapped_column(_enum(WakeStatus), default=WakeStatus.waking)
    trigger: Mapped[str] = mapped_column(String(32), default="visit")
    steps: Mapped[list] = mapped_column(JSON, default=list)
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, index=True)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)

    @property
    def seconds(self) -> float | None:
        if self.finished_at is None:
            return None
        return round((self.finished_at - self.started_at).total_seconds(), 1)


class Visit(Base):
    """A smart-link open. Bots and link previews count as warm-ups, not visits."""

    __tablename__ = "visits"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    wake_id: Mapped[str | None] = mapped_column(ForeignKey("wakes.id", ondelete="SET NULL"), nullable=True)
    ip_hash: Mapped[str] = mapped_column(String(64), index=True)
    user_agent: Mapped[str] = mapped_column(String(512), default="")
    is_bot: Mapped[bool] = mapped_column(Boolean, default=False)
    js_confirmed: Mapped[bool] = mapped_column(Boolean, default=False)
    outcome: Mapped[str] = mapped_column(String(32), default="pending")
    waited_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, index=True)


class WarmWindow(Base):
    """Opt-in period when a project's sleeping services are kept awake, within the budget."""

    __tablename__ = "warm_windows"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(16), default="schedule")  # schedule | boost
    label: Mapped[str] = mapped_column(String(120), default="")
    days: Mapped[list] = mapped_column(JSON, default=lambda: [0, 1, 2, 3, 4])  # Monday = 0
    start_local: Mapped[str] = mapped_column(String(5), default="09:00")
    end_local: Mapped[str] = mapped_column(String(5), default="18:00")
    starts_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    ends_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class AwakePeriod(Base):
    """A stretch when a sleeping service was awake because of us or an observed visit."""

    __tablename__ = "awake_periods"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    resource_id: Mapped[str] = mapped_column(ForeignKey("resources.id", ondelete="CASCADE"), index=True)
    started_at: Mapped[datetime] = mapped_column(UTCDateTime, index=True)
    ended_at: Mapped[datetime] = mapped_column(UTCDateTime)
    source: Mapped[str] = mapped_column(String(16))  # wake | warm | keep_safe | check


class MigrationState(enum.StrEnum):
    planned = "planned"
    awaiting_create_approval = "awaiting_create_approval"
    backing_up = "backing_up"
    creating_target = "creating_target"
    restoring = "restoring"
    verifying = "verifying"
    awaiting_switch_approval = "awaiting_switch_approval"
    switching = "switching"
    completed = "completed"
    rolled_back = "rolled_back"
    refused = "refused"
    failed = "failed"


class Migration(Base):
    """Backup, recreate, restore and switch a database before its fixed expiry."""

    __tablename__ = "migrations"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    resource_id: Mapped[str] = mapped_column(ForeignKey("resources.id", ondelete="CASCADE"), index=True)
    state: Mapped[MigrationState] = mapped_column(_enum(MigrationState), default=MigrationState.planned)
    target_external_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Where the app reads its connection string: {"provider": "render", "service_id", "env_key"}.
    switch_target: Mapped[dict] = mapped_column(JSON, default=dict)
    backup_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    backup_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    source_stats: Mapped[dict] = mapped_column(JSON, default=dict)
    target_stats: Mapped[dict] = mapped_column(JSON, default=dict)
    # Previous connection-string value, envelope-encrypted, so the switch can be undone.
    undo_ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    undo_wrapped_key: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    log: Mapped[list] = mapped_column(JSON, default=list)
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)
