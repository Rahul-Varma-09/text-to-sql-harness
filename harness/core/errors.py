"""Errors that cross port boundaries. Adapters translate driver errors into these."""


class HarnessError(Exception):
    """Base for errors raised through ports."""


class ConcurrencyConflictError(HarnessError):
    """An append expected a stream position that another writer already took."""


class SourceUnavailableError(HarnessError):
    """A source could not be reached or refused the connection."""


class QueryLimitExceededError(HarnessError):
    """A query hit a row, scan or time limit and was stopped."""


class AccessDeniedError(HarnessError):
    """The principal may not do this: no database role, or a write under a read-only role."""


class QueryFailedError(HarnessError):
    """The engine rejected or failed the query (syntax, unknown object, runtime error)."""


class LlmUnavailableError(HarnessError):
    """The model provider could not be reached, timed out, or is rate limiting (retryable)."""


class LlmRequestError(HarnessError):
    """The provider rejected the request (bad request, auth, permissions); not retryable."""


class ReplayMissError(HarnessError):
    """LLM_MODE=replay found no recording for this request; refresh with ``make record``."""


class ConflictError(HarnessError):
    """The write would break a uniqueness rule (e.g. a second user with the same email)."""


class NotFoundError(HarnessError):
    """The record to update does not exist."""
