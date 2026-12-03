"""Authentication at ROUTE_AUTH: login, refresh, logout, current user, password change, and
admin management of users and app-role to database-role mappings.

The refresh token travels only in an httpOnly cookie scoped to this router's path, so page
scripts never see it; the access token is returned in the body and kept in memory."""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field

from app.container import Container
from app.dependencies import CurrentPrincipal, get_container, require_roles
from harness.auth import InvalidCredentialsError, InvalidRefreshTokenError, TokenPair
from harness.core import Principal, Role, UserRecord

router = APIRouter(tags=["auth"])
Admin = Annotated[Principal, Depends(require_roles(Role.ADMIN))]
Deps = Annotated[Container, Depends(get_container)]

GENERIC_LOGIN_FAILURE = "invalid email or password"


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(max_length=320)
    password: str = Field(max_length=1024)


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"  # noqa: S105 - OAuth token type, not a secret
    expires_in: int


class UserView(BaseModel):
    user_id: str
    email: str
    display_name: str
    roles: list[Role]
    domains: list[str]
    is_active: bool
    must_change_password: bool
    locked_until: datetime | None
    last_login_at: datetime | None

    @classmethod
    def of(cls, user: UserRecord) -> UserView:
        return cls(
            user_id=user.user_id,
            email=user.email,
            display_name=user.display_name,
            roles=sorted(user.roles),
            domains=sorted(user.domains),
            is_active=user.is_active,
            must_change_password=user.must_change_password,
            locked_until=user.locked_until,
            last_login_at=user.last_login_at,
        )


class MeView(UserView):
    db_role: str


class PasswordChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    current_password: str = Field(max_length=1024)
    new_password: str = Field(max_length=1024)


class PasswordReset(BaseModel):
    model_config = ConfigDict(extra="forbid")
    new_password: str = Field(max_length=1024)


class NewUser(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(max_length=320)
    display_name: str = Field(min_length=1, max_length=200)
    password: str = Field(max_length=1024)
    roles: list[Role] = Field(min_length=1)
    domains: list[str] = []


class UserChanges(BaseModel):
    model_config = ConfigDict(extra="forbid")
    display_name: str | None = Field(default=None, min_length=1, max_length=200)
    roles: list[Role] | None = Field(default=None, min_length=1)
    domains: list[str] | None = None
    is_active: bool | None = None


class DbRoleMapping(BaseModel):
    model_config = ConfigDict(extra="forbid")
    db_role: str | None = Field(min_length=1, max_length=63)


class DbRoleMappings(BaseModel):
    default_db_role: str
    mappings: dict[Role, str]


# ------------------------------------------------------------------ cookie


def _cookie_path(container: Container) -> str:
    settings = container.settings
    return f"{settings.api.base_path}/{settings.api.version}{settings.routes.auth}"


def _set_refresh_cookie(response: Response, container: Container, pair: TokenPair) -> None:
    settings = container.settings
    response.set_cookie(
        key=settings.auth.refresh_cookie_name,
        value=pair.refresh_token,
        max_age=settings.auth.refresh_ttl_s,
        path=_cookie_path(container),
        httponly=True,
        secure=settings.app.env != "dev",  # plain http only on a developer's machine
        samesite="strict",
    )


def _clear_refresh_cookie(response: Response, container: Container) -> None:
    response.delete_cookie(
        key=container.settings.auth.refresh_cookie_name,
        path=_cookie_path(container),
        httponly=True,
        secure=container.settings.app.env != "dev",
        samesite="strict",
    )


def _refresh_token(request: Request, container: Container) -> str | None:
    return request.cookies.get(container.settings.auth.refresh_cookie_name)


def _tokens(response: Response, container: Container, pair: TokenPair) -> TokenResponse:
    _set_refresh_cookie(response, container, pair)
    response.headers["Cache-Control"] = "no-store"
    return TokenResponse(access_token=pair.access_token, expires_in=pair.access_expires_in_s)


# ------------------------------------------------------------------ session endpoints


@router.post("/login", response_model=TokenResponse)
async def login(
    body: LoginRequest, request: Request, response: Response, container: Deps
) -> TokenResponse:
    client = request.client.host if request.client else "unknown"
    try:
        pair = await container.auth.login(body.email, body.password, client=client)
    except InvalidCredentialsError:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, GENERIC_LOGIN_FAILURE) from None
    return _tokens(response, container, pair)


@router.post("/refresh", response_model=TokenResponse)
async def refresh(request: Request, response: Response, container: Deps) -> TokenResponse:
    token = _refresh_token(request, container)
    if token is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "no session")
    try:
        pair = await container.auth.refresh(token)
    except InvalidRefreshTokenError:
        _clear_refresh_cookie(response, container)
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "session expired",
            headers={"set-cookie": response.headers["set-cookie"]},
        ) from None
    return _tokens(response, container, pair)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(request: Request, response: Response, container: Deps) -> Response:
    token = _refresh_token(request, container)
    if token is not None:
        await container.auth.logout(token)
    _clear_refresh_cookie(response, container)
    response.status_code = status.HTTP_204_NO_CONTENT
    return response


@router.get("/me", response_model=MeView)
async def me(principal: CurrentPrincipal, container: Deps) -> MeView:
    user = await container.users.get_user(principal.subject_id)
    if user is None or not user.is_active:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid or expired token")
    db_role = await container.auth.db_role_for(user.roles)
    return MeView(**UserView.of(user).model_dump(), db_role=db_role)


@router.post("/password", status_code=status.HTTP_204_NO_CONTENT)
async def change_password(
    body: PasswordChange, principal: CurrentPrincipal, container: Deps
) -> None:
    try:
        await container.auth.change_password(
            principal.subject_id, body.current_password, body.new_password
        )
    except InvalidCredentialsError:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "current password is wrong") from None


# ------------------------------------------------------------------ admin: users


@router.get("/users", response_model=list[UserView])
async def list_users(_: Admin, container: Deps) -> list[UserView]:
    return [UserView.of(user) for user in await container.auth.list_users()]


@router.post("/users", response_model=UserView, status_code=status.HTTP_201_CREATED)
async def create_user(body: NewUser, _: Admin, container: Deps) -> UserView:
    user = await container.auth.create_user(
        email=body.email,
        display_name=body.display_name,
        password=body.password,
        roles=frozenset(body.roles),
        domains=frozenset(body.domains),
        must_change_password=True,
    )
    return UserView.of(user)


@router.patch("/users/{user_id}", response_model=UserView)
async def update_user(user_id: str, body: UserChanges, admin: Admin, container: Deps) -> UserView:
    changes = body.model_dump(exclude_none=True)
    if "roles" in changes:
        changes["roles"] = frozenset(changes["roles"])
    if "domains" in changes:
        changes["domains"] = frozenset(changes["domains"])
    if user_id == admin.subject_id and (
        changes.get("is_active") is False or Role.ADMIN not in changes.get("roles", {Role.ADMIN})
    ):
        raise HTTPException(status.HTTP_409_CONFLICT, "admins cannot remove their own admin access")
    return UserView.of(await container.auth.update_user(user_id, **changes))


@router.post("/users/{user_id}/unlock", response_model=UserView)
async def unlock_user(user_id: str, _: Admin, container: Deps) -> UserView:
    return UserView.of(await container.auth.unlock(user_id))


@router.post("/users/{user_id}/password", response_model=UserView)
async def reset_password(user_id: str, body: PasswordReset, _: Admin, container: Deps) -> UserView:
    return UserView.of(await container.auth.reset_password(user_id, body.new_password))


# ------------------------------------------------------------------ admin: database roles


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
