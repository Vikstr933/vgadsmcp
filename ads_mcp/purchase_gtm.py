"""Recognize purchase-related configuration in a published GTM snapshot."""

import re
from urllib.parse import urlsplit

from ads_mcp import gtm_audit

MEASUREMENT_ID = re.compile(r"G-[A-Z0-9]{4,24}")
PIXEL_ID = re.compile(r"[1-9][0-9]{0,24}")
REFERENCE = re.compile(r"\{\{([^{}\r\n]{1,120})\}\}")
CONFIG_FIELDS = gtm_audit.FIELDS.replace(
    "container(publicId,name,usageContext)",
    "container(publicId,name,usageContext,taggingServerUrls)",
)
EVENT_KEYS = {
    "eventname", "eventnamestandard", "eventnamecustom", "customeventname",
    "standardeventname",
    "standardevent", "facebookeventname", "event",
}
META_KEYS = {
    "facebookpixelid", "metapixelid", "facebookpixelids", "metapixelids",
}
PIXEL_KEYS = META_KEYS | {"pixelid", "pixelids"}
SERVER_KEYS = {"servercontainerurl", "transporturl"}
MAPPING_FIELDS = {"transaction_id", "event_id", "value", "currency", "items"}
LIMIT = 30


def mapping(values):
    result = {}
    if isinstance(values, list):
        for item in values:
            if isinstance(item, dict) and isinstance(item.get("key"), str):
                key = item["key"]
                result[key] = None if key in result else item.get("value")
    return result


def normalized_key(key):
    return re.sub(r"[^a-z0-9]", "", key.casefold())


def literal(value, variables):
    if not isinstance(value, str):
        return None
    ref = REFERENCE.fullmatch(value)
    if ref:
        variable = variables.get(ref[1], {})
        return mapping(variable.get("parameter")).get("value") if variable.get("type") == "c" else None
    return value


def text(value):
    return value[:150] if isinstance(value, str) else None


def host(value):
    if isinstance(value, str):
        try:
            url = urlsplit(value)
            if url.scheme == "https" and url.hostname and not url.username and not url.password:
                return url.hostname
        except ValueError:
            pass
    return None


def host_set(urls):
    return sorted({found for value in urls if (found := host(value))})


def purchase_trigger(trigger):
    if trigger.get("type") != "customEvent":
        return False
    for condition in trigger.get("customEventFilter", []):
        parameters = mapping(condition.get("parameter"))
        if (
            condition.get("type") == "equals"
            and parameters.get("arg0") in ("{{_event}}", "{{Event}}")
            and parameters.get("arg1") in ("purchase", "Purchase")
        ):
            return True
    return False


def settings_rows(tag, table_names):
    for entry in tag.get("parameter", []):
        if entry.get("key") in table_names:
            for node in entry.get("list", []):
                if node.get("type") == "map":
                    yield mapping(node.get("map"))


def route_hosts(tag, parameters, variables):
    values = [
        literal(value, variables)
        for key, value in parameters.items()
        if normalized_key(key) in SERVER_KEYS
    ]
    for row in settings_rows(tag, {"configSettingsTable", "configurationSettingsTable"}):
        key = row.get("parameter")
        if isinstance(key, str) and normalized_key(key) in SERVER_KEYS:
            values.append(literal(row.get("parameterValue"), variables))
    return host_set(values)


