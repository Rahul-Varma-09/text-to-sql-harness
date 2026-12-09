"""The MCP server at ROUTE_MCP (P6.6): the capability registry, through the gateway.

An MCP client (an agent harness such as Claude Code, or any outside caller) talks the Model
Context Protocol's streamable HTTP transport to one endpoint:

- ``POST`` carries one JSON-RPC message. A request is answered with one JSON response
  (``application/json``; this server never opens an SSE stream); a notification or a
  response is accepted with 202 and no body. JSON-RPC batches are refused.
- ``GET`` (a server-to-client stream) and ``DELETE`` (ending a session) are 405: the server
  keeps no session state, so there is nothing to stream or end.

**Authentication** is the caller's capability token (P6.4) as ``Authorization: Bearer``, on
every request. A token the gateway can't use (unknown, revoked, expired, a bad delegation)
is 401 with ``WWW-Authenticate: Bearer``, before any method runs. An ``Origin`` header not in
API_CORS_ORIGINS is 403 (the transport's guard against DNS rebinding); clients outside a
browser send none.

**Methods:** ``initialize`` (the protocol version: the client's when supported, else the
latest here), ``ping``, ``tools/list`` and ``tools/call``; anything else is ``-32601``.

- ``tools/list`` shows only the tools this token may call (``ToolGateway.visible``: in its
  scopes, allowed to its effective roles), with their input and output JSON Schemas.
- ``tools/call`` goes through ``ToolGateway.call``, so every check, the budget, approvals,
  masking and the audit entry apply exactly as for an in-process agent. An allowed call's
  output comes back as ``structuredContent`` and as JSON text; a held call says it waits for
  approval (with its id); a refused or failed call is a tool result with ``isError``, the
  gateway's reason and message, so the model can read why.

**Tool names:** registry names are ``module.tool``; the Anthropic API (and so Claude Code)
refuses dots in tool names, so each is published with ``_`` for ``.``
(``query.ask`` -> ``query_ask``). The mapping is built from the registry and refused at
start-up if two names would collide. A name that maps to no tool still goes to the gateway,
under the name the caller gave, so the attempt is refused and audited (``unknown_tool``)."""

import json
import logging
from collections.abc import Mapping
from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends, Request, Response, status
from fastapi.responses import JSONResponse

from app.container import Container
from app.dependencies import get_container
from harness.governance import (
    AccessRefusedError,
    CapabilityRegistry,
    Decision,
    GatewayResult,
    ToolSpec,
)

log = logging.getLogger(__name__)

router = APIRouter(tags=["mcp"])
Deps = Annotated[Container, Depends(get_container)]

PROTOCOL_VERSIONS: Final = ("2025-06-18", "2025-03-26")
"""MCP protocol versions this server speaks, newest first."""
SERVER_VERSION: Final = "1.0.0"
"""Version of this MCP server (not of the harness)."""

PARSE_ERROR: Final = -32700
INVALID_REQUEST: Final = -32600
METHOD_NOT_FOUND: Final = -32601
INVALID_PARAMS: Final = -32602


class NameCollisionError(RuntimeError):
    """Two registry names publish as the same MCP tool name."""


def mcp_name(name: str) -> str:
    """``query.ask`` -> ``query_ask``: a name the Anthropic API accepts."""
    return name.replace(".", "_")


def published_names(registry: CapabilityRegistry) -> dict[str, str]:
    """MCP tool name -> registry name, for every registered tool."""
    names: dict[str, str] = {}
    for spec in registry.specs():
        published = mcp_name(spec.name)
        if published in names:
            raise NameCollisionError(
                f"tools {names[published]!r} and {spec.name!r} both publish as {published!r}"
            )
        names[published] = spec.name
    return names


def _tool(spec: ToolSpec) -> dict[str, Any]:
    description = spec.description
    if spec.needs_approval:
        description += "\n\nCalls are held until a person approves them."
    return {
        "name": mcp_name(spec.name),
        "title": spec.summary,
        "description": description,
        "inputSchema": spec.input_model.model_json_schema(),
        "outputSchema": spec.output_model.model_json_schema(),
        "annotations": {
            "readOnlyHint": spec.effect.value == "read",
            "openWorldHint": spec.effect.value == "external",
        },
    }


