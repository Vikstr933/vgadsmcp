"""Bounded support metadata for tool failures without request payloads."""

import re

from fastmcp.exceptions import ToolError

KINDS = {
    "connection_missing": "Anslutning saknas",
    "renew_connection": "Anslutningen behöver förnyas",
    "provider_permission": "Plattformen nekade behörighet",
    "query_validation": "Plattformen avvisade sökfrågan",
    "request_validation": "Plattformen avvisade ett fält eller en begäran",
    "version_unavailable": "API-versionen är inte tillgänglig",
    "rate_limit": "Plattformens anropsgräns nåddes",
    "upstream_unavailable": "Plattformen svarade med serverfel",
}
ACCESS_KINDS = {"connection_missing", "renew_connection", "provider_permission"}
CODE = re.compile(r"(?:[a-z][a-z0-9_]{0,40}:[A-Z0-9_]{1,100}|(?:META|LINKEDIN)_[0-9]{1,10}(?:\.[0-9]{1,10})?)")
REQUEST_REF = re.compile(r"[A-Za-z0-9_-]{1,80}")
FIELD = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,79}")


def http_kind(status):
    return {
        400: "request_validation",
        401: "renew_connection",
        403: "provider_permission",
        422: "request_validation",
        426: "version_unavailable",
        429: "rate_limit",
    }.get(status) or ("upstream_unavailable" if status and status >= 500 else None)


def safe_details(values):
    result = {}
    kind = values.get("diagnostic_kind")
    if isinstance(kind, str) and kind in KINDS:
        result["diagnostic_kind"] = kind
    codes = values.get("provider_codes")
    if isinstance(codes, (list, tuple)):
        cleaned = [
            code for code in codes[:5]
            if isinstance(code, str) and CODE.fullmatch(code)
        ]
        if cleaned:
            result["provider_codes"] = sorted(set(cleaned))
    reference = values.get("provider_request_id")
    if isinstance(reference, str) and REQUEST_REF.fullmatch(reference):
        result["provider_request_id"] = reference
    field = values.get("provider_field")
    if isinstance(field, str) and FIELD.fullmatch(field):
        result["provider_field"] = field
    return result


class ToolFailure(ToolError):
    def __init__(
        self, message, *, kind=None, status=None, codes=(), request_id=None, field=None
    ):
        super().__init__(message)
        self.http_status = status if type(status) is int and 400 <= status <= 599 else None
        self.support = safe_details({
            "diagnostic_kind": kind or http_kind(self.http_status),
            "provider_codes": codes,
            "provider_request_id": request_id,
            "provider_field": field,
        })


def meta_failure(exc):
    data = exc.diagnostics
    code = str(exc.code) if type(exc.code) is int else ""
    subcode = data.get("meta_subcode")
    if code and type(subcode) is int and subcode >= 0:
        code += f".{subcode}"
    kind = {10: "provider_permission", 190: "renew_connection", 200: "provider_permission"}.get(exc.code)
    if exc.code == 100 and subcode == 33 and not data.get("unsupported_field"):
        # Object existence, access and edge support are all possible for this result.
        kind = "unclassified"
    return ToolFailure(
        str(exc), kind=kind, status=data.get("http_status"),
        codes=(f"META_{code}",) if code else (),
        request_id=data.get("meta_trace_id"), field=data.get("unsupported_field"),
    )
