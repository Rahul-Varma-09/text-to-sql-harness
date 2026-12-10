"""Authentication at ROUTE_AUTH, through the enterprise auth service
(docs/runbook/How Authentication Works Today.pdf, "Sample API contracts"):

- ``GET /config``: no login needed; ``{"enabled": true}``.
- ``POST /sessions``: ``{"userId", "password"}`` logs in; 201 with the session (its id in the
  body for API clients, and in the HttpOnly cookie for the browser). The token is never sent.
- ``GET /session``: the current session, its token validated again first when due.
- ``DELETE /session``: logs out here and at the enterprise service; 204.

Admins also read the people who have logged in (nobody is created here: the enterprise
login decides who may log in, and as what) and map app roles to database roles."""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field, JsonValue

from app.container import Container
from app.dependencies import CurrentSession, get_container, require_roles, session_id_of
from harness.auth import LockedOutError, NotPermittedError
from harness.core import (
    AuthUnavailableError,
    LoginRefusedError,
    LoginSession,
    Principal,
    Role,
    UserRecord,
)

router = APIRouter(tags=["auth"])
Admin = Annotated[Principal, Depends(require_roles(Role.ADMIN))]
Deps = Annotated[Container, Depends(get_container)]


class AuthConfig(BaseModel):
    enabled: bool = True


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    user_id: str = Field(alias="userId", min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=256)


class SessionView(BaseModel):
    """The runbook's session body, plus the harness roles the login earned. ``user_id`` is
    the enterprise login id, shown only to its owner; ``subject_id`` is the pseudonym the
    harness records."""

    session_id: str | None = None
    """Only in the login answer."""
    user_id: str
    subject_id: str
    full_name: str
    city: str | None
    granted_by: str
    roles: list[JsonValue]
    """As the enterprise service sent them: ``[{"resource", "userRoles"}]``."""
    fc_codes: list[str]
    logged_in_at: datetime
    refresh_at: datetime
    refreshed_at: datetime | None
    token_validity: str | None
    properties: dict[str, JsonValue]
    admin: bool
    app_roles: list[Role]
    domains: list[str]
    db_role: str

    @classmethod
    def of(cls, session: LoginSession, db_role: str, session_id: str | None = None) -> SessionView:
        p = session.profile
        roles = p.get("roles")
        fc = p.get("fc_codes")
        props = p.get("properties")
        city, validity = p.get("city"), p.get("validity")
        return cls(
            session_id=session_id,
            user_id=session.login_id,
            subject_id=session.user_id,
            full_name=session.display_name,
            city=city if isinstance(city, str) else None,
            granted_by=session.granted_by,
            roles=list(roles) if isinstance(roles, list) else [],
            fc_codes=[str(c) for c in fc] if isinstance(fc, list) else [],
            logged_in_at=session.logged_in_at,
            refresh_at=session.refresh_at,
            refreshed_at=session.refreshed_at,
            token_validity=validity if isinstance(validity, str) else None,
            properties=dict(props) if isinstance(props, dict) else {},
            admin=Role.ADMIN in session.roles,
            app_roles=sorted(session.roles),
            domains=sorted(session.domains),
            db_role=db_role,
        )


class PersonView(BaseModel):
    user_id: str
    display_name: str
    roles: list[Role]
    domains: list[str]
    last_login_at: datetime

    @classmethod
    def of(cls, user: UserRecord) -> PersonView:
        return cls(
            user_id=user.user_id,
            display_name=user.display_name,
            roles=sorted(user.roles),
            domains=sorted(user.domains),
            last_login_at=user.last_login_at,
        )


class DbRoleMapping(BaseModel):
    model_config = ConfigDict(extra="forbid")
    db_role: str | None = Field(min_length=1, max_length=63)


class DbRoleMappings(BaseModel):
    default_db_role: str
    mappings: dict[Role, str]


# ------------------------------------------------------------------ cookie


def _cookie_path(container: Container) -> str:
    settings = container.settings
    return f"{settings.api.base_path}/{settings.api.version}"


def _set_cookie(response: Response, container: Container, session_id: str) -> None:
    auth = container.settings.auth
    response.set_cookie(
        key=auth.cookie_name,
        value=session_id,
        max_age=container.auth.max_age_s,
        path=_cookie_path(container),
        httponly=True,
        secure=auth.cookie_secure,
        samesite="strict",  # never sent from another site: no cross-site request forgery
    )


def _clear_cookie(response: Response, container: Container) -> None:
    auth = container.settings.auth
    response.delete_cookie(
        key=auth.cookie_name,
        path=_cookie_path(container),
        httponly=True,
        secure=auth.cookie_secure,
        samesite="strict",
    )


# ------------------------------------------------------------------ endpoints


@router.get("/config", response_model=AuthConfig)
async def auth_config() -> AuthConfig:
    return AuthConfig()


@router.post("/sessions", response_model=SessionView, status_code=status.HTTP_201_CREATED)
async def login(
    body: LoginRequest, request: Request, response: Response, container: Deps
) -> SessionView:
    client = request.client.host if request.client else "unknown"
    try:
        session_id, session = await container.auth.login(body.user_id, body.password, client=client)
    except LockedOutError as exc:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "too many failed logins; try again later",
            headers={"Retry-After": str(exc.retry_after_s)},
        ) from None
    except LoginRefusedError as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(exc)) from None
    except NotPermittedError as exc:
        raise HTTPException(status.HTTP_403_FORBIDDEN, str(exc)) from None
    except AuthUnavailableError:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "the login service is unavailable; try again"
        ) from None
    _set_cookie(response, container, session_id)
    response.headers["Cache-Control"] = "no-store"
    db_role = await container.auth.db_role_for(session.roles)
    return SessionView.of(session, db_role, session_id)


@router.get("/session", response_model=SessionView, response_model_exclude_none=True)
async def current_session(session: CurrentSession, container: Deps) -> SessionView:
    return SessionView.of(session, await container.auth.db_role_for(session.roles))


@router.delete("/session", status_code=status.HTTP_204_NO_CONTENT)
async def logout(request: Request, response: Response, container: Deps) -> Response:
    session_id = session_id_of(request, container)
    if session_id:
        await container.auth.logout(session_id)
    _clear_cookie(response, container)
    response.status_code = status.HTTP_204_NO_CONTENT
    return response


# ------------------------------------------------------------------ admin


@router.get("/users", response_model=list[PersonView])
async def list_people(_: Admin, container: Deps) -> list[PersonView]:
    """The people who have logged in, by pseudonym, most recent first (read-only)."""
    return [PersonView.of(user) for user in await container.auth.list_users()]


@router.get("/role-mappings", response_model=DbRoleMappings)
async def role_mappings(_: Admin, container: Deps) -> DbRoleMappings:
    return DbRoleMappings(
        default_db_role=container.settings.auth.default_db_role,
        mappings=await container.auth.db_role_mappings(),
    )


@router.put("/role-mappings/{role}", response_model=DbRoleMappings)
async def set_role_mapping(
    role: Role, body: DbRoleMapping, _: Admin, container: Deps
) -> DbRoleMappings:
    await container.auth.set_db_role_mapping(role, body.db_role)
    return await role_mappings(_, container)
