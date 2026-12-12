"""Read, construct and narrowly edit account-owned Meta creative specifications."""

import json
import re
from copy import deepcopy
from urllib.parse import parse_qs, urlsplit

from ads_mcp import meta_images
from ads_mcp.write_policy import WriteBlocked

WRITABLE = (
    "object_story_spec",
    "asset_feed_spec",
    "url_tags",
    "degrees_of_freedom_spec",
    "contextual_multi_ads",
)
COMPLEX = (
    "ad_disclaimer_spec",
    "regional_regulation_disclaimer_spec",
    "product_set_id",
    "destination_set_id",
    "facebook_branded_content",
    "instagram_branded_content",
    "platform_customizations",
    "creative_sourcing_spec",
    "portrait_customizations",
    "product_data",
    "omnichannel_link_spec",
    "source_facebook_post_id",
    "source_instagram_media_id",
)
DESTINATION_SCREENSHOT = "destination_screenshot_spec"
CAROUSEL_OPTIONS = {
    "portrait_customizations": {"specifications", "carousel_delivery_mode"},
    "creative_sourcing_spec": {
        DESTINATION_SCREENSHOT,
        "duplication_source",
        "dynamic_site_links_spec",
        "site_links_data_consented",
        "site_links_spec",
    },
}
VARIANTS = {
    "primary_text": ("bodies", "text"),
    "headline": ("titles", "text"),
    "description": ("descriptions", "text"),
    "image": ("images", "hash"),
}
COPY_FIELDS = {
    "primary_text": "message",
    "headline": "name",
    "description": "description",
    "image_hash": "image_hash",
}


def read(conn, creative_id):
    raw = meta_images.graph(
        conn,
        "GET",
        object_id=creative_id,
        params={
            "fields": ",".join(
                (
                    "id",
                    "account_id",
                    "name",
                    "object_story_id",
                    *WRITABLE,
                    *COMPLEX,
                )
            )
        },
    )
    if (
        str(raw.get("account_id")) != conn.account_id
        or str(raw.get("id")) != creative_id
    ):
        raise WriteBlocked(
            "Kreativmaterialet tillhör inte det valda annonskontot."
        )
    return raw


def creative_id(row):
    value = str((row.get("creative") or {}).get("id") or "")
    if not re.fullmatch(meta_images.ACCOUNT_ID, value):
        raise WriteBlocked(
            "Meta visade inget giltigt kreativmaterial på annonsen."
        )
    return value


def build(spec, name):
    link = {
        "link": spec.url,
        "message": spec.primary_text,
        "call_to_action": {
            "type": spec.call_to_action,
            "value": {"link": spec.url},
        },
    }
    if spec.headline:
        link["name"] = spec.headline
    if spec.description:
        link["description"] = spec.description
    if spec.image_hash:
        link["image_hash"] = spec.image_hash
    if spec.carousel_cards:
        link["child_attachments"] = [
            {
                "image_hash": card.image_hash,
                "link": card.url,
                "name": card.headline,
                **(
                    {"description": card.description}
                    if card.description
                    else {}
                ),
            }
            for card in spec.carousel_cards
        ]
    if spec.video:
        story = {
            "page_id": spec.page_id,
            "video_data": {
                "video_id": spec.video.video_id,
                "image_hash": spec.video.thumbnail_image_hash,
                "message": spec.primary_text,
                "call_to_action": link["call_to_action"],
                **({"title": spec.headline} if spec.headline else {}),
                **(
                    {"link_description": spec.description}
                    if spec.description
                    else {}
                ),
            },
        }
    else:
        story = {"page_id": spec.page_id, "link_data": link}
    if spec.instagram_user_id:
        story["instagram_user_id"] = spec.instagram_user_id
    result = {
        "name": name,
        "object_story_spec": story,
        **({"url_tags": spec.url_tags} if spec.url_tags else {}),
    }
    if spec.portrait_image_hash:
        story.pop("link_data")
        result["asset_feed_spec"] = placement_feed(spec)
    return result


