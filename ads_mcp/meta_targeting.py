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


def normalized_interests(group):
    if isinstance(group, dict) and isinstance(group.get("interests"), list):
        group["interests"] = sorted(
            (
                (
                    {k: v for k, v in item.items() if k != "name"}
                    if isinstance(item, dict)
                    else item
                )
                for item in group["interests"]
            ),
            key=str,
        )


def normalized(data):
    """Ignore read-only labels and presentation order when checking read-back."""
    data = writable(data)
    if isinstance(data.get("flexible_spec"), list):
        for group in data["flexible_spec"]:
            normalized_interests(group)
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
        if isinstance(geo, dict) and isinstance(geo.get("cities"), list):
            cities = geo["cities"]
            for city in cities:
                if isinstance(city, dict):
                    for label in ("name", "country", "region", "region_id"):
                        city.pop(label, None)
            cities.sort(
                key=lambda c: str(c.get("key")) if isinstance(c, dict) else str(c)
            )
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
                "field": f"targeting.{key}",
                "expected": value,
                "actual": actual_value,
            }
    removed = PLACEMENT_KEYS | {"interests", "flexible_spec", "excluded_geo_locations"}
    for key in sorted(removed & (previous or {}).keys() - expected.keys()):
        if now.get(key):
            yield {"field": f"targeting.{key}", "expected": None, "actual": now[key]}


def matches(actual, desired, previous=None, *, creating=False):
    return next(differences(actual, desired, previous, creating=creating), None) is None


def merge_geo(after, values, *, creating):
    for prefix in ("", "excluded_"):
        field = prefix + "geo_locations"
        regions = after.get(field, {})
        if not isinstance(regions, dict):
            raise WriteBlocked("Meta visade ingen fullständig geografisk avgränsning.")
        if not any(prefix + k in values for k in ("countries", "cities")):
            continue
        if (
            not prefix
            and values.get("cities")
            and regions.get("countries")
            and "countries" not in values
        ):
            raise WriteBlocked(
                "Ange också countries. Välj [] för att ersätta hela länder med städer."
            )
        for key in ("countries", "cities"):
            if prefix + key not in values:
                continue
            items = values[prefix + key]
            if not items:
                regions.pop(key, None)
            elif key == "cities":
                if len({city["key"] for city in items}) != len(items):
                    raise WriteBlocked(
                        "Ange varje stad endast en gång per geografiskt urval."
                    )
                regions[key] = items
            else:
                regions[key] = list(dict.fromkeys(items))
        if regions.get("countries") or regions.get("cities"):
            after[field] = regions
        elif not prefix:
            raise WriteBlocked("Ange minst ett land eller en stad.")
        elif not regions.keys() - {"location_types"}:
            after.pop(field, None)
    included = after.get("geo_locations", {})
    excluded = after.get("excluded_geo_locations", {})
    if creating and not (included.get("countries") or included.get("cities")):
        raise WriteBlocked(
            "Ange minst ett land eller en stad för den nya annonsuppsättningen."
        )
    if set(included.get("countries", [])) & set(excluded.get("countries", [])):
        raise WriteBlocked("Samma land kan inte både ingå och uteslutas.")
    if {c["key"] for c in included.get("cities", [])} & {
        c["key"] for c in excluded.get("cities", [])
    }:
        raise WriteBlocked("Samma stad kan inte både ingå och uteslutas.")


def merge_interests(after, ids):
    groups = after.get("flexible_spec")
    if groups and not (
        isinstance(groups, list)
        and len(groups) == 1
        and isinstance(groups[0], dict)
        and set(groups[0]) == {"interests"}
        and not after.get("interests")
    ):
        raise WriteBlocked(
            "Grupperade intressen med flera villkor behöver granskas separat."
        )
    after.pop("interests", None)
    if ids:
        after["flexible_spec"] = [
            {"interests": [{"id": item} for item in dict.fromkeys(ids)]}
        ]
    else:
        after.pop("flexible_spec", None)


def merge(before, audience=None, placements=None, *, creating=False):
    after = writable(before)
    values = audience.model_dump(exclude_none=True) if audience is not None else {}
    merge_geo(after, values, creating=creating)
    if creating:
        after.setdefault("targeting_automation", {"advantage_audience": 0})
    if audience is not None:
        for field in ("targeting_automation", "targeting_relaxation_types"):
            if field in values:
                if not isinstance(after.get(field, {}), dict):
                    raise WriteBlocked(
                        "Meta visade inte fullständiga inställningar för målgruppsbreddning."
                    )
                after[field] = {**after.get(field, {}), **values[field]}
        if "interest_ids" in values:
            merge_interests(after, values["interest_ids"])
        for key in ("age_min", "age_max", "genders"):
            if key in values:
                after[key] = values[key]
        for source, dest in (
            ("custom_audience_ids", "custom_audiences"),
            ("excluded_custom_audience_ids", "excluded_custom_audiences"),
        ):
            if source in values:
                after[dest] = [{"id": item} for item in dict.fromkeys(values[source])]
    if after.get("age_min", 18) > after.get("age_max", 65):
        raise WriteBlocked("Lägsta ålder kan inte vara högre än högsta ålder.")
    if (after.get("targeting_automation") or {}).get("advantage_audience") == 1:
        if after.get("age_min", 18) > 25 and (
            creating or {"age_min", "targeting_automation"} & values.keys()
        ):
            raise WriteBlocked(
                "Advantage+ kan inte kombineras med en vald minimiålder över 25. Välj originalmålgrupp eller ändra åldern."
            )
        if {
            "targeting_automation",
            "targeting_relaxation_types",
        } & values.keys() and 0 in (
            after.get("targeting_relaxation_types") or {}
        ).values():
            raise WriteBlocked(
                "Stäng också av Advantage+ för att begränsa målgruppsbreddning."
            )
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
