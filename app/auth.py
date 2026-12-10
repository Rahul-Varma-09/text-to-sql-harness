"""Selects the enterprise auth adapter by AUTH_ADAPTER (the ``t2s.auth`` entry points):
``enterprise`` from its adapter package, ``memory`` (tests only) built in."""

from importlib.metadata import entry_points

from harness.config import Settings
from harness.core import AUTH_ENTRY_POINT_GROUP, EnterpriseAuth, InMemoryEnterpriseAuth


class UnknownAuthAdapterError(RuntimeError):
    """AUTH_ADAPTER names an adapter that isn't installed."""


def memory_auth(settings: Settings) -> EnterpriseAuth:
    """Logins registered in process (``InMemoryEnterpriseAuth.add``); none by default."""
    del settings
    return InMemoryEnterpriseAuth()


def build_enterprise_auth(settings: Settings) -> EnterpriseAuth:
    name = settings.auth.adapter
    matches = entry_points(group=AUTH_ENTRY_POINT_GROUP, name=name)
    if not matches:
        raise UnknownAuthAdapterError(f"no {name} auth adapter is installed")
    factory = next(iter(matches)).load()
    auth: EnterpriseAuth = factory(settings)
    return auth
