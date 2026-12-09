"""Read and atomically replace text links on one existing PMax asset group."""

from collections import Counter
from html import escape

from ads_mcp.search_campaigns import Compiler
from ads_mcp.write_policy import WriteBlocked


def snapshot(gateway, change):
    edit = change.pmax_text_edit
    account = change.customer_id
    root = f"customers/{account}"
    group_resource = f"{root}/assetGroups/{edit.asset_group_id}"
    rows = gateway.rows(
        account,
        "SELECT asset_group.resource_name, asset_group.campaign, asset_group.name, "
        "asset_group.status, campaign.id, campaign.name, campaign.status, "
        "campaign.advertising_channel_type, campaign.shopping_setting.merchant_id, "
        "campaign.shopping_setting.feed_label FROM asset_group "
        f"WHERE asset_group.id = {edit.asset_group_id} AND campaign.id = {edit.campaign_id}",
    )
    if len(rows) != 1:
        raise WriteBlocked("The asset group was not found in the selected campaign.")
    group, campaign = rows[0].asset_group, rows[0].campaign
    if (
        group.resource_name != group_resource
        or group.campaign != f"{root}/campaigns/{edit.campaign_id}"
        or str(campaign.id) != edit.campaign_id
        or campaign.advertising_channel_type.name != "PERFORMANCE_MAX"
        or campaign.status.name not in ("PAUSED", "ENABLED")
        or group.status.name not in ("PAUSED", "ENABLED")
    ):
        raise WriteBlocked(
            "Select an existing asset group in a Performance Max campaign."
        )
    rows = gateway.rows(
        account,
        "SELECT asset_group_asset.resource_name, asset_group_asset.asset_group, "
        "asset_group_asset.asset, asset_group_asset.status, asset_group_asset.field_type, "
        "asset_group_asset.source, asset.id, asset.text_asset.text FROM asset_group_asset "
        f"WHERE asset_group_asset.asset_group = '{group_resource}' "
        "AND asset_group_asset.field_type IN ('HEADLINE', 'LONG_HEADLINE', 'DESCRIPTION') "
        "AND asset_group_asset.source = 'ADVERTISER' "
        "AND asset_group_asset.status IN ('ENABLED', 'PAUSED')",
    )
    links = []
    for row in rows:
        link, asset = row.asset_group_asset, row.asset
        field = link.field_type.name
        asset_id = str(asset.id)
        expected_link = (
            f"{root}/assetGroupAssets/{edit.asset_group_id}~{asset_id}~{field}"
        )
        if (
            link.asset_group != group_resource
            or link.asset != f"{root}/assets/{asset_id}"
            or link.resource_name != expected_link
            or link.source.name != "ADVERTISER"
            or field not in ("HEADLINE", "LONG_HEADLINE", "DESCRIPTION")
            or link.status.name not in ("ENABLED", "PAUSED")
            or not asset.text_asset.text
        ):
            raise WriteBlocked("Google returned an unexpected text asset link.")
        links.append(
            dict(
                id=asset_id,
                type=field,
                text=asset.text_asset.text,
                status=link.status.name,
                resource=expected_link,
            )
        )
    return {
        "target": {
            "campaign_id": edit.campaign_id,
            "campaign_name": campaign.name,
            "campaign_status": campaign.status.name,
            "group_id": edit.asset_group_id,
            "group_name": group.name,
            "group_status": group.status.name,
            "group_resource": group_resource,
            "merchant_id": str(campaign.shopping_setting.merchant_id or ""),
            "feed_label": campaign.shopping_setting.feed_label,
        },
        "links": sorted(links, key=lambda link: link["resource"]),
    }


def replacements(change, before):
    links = before["pmax_text"]["links"]
    by_id = {(link["id"], link["type"]): link for link in links}
    used = {(link["type"], link["text"].strip().casefold()) for link in links}
    edits = []
    for item in change.pmax_text_edit.replacements:
        link = by_id.get((item.asset_id, item.field_type))
        if not link or link["status"] != "ENABLED":
            raise WriteBlocked(
                "Select existing enabled advertiser text from this asset group."
            )
        key = (item.field_type, item.text.strip().casefold())
        if key in used:
            raise WriteBlocked(
                "Replacement text must be distinct within its field type."
            )
        used.add(key)
        edits.append((link, item.text))
    return edits


def operations(gateway, change, before):
    edits = replacements(change, before)
    builder = Compiler(gateway.client, change.customer_id)
    resources = {}
    for text in dict.fromkeys(text for _, text in edits):
        resource = builder.resource("assets")
        builder.create("asset", {"resource_name": resource, "text_asset.text": text})
        resources[text] = resource

    # Keep every AssetGroupAsset operation consecutive. Google validates the
    # minimum/maximum counts after the last operation in the group.
    for link, _ in edits:
        operation = gateway.client.get_type("MutateOperation")
        operation.asset_group_asset_operation.remove = link["resource"]
        builder.operations.append(operation)
    for link, text in edits:
        builder.create(
            "asset_group_asset",
            {
                "asset_group": before["pmax_text"]["target"]["group_resource"],
                "asset": resources[text],
                "field_type": link["type"],
            },
        )
    return builder.operations


def verify(change, before, actual):
    old, new = before["pmax_text"], actual["pmax_text"]
    edits = replacements(change, before)
    removed = {link["resource"] for link, _ in edits}
    current = {link["resource"]: link for link in new["links"]}
    retained = {
        link["resource"]: link
        for link in old["links"]
        if link["resource"] not in removed
    }
    additions = Counter(
        (link["type"], link["text"], link["status"])
        for resource, link in current.items()
        if resource not in retained
    )
    expected = Counter((link["type"], text, "ENABLED") for link, text in edits)
    if (
        old["target"] != new["target"]
        or removed.intersection(current)
        or any(current.get(resource) != link for resource, link in retained.items())
        or additions != expected
    ):
        raise WriteBlocked("Read-back did not match the reviewed PMax text changes.")
    return actual


def review(change, before):
    return {
        "target": before["pmax_text"]["target"],
        "replacements": [
            {
                "asset_id": link["id"],
                "field_type": link["type"],
                "before": link["text"],
                "after": text,
            }
            for link, text in replacements(change, before)
        ],
        "effect": "Replace the selected text links in this asset group only. Original assets remain in the account library.",
    }


def render_review(plan):
    target = plan["review"]["target"]
    status = {"PAUSED": "Pausad", "ENABLED": "Aktiverad"}
    fields = {
        "HEADLINE": "Rubrik",
        "LONG_HEADLINE": "Lång rubrik",
        "DESCRIPTION": "Beskrivning",
    }
    rows = [
        ("Google Ads-konto", plan["customer_id"]),
        ("Kampanj", f"{target['campaign_name']} ({target['campaign_id']})"),
        ("Tillgångsgrupp", f"{target['group_name']} ({target['group_id']})"),
        ("Kampanjstatus", status[target["campaign_status"]]),
        ("Status på tillgångsgruppen", status[target["group_status"]]),
    ]
    if target["merchant_id"]:
        rows.append(("Merchant Center", target["merchant_id"]))
    if target["feed_label"]:
        rows.append(("Flödesetikett", target["feed_label"]))
    for row in plan["review"]["replacements"]:
        rows.append(
            (
                f"{fields[row['field_type']]} ({row['asset_id']})",
                f"{row['before']} → {row['after']}",
            )
        )
    return (
        "<dl>"
        + "".join(
            f"<dt>{escape(label)}</dt><dd>{escape(value)}</dd>" for label, value in rows
        )
        + "</dl>"
    )
