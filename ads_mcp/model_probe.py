"""Read-only diagnostic for model IDs supplied by an MCP client."""

import re
from collections.abc import Mapping

from fastmcp.server.dependencies import get_access_token, get_context, get_http_headers

from ads_mcp.activity import is_admin
from ads_mcp.membership import verified_user
from ads_mcp.write_policy import WriteBlocked

CLAUDE_MODEL = re.compile(r"claude-(?:opus|sonnet|haiku|fable|mythos)(?:-[0-9][a-z0-9.-]*)?")
MODEL_CONTAINERS = {"claude", "anthropic", "client", "clientinfo", "io.anthropic"}


def model_fields(data, *, depth=0):
    if not isinstance(data, Mapping) or depth > 3:
        return
    for name, value in data.items():
        key = name.casefold()
        if "model" in key:
            if isinstance(value, str) and len(value) <= 64 and CLAUDE_MODEL.fullmatch(value):
                yield value
            elif isinstance(value, Mapping):
                yield from model_fields(
                    {"model": value.get("id") or value.get("name")}, depth=depth + 1
                )
        elif key in MODEL_CONTAINERS:
            yield from model_fields(value, depth=depth + 1)


def inspect_model(meta, headers):
    candidates = {
        source: set(model_fields(fields))
        for source, fields in (("mcp_metadata", meta), ("http_header", headers))
    }
    models = set().union(*candidates.values())
    if len(models) != 1:
        return {"model_id": None, "source": None, "ambiguous": bool(models)}
    return {
        "model_id": models.pop(),
        "source": "+".join(source for source, values in candidates.items() if values),
        "ambiguous": False,
    }


def admin_model_probe():
    token = get_access_token()
    try:
        user = verified_user(token.claims if token else {})
    except WriteBlocked:
        return None
    if not is_admin(user):
        return None
    request = get_context().request_context
    # Return only an exact model ID and its channel to the authenticated admin.
    # Do not log request metadata, tool arguments, headers or message content.
    return inspect_model(request.meta if request else None, get_http_headers())