def placement_feed(spec):
    square, portrait = {"name": "viks_square"}, {"name": "viks_portrait"}
    rules = [
        {
            "customization_spec": {
                "publisher_platforms": ["facebook"],
                "facebook_positions": ["story", "facebook_reels"],
            },
            "image_label": portrait,
            "priority": 1,
        },
        {
            "customization_spec": {
                "publisher_platforms": ["instagram"],
                "instagram_positions": ["story", "reels"],
            },
            "image_label": portrait,
            "priority": 2,
        },
        {"customization_spec": {}, "image_label": square, "priority": 3},
    ]
    return {
        "ad_formats": ["SINGLE_IMAGE"],
        "optimization_type": "PLACEMENT",
        "images": [
            {"hash": spec.image_hash, "adlabels": [square]},
            {"hash": spec.portrait_image_hash, "adlabels": [portrait]},
        ],
        "bodies": [{"text": spec.primary_text}],
        **({"titles": [{"text": spec.headline}]} if spec.headline else {}),
        **(
            {"descriptions": [{"text": spec.description}]}
            if spec.description
            else {}
        ),
        "link_urls": [{"website_url": spec.url}],
        "call_to_action_types": [spec.call_to_action],
        "asset_customization_rules": rules,
    }


def carousel_option_scope(creative):
    story = creative.get("object_story_spec")
    link = story.get("link_data") if isinstance(story, dict) else None
    if not isinstance(link, dict):
        return False
    cards = link.get("child_attachments")
    return (
        not creative.get("object_story_id")
        and not creative.get("asset_feed_spec")
        and isinstance(cards, list)
        and 2 <= len(cards) <= 10
        and all(
            isinstance(card, dict)
            and (card.get("image_hash") or card.get("picture"))
            and not (card.get("video_id") or card.get("static_card"))
            for card in cards
        )
    )


def copy_blockers(creative, *, preserve_carousel_options=False):
    for key in COMPLEX:
        value = creative.get(key)
        if not value:
            continue
        if (
            preserve_carousel_options
            and key in CAROUSEL_OPTIONS
            and isinstance(value, dict)
        ):
            yield from (
                f"{key}.{field}" for field in sorted(value.keys() - CAROUSEL_OPTIONS[key])
            )
        else:
            yield key


def clone_fields(creative, *, preserve_carousel_options=False):
    blockers = list(copy_blockers(
        creative, preserve_carousel_options=preserve_carousel_options
    ))
    if blockers:
        raise WriteBlocked(
            "Viks kan inte bevara följande kreativa fält i den här ändringen. "
            + ", ".join(blockers)
            + "."
        )
    fields = (*WRITABLE, *CAROUSEL_OPTIONS) if preserve_carousel_options else WRITABLE
    return {key: value for key in fields if (value := creative.get(key))}


