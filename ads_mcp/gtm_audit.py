"""Trace configuration references in a published GTM version."""

import re
from collections import Counter

VARIABLE_REFERENCE = re.compile(r"\{\{([^{}\r\n]{1,250})\}\}")

FIELDS = (
    "containerVersionId,name,container(publicId,name,usageContext),"
    "tag(tagId,name,type,paused,firingTriggerId,blockingTriggerId,"
    "setupTag(tagName),teardownTag(tagName),parameter,consentSettings),"
    "trigger(triggerId,name,type,filter,autoEventFilter,customEventFilter,parameter),"
    "variable(variableId,name,type,parameter),builtInVariable(name,type),"
    "client(clientId),transformation(transformationId)"
)


def refs_in_config(value):
    """Return GTM variable names referenced by configuration values."""
    if isinstance(value, dict):
        for part in value.values():
            yield from refs_in_config(part)
    elif isinstance(value, list):
        for part in value:
            yield from refs_in_config(part)
    elif isinstance(value, str):
        yield from VARIABLE_REFERENCE.findall(value)


def describe_version(version, *, offset, limit, tag_id):
    tags = version.get("tag", [])
    triggers = {item["triggerId"]: item for item in version.get("trigger", [])}
    variables = {item["name"]: item for item in version.get("variable", [])}
    built_ins = {item["name"] for item in version.get("builtInVariable", [])}
    tag_names = {item["name"] for item in tags}

    def trigger_references(ids):
        references = []
        for trigger_id in ids:
            trigger = triggers.get(trigger_id)
            references.append(
                {"id": trigger_id, "found_in_version": False}
                if trigger is None
                else {
                    "id": trigger_id,
                    "found_in_version": True,
                    "name": trigger["name"],
                    "type": trigger["type"],
                    "variable_references": variable_references(trigger),
                }
            )
        return references

    def variable_references(config):
        return [
            {
                "name": name,
                "kind": (
                    "custom" if name in variables else
                    "built_in" if name in built_ins else
                    "not_listed"
                ),
            }
            for name in sorted(set(refs_in_config(config)))
        ]

    by_consent = Counter(
        tag.get("consentSettings", {}).get("consentStatus", "not_reported")
        for tag in tags
    )
    selected = [tag for tag in tags if tag_id is None or tag_id == tag["tagId"]]
    result = []
    for tag in selected[offset : offset + limit]:
        consent = tag.get("consentSettings", {})
        result.append({
            "tag_id": tag["tagId"],
            "name": tag["name"],
            "type": tag["type"],
            "paused": tag.get("paused", False),
            "firing_triggers": trigger_references(tag.get("firingTriggerId", [])),
            "blocking_triggers": trigger_references(tag.get("blockingTriggerId", [])),
            "variable_references": variable_references(tag.get("parameter", [])),
            "tag_sequence": {
                phase: [
                    {"name": step["tagName"], "found_in_version": step["tagName"] in tag_names}
                    for step in tag.get(phase, [])
                ]
                for phase in ("setupTag", "teardownTag")
            },
            "additional_consent": {
                "status": consent.get("consentStatus", "not_reported"),
                "types": [
                    item["value"]
                    for item in consent.get("consentType", {}).get("list", [])
                    if item.get("type") == "template" and "value" in item
                ],
            },
        })

    return {
        "version_id": version["containerVersionId"],
        "version_name": version.get("name"),
        "container": version.get("container", {}),
        "summary": {
            "tags": len(tags),
            "paused_tags": sum(bool(tag.get("paused")) for tag in tags),
            "triggers": len(triggers),
            "variables": len(variables),
            "built_in_variables": len(built_ins),
            "server_clients": len(version.get("client", [])),
            "server_transformations": len(version.get("transformation", [])),
            "additional_consent_by_status": dict(by_consent),
        },
        "tags": result,
        "tag_found": bool(selected) if tag_id is not None else None,
        "next_offset": offset + limit if offset + limit < len(selected) else None,
        "scope": (
            "Configuration snapshot. References not listed can be GTM built-ins. "
            "Additional consent settings alone do not establish which consent is required "
            "or whether the tag fires. Verify live events separately."
        ),
    }