def _content(result: GatewayResult) -> dict[str, Any]:
    """A gateway result as an MCP tool result."""
    if result.decision is Decision.ALLOWED and result.output is not None:
        return {
            "content": [{"type": "text", "text": json.dumps(result.output, ensure_ascii=False)}],
            "structuredContent": result.output,
            "isError": False,
        }
    if result.decision is Decision.HELD:
        text = (
            f"This call is waiting for a person to approve it (approval {result.approval_id}). "
            "It runs once approved; don't call it again."
        )
        return {"content": [{"type": "text", "text": text}], "isError": False}
    lines = [f"{result.reason.value}: {result.message or 'the call was refused'}"]
    lines += [f"- {e}" for e in result.errors]
    return {"content": [{"type": "text", "text": "\n".join(lines)}], "isError": True}


def _reply(message_id: Any, result: Mapping[str, Any]) -> JSONResponse:
    return JSONResponse({"jsonrpc": "2.0", "id": message_id, "result": dict(result)})


def _error(message_id: Any, code: int, message: str, http: int = status.HTTP_200_OK) -> Response:
    body = {"jsonrpc": "2.0", "id": message_id, "error": {"code": code, "message": message}}
    return JSONResponse(body, status_code=http)


def _bearer(request: Request) -> str:
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    return token.strip() if scheme.lower() == "bearer" else ""


def _unauthorized(message: str) -> Response:
    return JSONResponse(
        {"detail": message},
        status_code=status.HTTP_401_UNAUTHORIZED,
        headers={"WWW-Authenticate": 'Bearer error="invalid_token"'},
    )


@router.post("")
async def mcp(request: Request, container: Deps) -> Response:
    origin = request.headers.get("origin")
    if origin is not None and origin not in container.settings.api.cors_origins:
        return JSONResponse({"detail": "origin not allowed"}, status_code=status.HTTP_403_FORBIDDEN)
    token = _bearer(request)
    if not token:
        return _unauthorized("a capability token is required (Authorization: Bearer)")
    gateway = container.gateway
    try:
        visible = await gateway.visible(token)
    except AccessRefusedError as exc:
        return _unauthorized(f"{exc.reason.value}: {exc}")

    try:
        message = await request.json()
    except ValueError:
        return _error(None, PARSE_ERROR, "the body isn't JSON", status.HTTP_400_BAD_REQUEST)
    if isinstance(message, list):
        return _error(
            None, INVALID_REQUEST, "batches aren't supported", status.HTTP_400_BAD_REQUEST
        )
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        return _error(
            None, INVALID_REQUEST, "not a JSON-RPC 2.0 message", status.HTTP_400_BAD_REQUEST
        )
    if "method" not in message:  # a response to us: we never ask, so just accept it
        return Response(status_code=status.HTTP_202_ACCEPTED)
    if "id" not in message:  # a notification (initialized, cancelled...): nothing to answer
        return Response(status_code=status.HTTP_202_ACCEPTED)

    message_id, method = message["id"], message["method"]
    params = message.get("params") or {}
    if not isinstance(params, dict):
        return _error(message_id, INVALID_PARAMS, "params must be an object")

    match method:
        case "initialize":
            asked = params.get("protocolVersion")
            return _reply(
                message_id,
                {
                    "protocolVersion": asked
                    if asked in PROTOCOL_VERSIONS
                    else PROTOCOL_VERSIONS[0],
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": container.settings.app.name, "version": SERVER_VERSION},
                    "instructions": (
                        "Tools of the text-to-SQL harness. Every call is checked against your "
                        "token's scopes, roles and budget, and audited."
                    ),
                },
            )
        case "ping":
            return _reply(message_id, {})
        case "tools/list":
            return _reply(message_id, {"tools": [_tool(s) for s in visible]})
        case "tools/call":
            name = params.get("name")
            arguments = params.get("arguments") or {}
            if not isinstance(name, str) or not name:
                return _error(message_id, INVALID_PARAMS, "tools/call needs a tool name")
            if not isinstance(arguments, dict):
                return _error(message_id, INVALID_PARAMS, "arguments must be an object")
            tool = published_names(gateway.registry).get(name, name)
            result = await gateway.call(token, tool, arguments)
            return _reply(message_id, _content(result))
        case _:
            return _error(message_id, METHOD_NOT_FOUND, f"method {method!r} isn't supported")


@router.get("")
@router.delete("")
async def no_session() -> Response:
    """No server-initiated stream and no session to end: this server is stateless."""
    return Response(status_code=status.HTTP_405_METHOD_NOT_ALLOWED, headers={"Allow": "POST"})