def change_assets(creative, edits):
    basic = edits.model_dump(
        exclude={"carousel_cards", "variants"}, exclude_none=True
    )
    preserve_options = (
        bool(edits.carousel_cards)
        and not basic
        and not edits.variants
        and all(
            card.image_hash and card.headline is None and card.description is None
            for card in edits.carousel_cards
        )
        and carousel_option_scope(creative)
    )
    before = clone_fields(creative, preserve_carousel_options=preserve_options)
    after = deepcopy(before)
    story = after.get("object_story_spec") or {}
    if not story.get("page_id") or any(
        story.get(key)
        for key in (
            "template_data",
            "photo_data",
            "text_data",
            "product_data",
        )
    ):
        raise WriteBlocked(
            "Annonsen behöver ett redigerbart länkinlägg eller en videospecifikation."
        )
    feed = after.get("asset_feed_spec")
    if feed:
        if basic or edits.carousel_cards or not edits.variants:
            raise WriteBlocked(
                "Ange vilka numrerade tillgångar i annonsens tillgångsflöde som ska ändras."
            )
        if feed.get("carousels") and any(
            item.asset_type == "image" for item in edits.variants
        ):
            raise WriteBlocked(
                "Använd den särskilda Reels-förhandsgranskningen för bilder i placeringsanpassade karuseller."
            )
        changed = set()
        for edit in edits.variants:
            array, field = VARIANTS[edit.asset_type]
            key = (array, edit.position)
            items = feed.get(array) or []
            if (
                key in changed
                or edit.position > len(items)
                or field not in items[edit.position - 1]
            ):
                raise WriteBlocked(
                    "Tillgångens position saknas eller har angetts flera gånger."
                )
            if field == "hash" and not re.fullmatch(
                meta_images.HASH, edit.value
            ):
                raise WriteBlocked("Ange en Meta-bildhash för bildvarianten.")
            items[edit.position - 1][field] = edit.value
            changed.add(key)
    else:
        if edits.variants:
            raise WriteBlocked(
                "Annonsen använder inget tillgångsflöde med varianter."
            )
        if story.get("link_data"):
            link = story["link_data"]
            cards = link.get("child_attachments") or []
            if cards and "image_hash" in basic:
                raise WriteBlocked(
                    "Ange vilket karusellkort som ska få den nya bilden."
                )
            changed_cards = set()
            for card in edits.carousel_cards:
                if card.position in changed_cards or card.position > len(cards):
                    raise WriteBlocked(
                        "Karusellkortet saknas eller har angetts flera gånger."
                    )
                values = card.model_dump(
                    exclude={"position"}, exclude_none=True
                )
                if "image_hash" in values and cards[card.position - 1].get(
                    "video_id"
                ):
                    raise WriteBlocked(
                        "Kortet är ett videokort. Välj ett bildkort för bildbytet."
                    )
                link_fields(cards[card.position - 1], values)
                changed_cards.add(card.position)
            link_fields(link, basic)
        elif story.get("video_data") and not edits.carousel_cards:
            video = story["video_data"]
            video_fields = {
                **COPY_FIELDS,
                "headline": "title",
                "description": "link_description",
            }
            video.update(
                {video_fields[key]: value for key, value in basic.items()}
            )
            if "image_hash" in basic:
                video.pop("image_url", None)
        else:
            raise WriteBlocked(
                "Viks kunde inte identifiera annonsens text- och bildfält."
            )
    if before == after:
        raise WriteBlocked(
            "Förslaget innehåller ingen förändring av annonsmaterialet."
        )
    return before, after


def link_fields(data, values):
    data.update({COPY_FIELDS[key]: value for key, value in values.items()})
    if "image_hash" in values:
        data.pop("picture", None)
        data.pop("image_url", None)


def image_hashes(document):
    """Collect account image hashes from the approved form or provider snapshot."""
    values = set()
    if isinstance(document, dict):
        for key, value in document.items():
            if (
                key in {"image_hash", "hash"}
                and isinstance(value, str)
                and re.fullmatch(meta_images.HASH, value)
            ):
                values.add(value)
            elif isinstance(value, (dict, list)):
                values.update(image_hashes(value))
    elif isinstance(document, list):
        for item in document:
            values.update(image_hashes(item))
    return values


def images(conn, hashes, *, include_url=False, required=None, original=False):
    if not hashes:
        return []
    result = meta_images.graph(
        conn,
        "GET",
        "/adimages",
        params={
            "hashes": json.dumps(sorted(hashes)),
            "limit": min(len(hashes), 100),
            "fields": "hash,name,width,height,status"
            + (",url" if include_url else "")
            + (",original_width,original_height" if original else ""),
        },
    )
    rows = result.get("data")
    if not isinstance(rows, list) or not all(
        isinstance(row, dict) for row in rows
    ):
        raise WriteBlocked("Meta returnerade ingen giltig bildlista.")
    found = {
        row["hash"]: row
        for row in rows
        if row.get("hash") in hashes and row.get("status", "ACTIVE") == "ACTIVE"
    }
    if not (hashes if required is None else required) <= found.keys():
        raise WriteBlocked(
            "Meta bekräftade inte att alla bilder finns i det valda kontots bildbibliotek."
        )
    fields = ("hash", "name", "width", "height") + (
        ("url",) if include_url else ()
    )
    if original:
        fields += ("original_width", "original_height")
    return [
        {key: row.get(key) for key in fields}
        for _, row in sorted(found.items())
    ]


