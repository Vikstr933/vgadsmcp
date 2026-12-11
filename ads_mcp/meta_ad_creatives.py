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
    "product_set_id",
    "destination_set_id",
    "facebook_branded_content",
    "instagram_branded_content",
    "platform_customizations",
    "creative_sourcing_spec",
    "portrait_customizations",
    "product_data",
    "source_facebook_post_id",
    "source_instagram_media_id",
)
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
                ("id", "account_id", "name", "object_story_id", *WRITABLE, *COMPLEX)
            )
        },
    )
    if (
        str(raw.get("account_id")) != conn.account_id
        or str(raw.get("id")) != creative_id
    ):
        raise WriteBlocked("Kreativmaterialet tillhör inte det valda annonskontot.")
    return raw


def creative_id(row):
    value = str((row.get("creative") or {}).get("id") or "")
    if not re.fullmatch(meta_images.ACCOUNT_ID, value):
        raise WriteBlocked("Meta visade inget giltigt kreativmaterial på annonsen.")
    return value


def build(spec, name):
    link = {
        "link": spec.url,
        "message": spec.primary_text,
        "call_to_action": {"type": spec.call_to_action, "value": {"link": spec.url}},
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
                **({"description": card.description} if card.description else {}),
            }
            for card in spec.carousel_cards
        ]
    story = {"page_id": spec.page_id, "link_data": link}
    if spec.instagram_user_id:
        story["instagram_user_id"] = spec.instagram_user_id
    return {
        "name": name,
        "object_story_spec": story,
        **({"url_tags": spec.url_tags} if spec.url_tags else {}),
    }


def change_assets(creative, edits):
    if any(creative.get(key) for key in COMPLEX):
        raise WriteBlocked(
            "Annonsen använder en katalog-, partner- eller annan avancerad kreativtyp."
        )
    before = {key: value for key in WRITABLE if (value := creative.get(key))}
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
    basic = edits.model_dump(exclude={"carousel_cards", "variants"}, exclude_none=True)
    feed = after.get("asset_feed_spec")
    if feed:
        if basic or edits.carousel_cards or not edits.variants:
            raise WriteBlocked(
                "Ange vilka numrerade tillgångar i annonsens tillgångsflöde som ska ändras."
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
            if field == "hash" and not re.fullmatch(meta_images.HASH, edit.value):
                raise WriteBlocked("Ange en Meta-bildhash för bildvarianten.")
            items[edit.position - 1][field] = edit.value
            changed.add(key)
    else:
        if edits.variants:
            raise WriteBlocked("Annonsen använder inget tillgångsflöde med varianter.")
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
                values = card.model_dump(exclude={"position"}, exclude_none=True)
                if "image_hash" in values and cards[card.position - 1].get("video_id"):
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
            video.update({video_fields[key]: value for key, value in basic.items()})
            if "image_hash" in basic:
                video.pop("image_url", None)
        else:
            raise WriteBlocked(
                "Viks kunde inte identifiera annonsens text- och bildfält."
            )
    if before == after:
        raise WriteBlocked("Förslaget innehåller ingen förändring av annonsmaterialet.")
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


def images(conn, hashes, *, include_url=False, required=None):
    if not hashes:
        return []
    result = meta_images.graph(
        conn,
        "GET",
        "/adimages",
        params={
            "hashes": json.dumps(sorted(hashes)),
            "limit": min(len(hashes), 100),
            "fields": "hash,name,width,height,status" + (",url" if include_url else ""),
        },
    )
    rows = result.get("data")
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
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
    fields = ("hash", "name", "width", "height") + (("url",) if include_url else ())
    return [{key: row.get(key) for key in fields} for _, row in sorted(found.items())]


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


def contains(actual, expected):
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(
            contains(actual.get(key), value) for key, value in expected.items()
        )
    if isinstance(expected, list):
        return (
            isinstance(actual, list)
            and len(actual) == len(expected)
            and all(contains(left, right) for left, right in zip(actual, expected))
        )
    return actual == expected
