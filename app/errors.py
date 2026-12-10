"""Maps errors raised through ports and services to HTTP responses."""

from fastapi import FastAPI, Request, status
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from harness.auth import PasswordPolicyError, RateLimitedError
from harness.configuration import InvalidSettingError
from harness.core import AccessDeniedError, ConflictError, NotFoundError
from harness.insights import DigestError, LayaError
from harness.semantic import SemanticValidationError
from harness.skills import SkillError


def install_error_handlers(app: FastAPI) -> None:
    def handler(code: int):  # type: ignore[no-untyped-def]
        async def handle(_: Request, exc: Exception) -> JSONResponse:
            return JSONResponse({"detail": str(exc)}, status_code=code)

        return handle

    app.add_exception_handler(ConflictError, handler(status.HTTP_409_CONFLICT))
    app.add_exception_handler(NotFoundError, handler(status.HTTP_404_NOT_FOUND))
    app.add_exception_handler(AccessDeniedError, handler(status.HTTP_403_FORBIDDEN))
    app.add_exception_handler(ValidationError, handler(status.HTTP_422_UNPROCESSABLE_CONTENT))
    app.add_exception_handler(PasswordPolicyError, handler(status.HTTP_422_UNPROCESSABLE_CONTENT))
    app.add_exception_handler(DigestError, handler(status.HTTP_422_UNPROCESSABLE_CONTENT))
    app.add_exception_handler(LayaError, handler(status.HTTP_422_UNPROCESSABLE_CONTENT))
    app.add_exception_handler(InvalidSettingError, handler(status.HTTP_422_UNPROCESSABLE_CONTENT))
    # a skill's lifecycle refused the change (promote, roll back, withdraw) or its hash
    app.add_exception_handler(SkillError, handler(status.HTTP_409_CONFLICT))

    async def rate_limited(_: Request, exc: Exception) -> JSONResponse:
        retry = exc.retry_after_s if isinstance(exc, RateLimitedError) else 60
        return JSONResponse(
            {"detail": "too many attempts; try again later"},
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            headers={"Retry-After": str(retry)},
        )

    app.add_exception_handler(RateLimitedError, rate_limited)

    async def semantic_invalid(_: Request, exc: Exception) -> JSONResponse:
        assert isinstance(exc, SemanticValidationError)  # noqa: S101 - registered for it
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={
                "detail": str(exc),
                "issues": [issue.model_dump(mode="json") for issue in exc.issues],
            },
        )

    app.add_exception_handler(SemanticValidationError, semantic_invalid)
