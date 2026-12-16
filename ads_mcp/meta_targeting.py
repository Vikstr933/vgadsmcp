"""Merge approved audience and placement changes into Meta's live targeting."""

from copy import deepcopy

from ads_mcp.meta_ad_creatives import field_difference
from ads_mcp.write_policy import WriteBlocked

PLACEMENT_FIELDS = {
    platform: f"{platform}_positions"
    for platform in (
        "facebook",
        "instagram",
        "messenger",
        "audience_network",
        "threads",
        "whatsapp",
    )
}
ID_LIST_FIELDS = {"custom_audiences", "excluded_custom_audiences", "interests"}
PLACEMENT_KEYS = {*PLACEMENT_FIELDS.values(), "publisher_platforms"}


def writable(raw):
    if not isinstance(raw, dict):
        raise WriteBlocked("Meta visade ingen fullständig målgrupp att granska.")
    return {
        key: deepcopy(value)
        for key, value in raw.items()
        if not key.startswith("effective_") and key != "adgroup_id"
    }


def selection(targeting):
    return {key: value for key, value in targeting.items() if key in PLACEMENT_KEYS}


def normalized(data):
    """Ignore read-only labels and presentation order when checking read-back."""
    data = writable(data)
    for key in ID_LIST_FIELDS & data.keys():
        if isinstance(data[key], list):
            data[key] = sorted(
                str(item.get("id")) if isinstance(item, dict) else str(item)
                for item in data[key]
            )
    for key in PLACEMENT_KEYS | {"genders", "device_platforms", "age_range"}:
        if isinstance(data.get(key), list):
            data[key] = sorted(data[key])
    for field in ("geo_locations", "excluded_geo_locations"):
        geo = data.get(field)
        if isinstance(geo, dict) and isinstance(geo.get("countries"), list):
            geo["countries"] = sorted(geo["countries"])
    return data


def created_defaults(now, expected):
    """Drop Meta's own geo defaults that an approved create did not specify.

    Meta adds ``location_types`` to ``geo_locations`` when it creates an ad set.
    The countries and every other geographic area must still match exactly.
    """
    for field in ("geo_locations", "excluded_geo_locations"):
        geo, wanted = now.get(field), expected.get(field)
        if (
            isinstance(geo, dict)
            and isinstance(wanted, dict)
            and "location_types" not in wanted
        ):
            geo.pop("location_types", None)


def differences(actual, desired, previous=None, *, creating=False):
    if not isinstance(actual, dict):
        yield field_difference("targeting", desired, actual)
        return
    now, expected = normalized(actual), normalized(desired)
    if creating:
        created_defaults(now, expected)
    # Meta can omit an emptied field and add defaults on create.
    for key, value in expected.items():
        actual_value = now.get(key, [] if isinstance(value, list) else None)
        if actual_value != value:
            yield {
                "field": f"targeting.{key}", "expected": value, "actual": actual_value
            }
    for key in sorted(PLACEMENT_KEYS & (previous or {}).keys() - expected.keys()):
        if now.get(key):
            yield {"field": f"targeting.{key}", "expected": None, "actual": now[key]}


def matches(actual, desired, previous=None, *, creating=False):
    return (
        next(differences(actual, desired, previous, creating=creating), None)
        is None
    )


def merge(before, audience=None, placements=None, *, creating=False):
    after = writable(before)
    if audience is not None:
        values = audience.model_dump(exclude_none=True)
        if "countries" in values:
            after["geo_locations"] = {
                **after.get("geo_locations", {}),
                "countries": list(dict.fromkeys(values["countries"])),
            }
        for key in ("age_min", "age_max", "genders"):
            if key in values:
                after[key] = values[key]
        for source, dest in (
            ("custom_audience_ids", "custom_audiences"),
            ("excluded_custom_audience_ids", "excluded_custom_audiences"),
            ("interest_ids", "interests"),
        ):
            if source in values:
                if key_is_ambiguous(after, source, values[source]):
                    raise WriteBlocked(
                        "Annonsuppsättningen har redan grupperade intressen. Den strukturen behöver granskas separat."
                    )
                after[dest] = [{"id": item} for item in dict.fromkeys(values[source])]
    if after.get("age_min", 18) > after.get("age_max", 65):
        raise WriteBlocked("Lägsta ålder kan inte vara högre än högsta ålder.")
    if creating and not after.get("geo_locations", {}).get("countries"):
        raise WriteBlocked("Ange minst ett land för den nya annonsuppsättningen.")
    if placements is not None:
        for key in PLACEMENT_KEYS:
            after.pop(key, None)
        platforms = placements.model_dump(exclude={"mode"})
        if placements.mode == "manual":
            after["publisher_platforms"] = [
                key for key, values in platforms.items() if values
            ]
            after.update(
                {
                    PLACEMENT_FIELDS[key]: list(dict.fromkeys(values))
                    for key, values in platforms.items()
                    if values
                }
            )
    return after


def key_is_ambiguous(targeting, source, values):
    return (
        source == "interest_ids"
        and bool(values)
        and bool(targeting.get("flexible_spec"))
    )
