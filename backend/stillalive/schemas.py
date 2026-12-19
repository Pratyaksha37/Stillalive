from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, EmailStr, Field, HttpUrl


class ORM(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# --- auth -------------------------------------------------------------------------------


class SignupIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=10, max_length=200)
    timezone: str = "UTC"


class LoginIn(BaseModel):
    email: EmailStr
    password: str
    totp: str | None = None


class TokenOut(BaseModel):
    token: str
    expires_at: datetime


class UserOut(ORM):
    id: str
    email: str
    timezone: str
    alert_channels: dict[str, Any]
    actions_paused: bool
    totp_enabled: bool = False


class UserUpdate(BaseModel):
    timezone: str | None = None
    alert_channels: dict[str, Any] | None = None
    actions_paused: bool | None = None


# --- connections ------------------------------------------------------------------------


class ConnectionIn(BaseModel):
    provider: str
    label: str = ""
    credential: dict[str, Any]
    scopes: list[str] = []


class ConnectionOut(ORM):
    """Never includes the credential."""

    id: str
    provider: str
    label: str
    scopes: list[str]
    status: str
    created_at: datetime


class DiscoveredOut(BaseModel):
    kind: str
    name: str
    external_id: str
    url: str | None
    already_added: bool


# --- projects and resources -------------------------------------------------------------


class ProjectIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    smart_link_slug: str | None = Field(default=None, pattern=r"^[a-z0-9][a-z0-9-]{1,62}$")
    redirect_url: HttpUrl | None = None
    fallback_url: HttpUrl | None = None
    health_check: dict[str, Any] = {}
    priority: int = 100


class ProjectUpdate(BaseModel):
    name: str | None = None
    smart_link_slug: str | None = Field(default=None, pattern=r"^[a-z0-9][a-z0-9-]{1,62}$")
    redirect_url: HttpUrl | None = None
    fallback_url: HttpUrl | None = None
    health_check: dict[str, Any] | None = None
    priority: int | None = None
    archived: bool | None = None


class ResourceIn(BaseModel):
    provider: str
    kind: str
    name: str = Field(min_length=1, max_length=120)
    connection_id: str | None = None
    external_id: str | None = None
    url: str | None = None
    depends_on: list[str] = []
    settings: dict[str, Any] = {}


class ResourceUpdate(BaseModel):
    name: str | None = None
    url: str | None = None
    depends_on: list[str] | None = None
    settings: dict[str, Any] | None = None
    actions_paused: bool | None = None


class StateOut(ORM):
    state: str
    state_since: datetime | None
    last_activity_at: datetime | None
    last_checked_at: datetime | None
    next_risk: str | None
    next_risk_at: datetime | None
    expires_at: datetime | None
    rule_version: int | None
    detail: str | None


class LastAction(BaseModel):
    type: str
    at: datetime
    summary: str


class ResourceOut(ORM):
    id: str
    project_id: str
    connection_id: str | None
    provider: str
    kind: str
    name: str
    external_id: str | None
    url: str | None
    depends_on: list[str]
    settings: dict[str, Any]
    actions_paused: bool
    state: StateOut | None = None
    last_action: LastAction | None = None


class ProjectOut(ORM):
    id: str
    name: str
    smart_link_slug: str | None
    redirect_url: str | None
    fallback_url: str | None
    health_check: dict[str, Any]
    priority: int
    archived: bool
    resources: list[ResourceOut] = []


class EventOut(ORM):
    id: str
    resource_id: str | None
    type: str
    actor: str
    payload: dict[str, Any]
    created_at: datetime


class RuleOut(BaseModel):
    provider: str
    kind: str
    version: int
    source_url: str
    verified_at: datetime
    stale: bool
    rule: dict[str, Any]


class CheckOut(BaseModel):
    ok: bool
    detail: str
    status: int | None
    seconds: float
    configured: bool


class WakeOut(ORM):
    id: str
    status: str
    trigger: str
    steps: list[dict[str, Any]]
    detail: str | None
    started_at: datetime
    finished_at: datetime | None
    seconds: float | None
