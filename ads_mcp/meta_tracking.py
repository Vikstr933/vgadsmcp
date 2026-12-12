"""Preserve existing tracking while adding a Meta website pixel."""

import json

from ads_mcp import meta_images, meta_reporting as reporting
from ads_mcp.write_policy import WriteBlocked


def website_spec(pixel_id):
    return {"action.type": ["offsite_conversion"], "fb_pixel": [pixel_id]}


def add_pixel(specs, pixel_id):
    pixels, complete = reporting.website_pixel_ids(specs)
    if not complete:
        raise WriteBlocked("Meta visade inte fullständiga spårningsinställningar för annonsen.")
    if pixel_id in pixels:
        raise WriteBlocked("Webbplatspixeln finns redan i annonsens spårningsinställningar.")
    return [*specs, website_spec(pixel_id)]


def validate_only(conn, payload, *, ad_id=None):
    response = meta_images.graph(
        conn,
        "POST",
        "" if ad_id else "/ads",
        object_id=ad_id,
        data={**payload, "execution_options": '["validate_only"]'},
    )
    if response != {"success": True}:
        raise WriteBlocked("Meta bekräftade inte att annonsspårningen passerade förhandsvalideringen.")


def normalized_specs(specs):
    """Compare equivalent scalar/list forms and grouped website pixel IDs."""
    for spec in specs:
        normalized = {}
        for key, value in spec.items():
            values = value if isinstance(value, list) else [value]
            normalized[key] = sorted(
                json.dumps(str(item) if type(item) in (str, int) else item, sort_keys=True)
                for item in values
            )
        if "fb_pixel" in normalized and '"offsite_conversion"' in normalized["action.type"]:
            for pixel in normalized["fb_pixel"]:
                yield json.dumps({**normalized, "fb_pixel": [pixel]}, sort_keys=True)
        else:
            yield json.dumps(normalized, sort_keys=True)


def differences(actual, expected):
    pixels, complete = reporting.website_pixel_ids(actual)
    expected_pixels, _ = reporting.website_pixel_ids(expected)
    if not complete or pixels != expected_pixels:
        yield {
            "field": "tracking_specs.fb_pixel",
            "expected": sorted(expected_pixels),
            "actual": sorted(pixels) if complete else None,
        }
    elif not set(normalized_specs(expected)).issubset(normalized_specs(actual)):
        yield {
            "field": "tracking_specs",
            "expected": expected,
            "actual": actual,
        }
