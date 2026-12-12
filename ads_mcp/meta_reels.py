"""Validate a narrowly scoped Reels carousel replacement through Meta."""

from copy import deepcopy
from typing import Annotated

from pydantic import Field

from ads_mcp import (
    meta_ad_creatives as creatives,
    meta_ad_editor as editor,
    meta_ad_specs as specs,
    meta_reporting as reporting,
)
from ads_mcp.write_policy import WriteBlocked

REELS = {"publisher_platforms": ["instagram"], "instagram_positions": ["reels"]}
UNSUPPORTED = "Annonsen behöver en egen Instagram Reels-karusellregel och en separat reservversion."


class ReelsImage(specs.Spec):
    card: Annotated[int, Field(ge=1, le=10)]
    image_hash: specs.ImageHash


def carousel_label(item, field):
    label = item.get(field)
    return label.get("name") if isinstance(label, dict) else None


def contains_label(item, name):
    labels = item.get("adlabels")
    return isinstance(labels, list) and any(
        isinstance(entry, dict) and entry.get("name") == name for entry in labels
    )


def carousel_shape(creative):
    """Require a dedicated rule and a separate fallback before editing any card."""
    story = creative.get("object_story_spec")
    if (
        not isinstance(story, dict)
        or not story.get("page_id")
        or any(
            creative.get(key)
            for key in ("object_story_id", "product_set_id", "platform_customizations")
        )
    ):
        raise WriteBlocked(UNSUPPORTED)
    feed = creative.get("asset_feed_spec")
    if not isinstance(feed, dict) or feed.get("videos") or feed.get("product_sets"):
        raise WriteBlocked(UNSUPPORTED)
    rules, carousels, images = (
        feed.get(key) for key in ("asset_customization_rules", "carousels", "images")
    )
    if any(
        not isinstance(group, list)
        or not group
        or any(not isinstance(item, dict) for item in group)
        for group in (rules, carousels, images)
    ):
        raise WriteBlocked(UNSUPPORTED)
    reels_rules = [rule for rule in rules if rule.get("customization_spec") == REELS]
    if len(reels_rules) != 1:
        raise WriteBlocked(UNSUPPORTED)
    label = carousel_label(reels_rules[0], "carousel_label")
    if (
        not isinstance(label, str)
        or not label
        or any(
            carousel_label(rule, "carousel_label") == label
            for rule in rules
            if rule is not reels_rules[0]
        )
    ):
        raise WriteBlocked(UNSUPPORTED)

    matching = [item for item in carousels if contains_label(item, label)]
    if len(matching) != 1 or len(matching[0]["adlabels"]) != 1:
        raise WriteBlocked(UNSUPPORTED)
    fallback = any(
        not rule.get("customization_spec")
        and isinstance(fallback_label := carousel_label(rule, "carousel_label"), str)
        and any(contains_label(item, fallback_label) for item in carousels)
        for rule in rules
    )
    cards = matching[0].get("child_attachments")
    if not fallback or not isinstance(cards, list) or not 2 <= len(cards) <= 10:
        raise WriteBlocked(UNSUPPORTED)
    for card in cards:
        if (
            not isinstance(card, dict)
            or card.get("video_label")
            or card.get("static_card")
        ):
            raise WriteBlocked(UNSUPPORTED)
        image_label = carousel_label(card, "image_label")
        if (
            not isinstance(image_label, str)
            or sum(contains_label(image, image_label) for image in images) != 1
        ):
            raise WriteBlocked(UNSUPPORTED)
    return feed, cards


def proposed_feed(creative, replacements):
    feed, cards = carousel_shape(deepcopy(creative))
    if len(replacements) != len({item.card for item in replacements}) or any(
        item.card > len(cards) for item in replacements
    ):
        raise WriteBlocked("Ange varje befintligt kort en gång med numrering från 1.")
    changes = []
    for replacement in replacements:
        card = cards[replacement.card - 1]
        image_hash = replacement.image_hash
        current_label = carousel_label(card, "image_label")
        images = [image for image in feed["images"] if image.get("hash") == image_hash]
        if len(images) > 1 or (images and set(images[0]) - {"hash", "adlabels"}):
            raise WriteBlocked(
                "Den valda bilden har redan en inkompatibel tillgångspost."
            )
        if images and contains_label(images[0], current_label):
            continue
        label = f"viks_ig_reels_{image_hash}"
        if any(
            contains_label(image, label)
            for image in feed["images"]
            if image.get("hash") != image_hash
        ):
            raise WriteBlocked("Bildens nya etikett krockar med en befintlig bild.")
        if images:
            image = images[0]
        else:
            image = {"hash": image_hash, "adlabels": []}
            feed["images"].append(image)
        labels = image.get("adlabels") or []
        card["image_label"] = {"name": label}
        if not contains_label(image, label):
            image["adlabels"] = [*labels, card["image_label"]]
        changes.append(replacement)
    return feed, changes


def read_carousel(conn, ad_id):
    row = editor.scope(conn, "ad", ad_id)
    creative = creatives.read(conn, creatives.creative_id(row))
    creatives.clone_fields(creative)
    return row, creative


def inspect(owner, account_id, ad_id):
    conn = reporting.personal(owner, account_id)
    account = reporting.account(conn)
    _, creative = read_carousel(conn, ad_id)
    feed, cards = carousel_shape(creative)
    return {
        "account": account,
        "ad_id": ad_id,
        "creative_id": str(creative["id"]),
        "reels_cards": [
            {
                "card": position,
                "image_hash": next(
                    image.get("hash")
                    for image in feed["images"]
                    if contains_label(image, carousel_label(card, "image_label"))
                ),
            }
            for position, card in enumerate(cards, 1)
        ],
    }


def checked_material(conn, creative, replacements):
    before = creatives.clone_fields(creative)
    feed, changes = proposed_feed(creative, replacements)
    if not changes:
        raise WriteBlocked("De valda bildfilerna finns redan på sina karusellkort.")
    dimensions = creatives.require_ratios(
        conn, {item.image_hash: (9, 16) for item in changes}
    )
    after = {**before, "asset_feed_spec": feed}
    creatives.validate_only(
        conn, {"name": creative.get("name") or "Viks carousel validation", **after}
    )
    return (
        before,
        after,
        [{**item.model_dump(), **dimensions[item.image_hash]} for item in changes],
    )


def validate(owner, account_id, ad_id, replacements):
    conn = reporting.personal(owner, account_id)
    account = reporting.account(conn)
    _, creative = read_carousel(conn, ad_id)
    _, _, cards = checked_material(conn, creative, replacements)
    return {
        "account": account,
        "ad_id": ad_id,
        "creative_id": str(creative["id"]),
        "status": "creative_spec_validated",
        "placement": "instagram_reels",
        "cards": cards,
        "applied": False,
    }


def preview(owner, account_id, ad_id, replacements):
    settings, conn, account = editor.context(owner, account_id)
    row, creative = read_carousel(conn, ad_id)
    before, after, cards = checked_material(conn, creative, replacements)
    result = editor.save_creative_edit(
        settings, owner, conn, account, row, creative, before, after
    )
    return {
        **result,
        "meta_validation": "creative_spec_validated",
        "placement": "instagram_reels",
        "cards": cards,
    }