def event_mappings(tag, parameters, variables):
    inputs = {
        key: value for key, value in parameters.items() if key in MAPPING_FIELDS
    }
    for key, value in parameters.items():
        if normalized_key(key) == "eventid":
            inputs.setdefault("event_id", value)
    for row in settings_rows(tag, {"eventSettingsTable", "eventParameters", "eventData"}):
        key = row.get("parameter") or row.get("name")
        if isinstance(key, str) and key in MAPPING_FIELDS:
            inputs.setdefault(key, row.get("parameterValue", row.get("value")))
    result = {}
    for key, value in inputs.items():
        if not isinstance(value, str) or not value:
            result[key] = {"kind": "unresolved"}
            continue
        ref = REFERENCE.fullmatch(value)
        if ref:
            details = {"kind": "variable", "name": ref[1]}
            variable = variables.get(ref[1], {})
            path = mapping(variable.get("parameter")).get("name")
            if variable.get("type") == "v" and isinstance(path, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", path):
                details["data_layer_key"] = path
            result[key] = details
        else:
            result[key] = {"kind": "configured"}
    return result


def summarize(version, *, target_context):
    container = version.get("container") or {}
    contexts = container.get("usageContext") or []
    if contexts and target_context not in contexts:
        return {
            "status": "container_context_mismatch",
            "expected_context": target_context,
            "container_public_id": text(container.get("publicId")),
        }
    tags = version.get("tag", [])
    triggers = {item["triggerId"]: item for item in version.get("trigger", [])}
    variables = {item["name"]: item for item in version.get("variable", [])}
    found = []
    destinations = set()
    for tag in tags:
        params = mapping(tag.get("parameter"))
        destinations.update(route_hosts(tag, params, variables))
        triggered = [
            identifier for identifier in tag.get("firingTriggerId", [])
            if purchase_trigger(triggers.get(identifier, {}))
        ]
        events = {
            event for key, value in params.items()
            if normalized_key(key) in EVENT_KEYS
            and (event := literal(value, variables)) in ("purchase", "Purchase")
        }
        if not (triggered or events):
            continue
        measurement = {
            resolved for name in ("measurementIdOverride", "measurementId", "tagId")
            if isinstance(resolved := literal(params.get(name), variables), str)
            and MEASUREMENT_ID.fullmatch(resolved)
        }
        pixels = {
            resolved for key, value in params.items()
            if normalized_key(key) in PIXEL_KEYS
            and isinstance(resolved := literal(value, variables), str)
            and PIXEL_ID.fullmatch(resolved)
        }
        if tag.get("type") == "gaawe":
            kind = "ga4_event"
        elif pixels or any(normalized_key(key) in META_KEYS for key in params):
            kind = "pixel_candidate"
        else:
            kind = "other_purchase_triggered_tag"
        consent = tag.get("consentSettings") or {}
        result = {
            "id": tag.get("tagId"),
            "name": text(tag.get("name")),
            "type": text(tag.get("type")),
            "kind": kind,
            "evidence": "event_parameter" if events else "purchase_trigger",
            "static_event_names": sorted(events),
            "paused": tag.get("paused") is True,
            "firing_triggers": [
                {"id": identifier, "name": text(triggers.get(identifier, {}).get("name")),
                 "matches_purchase": identifier in triggered}
                for identifier in tag.get("firingTriggerId", [])[:20]
            ],
            "blocking_trigger_ids": tag.get("blockingTriggerId", [])[:20],
            "measurement_ids": sorted(measurement),
            "pixel_candidate_ids": sorted(pixels),
            "parameters": event_mappings(tag, params, variables),
            "ecommerce_auto_mapping": params.get("sendEcommerceData") in ("true", True),
            "additional_consent": {
                "status": text(consent.get("consentStatus")) or "not_reported",
                "types": [
                    item["value"]
                    for item in (consent.get("consentType") or {}).get("list", [])
                    if isinstance(item.get("value"), str)
                    and re.fullmatch(r"[a-zA-Z0-9_]{1,50}", item["value"])
                ],
            },
        }
        found.append(result)

    return {
        "status": "read",
        "version_id": version["containerVersionId"],
        "container_public_id": text(container.get("publicId")),
        "context_confirmed": target_context in contexts,
        "purchase_tag_count": len(found),
        "tags": found[:LIMIT],
        "tagging_server_hosts": host_set(container.get("taggingServerUrls") or []),
        "configured_forwarding_hosts": sorted(destinations),
        "client_count": len(version.get("client", [])),
        "transformation_count": len(version.get("transformation", [])),
    }