def require_ratios(conn, ratios):
    result = {}
    for row in images(conn, set(ratios), original=True):
        x, y = ratios[row["hash"]]
        width, height = row["original_width"], row["original_height"]
        if (
            type(width) is not int
            or type(height) is not int
            or width <= 0
            or height <= 0
            or width * y != height * x
        ):
            raise WriteBlocked(
                f"Bild {row['hash']} behöver originalformat {x}:{y}."
            )
        result[row["hash"]] = {"width": width, "height": height}
    return result


def validate_only(conn, payload):
    form = {
        key: (
            json.dumps(value, ensure_ascii=False)
            if isinstance(value, (dict, list, bool))
            else str(value)
        )
        for key, value in payload.items()
    }
    form["execution_options"] = '["validate_only"]'
    response = meta_images.graph(conn, "POST", "/adcreatives", data=form)
    if response != {"success": True}:
        raise WriteBlocked(
            "Meta bekräftade inte att kreativmaterialet passerade validate_only."
        )


def preview_url(row):
    url = row.get("url") or ""
    parsed = urlsplit(url)
    host = parsed.hostname or ""
    if (
        parsed.scheme != "https"
        or not host.endswith((".fbcdn.net", ".fbsbx.com"))
        or parsed.netloc != host
        or parsed.fragment
        or {"access_token", "appsecret_proof"}
        & {key.lower() for key in parse_qs(parsed.query)}
    ):
        return None
    return url


def field_difference(path, expected, actual):
    def value(item):
        if isinstance(item, dict):
            return {"type": "object"}
        if isinstance(item, list):
            return {"type": "array", "length": len(item)}
        return item

    return {"field": path, "expected": value(expected), "actual": value(actual)}


def differences(actual, expected, path, *, exact_field=None):
    """Compare approved creative fields and preserve the order of its lists."""
    if path == exact_field:
        if json.dumps(actual, sort_keys=True) != json.dumps(expected, sort_keys=True):
            yield field_difference(path, expected, actual)
    elif isinstance(expected, dict):
        if not isinstance(actual, dict):
            yield field_difference(path, expected, actual)
            return
        for key, value in expected.items():
            child_path = f"{path}.{key}"
            if child_path == exact_field and key not in actual:
                yield field_difference(child_path, value, None)
            else:
                yield from differences(
                    actual.get(key), value, child_path, exact_field=exact_field
                )
    elif isinstance(expected, list):
        if not isinstance(actual, list):
            yield field_difference(path, expected, actual)
            return
        if len(actual) != len(expected):
            yield field_difference(f"{path}.length", len(expected), len(actual))
        for index, (left, right) in enumerate(zip(actual, expected), start=1):
            yield from differences(
                left, right, f"{path}[{index}]", exact_field=exact_field
            )
    elif actual != expected:
        yield field_difference(path, expected, actual)


def replacement_differences(actual, expected):
    yield from differences(
        actual,
        expected,
        "creative",
        exact_field=f"creative.creative_sourcing_spec.{DESTINATION_SCREENSHOT}",
    )
    if CAROUSEL_OPTIONS.keys() & expected.keys():
        for field in copy_blockers(actual, preserve_carousel_options=True):
            root, _, child = field.partition(".")
            value = actual[root].get(child) if child else actual[root]
            yield field_difference(f"creative.{field}", None, value)
        for field, supported_keys in CAROUSEL_OPTIONS.items():
            wanted = expected.get(field) or {}
            received = actual.get(field)
            if isinstance(received, dict):
                extra = (received.keys() & supported_keys) - wanted.keys()
                for key in sorted(extra):
                    yield field_difference(f"creative.{field}.{key}", None, received[key])
