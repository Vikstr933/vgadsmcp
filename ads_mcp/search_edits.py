"""Read, plan and verify narrowly scoped changes to existing Search campaigns."""

from decimal import Decimal
from html import escape

from ads_mcp.search_edits_schema import (
    AddKeywordsEdit,
    BiddingEdit,
    NegativeListEdit,
    SearchPartnersEdit,
)
from ads_mcp.write_policy import WriteBlocked


def quote(text):
    return "'" + text.replace("\\", "\\\\").replace("'", "\\'") + "'"


def only(rows, message):
    if len(rows) != 1:
        raise WriteBlocked(message)
    return rows[0]


def campaigns(api, cid, ids):
    rows = api.rows(
        cid,
        "SELECT campaign.id, campaign.name, campaign.status, "
        "campaign.advertising_channel_type FROM campaign WHERE campaign.id IN ("
        + ",".join(sorted(ids))
        + ")",
    )
    result = {
        str(r.campaign.id): {
            "name": r.campaign.name,
            "status": r.campaign.status.name,
            "channel": r.campaign.advertising_channel_type.name,
        }
        for r in rows
    }
    if set(result) != set(ids):
        raise WriteBlocked("One or more campaigns could not be read.")
    return result


def read_list(api, cid, edit):
    selector = (
        f"shared_set.id = {edit.shared_set_id}"
        if edit.shared_set_id
        else "shared_set.name = " + quote(edit.list_name)
    )
    sets = api.rows(
        cid,
        "SELECT shared_set.resource_name, shared_set.id, shared_set.name, "
        "shared_set.type, shared_set.reference_count FROM shared_set "
        f"WHERE shared_set.status = 'ENABLED' AND {selector}",
    )
    ref, terms, linked = None, [], []
    if sets or edit.shared_set_id:
        shared = only(sets, "Select a unique enabled shared list.").shared_set
        ref = shared.resource_name
        if (
            ref != f"customers/{cid}/sharedSets/{shared.id}"
            or shared.name != edit.list_name
            or shared.type_.name != "NEGATIVE_KEYWORDS"
        ):
            raise WriteBlocked(
                "Select a client-owned negative keyword list with the matching name."
            )
        terms = sorted(
            (
                {
                    "text": r.shared_criterion.keyword.text,
                    "match_type": r.shared_criterion.keyword.match_type.name,
                }
                for r in api.rows(
                    cid,
                    "SELECT shared_criterion.keyword.text, shared_criterion.keyword.match_type "
                    f"FROM shared_criterion WHERE shared_criterion.shared_set = '{ref}' LIMIT 501",
                )
            ),
            key=lambda k: (k["text"], k["match_type"]),
        )
        if len(terms) > 500:
            raise WriteBlocked("This list exceeds the 500-term approval view.")
        rows = api.rows(
            cid,
            "SELECT campaign_shared_set.campaign FROM campaign_shared_set "
            f"WHERE campaign_shared_set.shared_set = '{ref}' AND campaign_shared_set.status = 'ENABLED'",
        )
        linked = sorted(r.campaign_shared_set.campaign.split("/")[-1] for r in rows)
        if len(linked) != shared.reference_count:
            raise WriteBlocked(
                "Cannot confirm every existing campaign link for this shared list."
            )
    return {
        "list_resource": ref,
        "terms": terms,
        "linked": linked,
        "campaigns": campaigns(api, cid, set(edit.campaign_ids) | set(linked)),
    }


def term_key(k):
    return k["text"].strip().casefold(), k["match_type"]


def missing_terms(edit, state):
    existing = {term_key(k) for k in state["terms"]}
    return [k for k in edit.keywords if term_key(k.model_dump()) not in existing]


def read_keyword(api, cid, edit):
    prefix = "ad_group_criterion."
    names = (
        "resource_name",
        "status",
        "negative",
        "type",
        "keyword.text",
        "keyword.match_type",
        "cpc_bid_micros",
        "final_urls",
        "final_mobile_urls",
        "tracking_url_template",
        "final_url_suffix",
        "url_custom_parameters",
        "labels",
    )
    query = (
        "SELECT campaign.id, campaign.bidding_strategy_type, ad_group.status, "
        + ", ".join(prefix + n for n in names)
        + " FROM ad_group_criterion "
        f"WHERE campaign.id = {edit.campaign_id} AND ad_group.id = {edit.ad_group_id} "
        "AND ad_group_criterion.type = 'KEYWORD' AND ad_group_criterion.negative = FALSE "
        "AND ad_group_criterion.status IN ('ENABLED','PAUSED') AND "
    )
    row = only(
        api.rows(cid, query + f"{prefix}criterion_id = {edit.criterion_id}"),
        "The original positive keyword is missing or removed.",
    )
    if row.ad_group.status.name not in ("ENABLED", "PAUSED"):
        raise WriteBlocked("Select a non-removed ad group.")
    k = row.ad_group_criterion
    matches = api.rows(
        cid,
        query
        + prefix
        + "keyword.text = "
        + quote(k.keyword.text)
        + f" AND {prefix}keyword.match_type = '{edit.match_type}'",
    )
    if len(matches) > 1:
        raise WriteBlocked("Multiple destination keywords found.")

    def details(obj):
        return {
            "resource": obj.resource_name,
            "status": obj.status.name,
            "text": obj.keyword.text,
            "match_type": obj.keyword.match_type.name,
            "cpc": obj.cpc_bid_micros,
            "urls": list(obj.final_urls),
            "mobile_urls": list(obj.final_mobile_urls),
            "template": obj.tracking_url_template,
            "suffix": obj.final_url_suffix,
            "parameters": {p.key: p.value for p in obj.url_custom_parameters},
            "labels": sorted(obj.labels),
        }

    return {
        "campaigns": campaigns(api, cid, {edit.campaign_id}),
        "source": details(k),
        "strategy": row.campaign.bidding_strategy_type.name,
        "destination": details(matches[0].ad_group_criterion) if matches else None,
    }


def read_bidding(api, cid, edit):
    where = f" WHERE campaign.id = {edit.campaign_id}"
    row = only(
        api.rows(
            cid,
            "SELECT campaign.bidding_strategy_type, campaign.bidding_strategy, "
            "campaign.target_spend.cpc_bid_ceiling_micros FROM campaign" + where,
        ),
        "Campaign was not found.",
    ).campaign
    state = {
        "campaigns": campaigns(api, cid, {edit.campaign_id}),
        "strategy": row.bidding_strategy_type.name,
        "portfolio": row.bidding_strategy,
        "ceiling": row.target_spend.cpc_bid_ceiling_micros,
    }
    if edit.strategy == "MANUAL_CPC":
        # Set all group defaults, preserving lower individual keyword overrides.
        for key, table in (("groups", "ad_group"), ("overrides", "ad_group_criterion")):
            predicate = " AND ad_group.status != 'REMOVED'"
            if key == "overrides":
                predicate += (
                    " AND ad_group_criterion.type = 'KEYWORD' AND ad_group_criterion.negative = FALSE"
                    " AND ad_group_criterion.status != 'REMOVED' AND ad_group_criterion.cpc_bid_micros > 0"
                )
            rows = api.rows(
                cid,
                f"SELECT {table}.resource_name, {table}.cpc_bid_micros FROM {table}"
                + where
                + predicate
                + " LIMIT 501",
            )
            if len(rows) > 500:
                raise WriteBlocked("Too many manual bids for one review.")
            state[key] = {
                getattr(r, table).resource_name: getattr(r, table).cpc_bid_micros
                for r in rows
            }
    if edit.mobile_adjustment_percent is not None:
        rows = api.rows(
            cid,
            "SELECT campaign_criterion.resource_name, campaign_criterion.bid_modifier "
            "FROM campaign_criterion"
            + where
            + " AND campaign_criterion.device.type = 'MOBILE' "
            "AND campaign_criterion.status != 'REMOVED'",
        )
        if len(rows) > 1:
            raise WriteBlocked("Multiple mobile campaign criteria found.")
        state["mobile_resource"] = (
            rows[0].campaign_criterion.resource_name if rows else None
        )
        state["mobile_modifier"] = (
            rows[0].campaign_criterion.bid_modifier
            if rows and "bid_modifier" in rows[0].campaign_criterion
            else 1.0
        )
        mods = api.rows(
            cid,
            "SELECT ad_group_bid_modifier.resource_name, ad_group_bid_modifier.bid_modifier "
            "FROM ad_group_bid_modifier"
            + where
            + " AND ad_group_bid_modifier.device.type = 'MOBILE' "
            "AND ad_group.status != 'REMOVED' AND ad_group_bid_modifier.bid_modifier_source = 'AD_GROUP' LIMIT 501",
        )
        if len(mods) > 500:
            raise WriteBlocked("Too many ad group device overrides for one review.")
        state["mobile_overrides"] = {
            r.ad_group_bid_modifier.resource_name: r.ad_group_bid_modifier.bid_modifier
            for r in mods
        }
    return state


def added_keyword_key(text, match_type):
    return " ".join(text.split()).casefold(), match_type


def read_add_keywords(api, cid, edit):
    where = (
        f" WHERE campaign.id = {edit.campaign_id} AND ad_group.id = {edit.ad_group_id}"
    )
    group_row = only(
        api.rows(
            cid,
            "SELECT ad_group.name, ad_group.resource_name, ad_group.status, ad_group.type, "
            "ad_group.cpc_bid_micros, campaign.bidding_strategy_type FROM ad_group"
            + where,
        ),
        "Select the existing ad group in the specified campaign.",
    )
    group = group_row.ad_group
    if (
        group.resource_name != f"customers/{cid}/adGroups/{edit.ad_group_id}"
        or group.type_.name != "SEARCH_STANDARD"
        or group.status.name not in ("ENABLED", "PAUSED")
    ):
        raise WriteBlocked("Select an enabled or paused standard Search ad group.")
    wanted = {added_keyword_key(item.text, item.match_type) for item in edit.keywords}
    rows = api.rows(
        cid,
        "SELECT ad_group_criterion.resource_name, ad_group_criterion.keyword.text, "
        "ad_group_criterion.keyword.match_type, ad_group_criterion.status "
        "FROM ad_group_criterion"
        + where
        + " AND ad_group_criterion.type = 'KEYWORD' AND ad_group_criterion.negative = FALSE "
        "AND ad_group_criterion.status IN ('ENABLED','PAUSED') LIMIT 5001",
    )
    if len(rows) > 5000:
        raise WriteBlocked(
            "The ad group is too large to confirm duplicates in one safe review."
        )
    matches = []
    for row in rows:
        item = row.ad_group_criterion
        if added_keyword_key(item.keyword.text, item.keyword.match_type.name) in wanted:
            matches.append(
                {
                    "resource": item.resource_name,
                    "status": item.status.name,
                    "text": item.keyword.text,
                    "match_type": item.keyword.match_type.name,
                }
            )
    return {
        "campaigns": campaigns(api, cid, {edit.campaign_id}),
        "group": {
            "resource": group.resource_name,
            "name": group.name,
            "status": group.status.name,
            "cpc_bid_micros": group.cpc_bid_micros,
            "strategy": group_row.campaign.bidding_strategy_type.name,
        },
        "keywords": sorted(matches, key=lambda item: item["resource"]),
    }


def new_keywords(edit, state):
    existing = {
        added_keyword_key(item["text"], item["match_type"])
        for item in state["keywords"]
    }
    return [
        item
        for item in edit.keywords
        if added_keyword_key(item.text, item.match_type) not in existing
    ]


def snapshot(api, change):
    edit, cid = change.search_edit, change.customer_id
    if isinstance(edit, NegativeListEdit):
        state = read_list(api, cid, edit)
        selected = edit.campaign_ids
    elif isinstance(edit, AddKeywordsEdit):
        selected = [edit.campaign_id]
        state = read_add_keywords(api, cid, edit)
    elif isinstance(edit, SearchPartnersEdit):
        selected = [edit.campaign_id]
        row = only(
            api.rows(
                cid,
                "SELECT campaign.network_settings.target_search_network FROM campaign "
                f"WHERE campaign.id = {edit.campaign_id}",
            ),
            "Campaign was not found.",
        )
        state = {
            "campaigns": campaigns(api, cid, selected),
            "search_partners": row.campaign.network_settings.target_search_network,
        }
    else:
        selected = [edit.campaign_id]
        state = (
            read_bidding(api, cid, edit)
            if isinstance(edit, BiddingEdit)
            else read_keyword(api, cid, edit)
        )
    for campaign_id in selected:
        c = state["campaigns"][campaign_id]
        if c["channel"] != "SEARCH" or c["status"] not in ("ENABLED", "PAUSED"):
            raise WriteBlocked("Select an enabled or paused Search campaign.")
    return state


def op(api, ops, kind):
    item = api.client.get_type("MutateOperation")
    ops.append(item)
    return getattr(item, kind + "_operation")


def update(api, ops, kind, ref, field, value):
    operation = op(api, ops, kind)
    operation.update.resource_name = ref
    setattr(operation.update, field, value)
    operation.update_mask.paths.append(field)


def list_ops(api, cid, edit, state, ops):
    ref = state["list_resource"]
    if ref and not edit.shared_set_id:
        raise WriteBlocked(
            "A list with this name exists. Preview again with its shared_set_id to reuse it."
        )
    if not ref:
        ref = f"customers/{cid}/sharedSets/-1"
        obj = op(api, ops, "shared_set").create
        obj.resource_name, obj.name, obj.type_ = (
            ref,
            edit.list_name,
            "NEGATIVE_KEYWORDS",
        )
    added = missing_terms(edit, state)
    if len(added) + len(state["terms"]) > 500:
        raise WriteBlocked("The resulting list exceeds the 500-term approval view.")
    for term in added:
        obj = op(api, ops, "shared_criterion").create
        obj.shared_set = ref
        obj.keyword.text, obj.keyword.match_type = term.text, term.match_type
    for target in sorted(set(edit.campaign_ids) - set(state["linked"])):
        obj = op(api, ops, "campaign_shared_set").create
        obj.campaign, obj.shared_set = f"customers/{cid}/campaigns/{target}", ref


def keyword_ops(api, cid, edit, state, ops):
    old = state["source"]
    if edit.keep_existing_criterion_id:
        dest = state["destination"]
        expected = f"customers/{cid}/adGroupCriteria/{edit.ad_group_id}~{edit.keep_existing_criterion_id}"
        if (
            not dest
            or dest["resource"] != expected
            or dest["resource"] == old["resource"]
            or dest["status"] != "ENABLED"
        ):
            raise WriteBlocked(
                "Select the enabled destination keyword with the requested text and match type in the same ad group."
            )
        if old["status"] == "ENABLED":
            update(api, ops, "ad_group_criterion", old["resource"], "status", "PAUSED")
        return
    if state["destination"]:
        raise WriteBlocked(
            "A keyword with the requested match type already exists in this group. Inspect its settings and use keep_existing_criterion_id to keep it and pause the original."
        )
    group = f"customers/{cid}/adGroups/{edit.ad_group_id}"
    obj = op(api, ops, "ad_group_criterion").create
    obj.resource_name = f"customers/{cid}/adGroupCriteria/{edit.ad_group_id}~-1"
    obj.ad_group, obj.status = group, old["status"]
    obj.keyword.text, obj.keyword.match_type = old["text"], edit.match_type
    if old["cpc"]:
        obj.cpc_bid_micros = old["cpc"]
    obj.final_urls.extend(old["urls"])
    obj.final_mobile_urls.extend(old["mobile_urls"])
    if old["template"]:
        obj.tracking_url_template = old["template"]
    if old["suffix"]:
        obj.final_url_suffix = old["suffix"]
    for key, value in old["parameters"].items():
        param = api.client.get_type("CustomParameter")
        param.key, param.value = key, value
        obj.url_custom_parameters.append(param)
    for label in old["labels"]:
        link = op(api, ops, "ad_group_criterion_label").create
        link.ad_group_criterion, link.label = obj.resource_name, label
    if old["status"] == "ENABLED":
        update(api, ops, "ad_group_criterion", old["resource"], "status", "PAUSED")


def bidding_ops(api, cid, edit, state, ops):
    campaign = f"customers/{cid}/campaigns/{edit.campaign_id}"
    manual = edit.strategy == "MANUAL_CPC"
    target = (
        ("MANUAL_CPC" if manual else "TARGET_SPEND")
        if edit.strategy
        else state["strategy"]
    )
    if edit.strategy and state["portfolio"]:
        raise WriteBlocked(
            "Select a standard campaign bidding strategy. Detaching a portfolio requires separate review."
        )
    if edit.strategy and (
        target != state["strategy"]
        or (not manual and edit.max_cpc_micros != state["ceiling"])
    ):
        operation = op(api, ops, "campaign")
        operation.update.resource_name = campaign
        if manual:
            operation.update.manual_cpc.enhanced_cpc_enabled = False
            path = "manual_cpc.enhanced_cpc_enabled"
        else:
            operation.update.target_spend.cpc_bid_ceiling_micros = edit.max_cpc_micros
            path = "target_spend.cpc_bid_ceiling_micros"
        operation.update_mask.paths.append(path)
    if manual:
        for ref, bid in sorted(state["groups"].items()):
            if bid != edit.max_cpc_micros:
                update(api, ops, "ad_group", ref, "cpc_bid_micros", edit.max_cpc_micros)
        for ref, bid in sorted(state["overrides"].items()):
            if bid > edit.max_cpc_micros:
                update(
                    api,
                    ops,
                    "ad_group_criterion",
                    ref,
                    "cpc_bid_micros",
                    edit.max_cpc_micros,
                )
    percent = edit.mobile_adjustment_percent
    if percent is None:
        return
    if target not in ("MANUAL_CPC", "TARGET_SPEND") and not (
        percent == -100 and target == "MAXIMIZE_CONVERSIONS"
    ):
        raise WriteBlocked(
            "This bidding strategy does not support the requested mobile adjustment."
        )
    modifier = (100 + percent) / 100
    if abs(modifier - state["mobile_modifier"]) < 1e-6:
        return
    if state["mobile_resource"]:
        update(
            api,
            ops,
            "campaign_criterion",
            state["mobile_resource"],
            "bid_modifier",
            modifier,
        )
    else:
        obj = op(api, ops, "campaign_criterion").create
        obj.campaign, obj.device.type_, obj.bid_modifier = campaign, "MOBILE", modifier


def operations(api, change, before):
    edit, state, ops = change.search_edit, before["search_state"], []
    if isinstance(edit, NegativeListEdit):
        list_ops(api, change.customer_id, edit, state, ops)
    elif isinstance(edit, BiddingEdit):
        bidding_ops(api, change.customer_id, edit, state, ops)
    elif isinstance(edit, AddKeywordsEdit):
        for keyword in new_keywords(edit, state):
            criterion = op(api, ops, "ad_group_criterion").create
            criterion.ad_group, criterion.status = (
                state["group"]["resource"],
                edit.status,
            )
            criterion.keyword.text = " ".join(keyword.text.split())
            criterion.keyword.match_type = keyword.match_type
    elif isinstance(edit, SearchPartnersEdit):
        if edit.include_search_partners != state["search_partners"]:
            operation = op(api, ops, "campaign")
            operation.update.resource_name = (
                f"customers/{change.customer_id}/campaigns/{edit.campaign_id}"
            )
            operation.update.network_settings.target_search_network = (
                edit.include_search_partners
            )
            operation.update_mask.paths.append("network_settings.target_search_network")
    else:
        keyword_ops(api, change.customer_id, edit, state, ops)
    if not ops:
        raise WriteBlocked("Already configured as requested. No change to approve.")
    return ops


def verify(change, before, actual):
    edit = change.search_edit
    old, new = before["search_state"], actual["search_state"]
    good = (
        new["campaigns"] == old["campaigns"] and before["account"] == actual["account"]
    )
    if isinstance(edit, NegativeListEdit):
        terms = {term_key(k) for k in old["terms"]} | {
            term_key(k.model_dump()) for k in edit.keywords
        }
        good &= bool(new["list_resource"]) and old["list_resource"] in (
            None,
            new["list_resource"],
        )
        good &= {term_key(k) for k in new["terms"]} == terms
        good &= set(new["linked"]) == set(old["linked"]) | set(edit.campaign_ids)
    elif isinstance(edit, BiddingEdit):
        expected_strategy = {
            "MANUAL_CPC": "MANUAL_CPC",
            "MAXIMIZE_CLICKS": "TARGET_SPEND",
        }.get(edit.strategy, old["strategy"])
        good &= (
            new["strategy"] == expected_strategy
            and new["portfolio"] == old["portfolio"]
        )
        if edit.strategy == "MAXIMIZE_CLICKS":
            good &= new["ceiling"] == edit.max_cpc_micros
        if edit.strategy == "MANUAL_CPC":
            good &= new["groups"] == dict.fromkeys(old["groups"], edit.max_cpc_micros)
            good &= new["overrides"] == {
                k: min(v, edit.max_cpc_micros) for k, v in old["overrides"].items()
            }
        if edit.mobile_adjustment_percent is not None:
            good &= (
                abs(
                    new["mobile_modifier"]
                    - (100 + edit.mobile_adjustment_percent) / 100
                )
                < 1e-6
            )
            good &= old["mobile_overrides"] == new["mobile_overrides"]
    elif isinstance(edit, SearchPartnersEdit):
        good &= new["search_partners"] == edit.include_search_partners
    elif isinstance(edit, AddKeywordsEdit):
        old_by_resource = {item["resource"]: item for item in old["keywords"]}
        new_by_resource = {item["resource"]: item for item in new["keywords"]}
        added = [
            item for ref, item in new_by_resource.items() if ref not in old_by_resource
        ]
        expected = {
            added_keyword_key(item.text, item.match_type)
            for item in new_keywords(edit, old)
        }
        prefix = f"customers/{change.customer_id}/adGroupCriteria/{edit.ad_group_id}~"
        good &= new["group"] == old["group"] and all(
            new_by_resource.get(ref) == item for ref, item in old_by_resource.items()
        )
        good &= all(
            item["status"] == edit.status and item["resource"].startswith(prefix)
            for item in added
        )
        good &= (
            len(added) == len(expected)
            and {added_keyword_key(item["text"], item["match_type"]) for item in added}
            == expected
        )
    elif edit.keep_existing_criterion_id:
        good &= new["source"] == {**old["source"], "status": "PAUSED"}
        good &= new["destination"] == old["destination"]
    else:
        source = old["source"]
        dest = new["destination"]
        good &= new["source"] == {**source, "status": "PAUSED"}
        good &= bool(
            dest
            and dest["resource"] != source["resource"]
            and dest
            == {**source, "resource": dest["resource"], "match_type": edit.match_type}
        )
    if not good:
        raise WriteBlocked(
            "Current state differs from the approved Search change. Inspect before retrying."
        )
    return actual


def review(change, before):
    state, edit = before["search_state"], change.search_edit
    currency = before["account"]["currency"]

    def money(amount):
        return f"{Decimal(amount) / 1_000_000:f} {currency}"

    rows = [{"field": "Google Ads-konto", "value": change.customer_id}]

    def add(label, content):
        rows.append({"field": label, "value": str(content)})

    for cid, campaign in sorted(state["campaigns"].items()):
        add("Berörd kampanj", f"{campaign['name']} ({cid}, {campaign['status']})")
    if isinstance(edit, NegativeListEdit):
        add(
            "Delad negativlista",
            f"{edit.list_name} ({edit.shared_set_id or 'ny lista'})",
        )
        for cid in sorted(set(edit.campaign_ids) - set(state["linked"])):
            add(
                "Ny koppling till listan", state["campaigns"][cid]["name"] + " · " + cid
            )
        for k in state["terms"]:
            add("Redan i listan", f"{k['text']} · {k['match_type']}")
        for k in missing_terms(edit, state):
            add("Lägg till för alla kopplade kampanjer", f"{k.text} · {k.match_type}")
    elif isinstance(edit, BiddingEdit):
        add("Nuvarande budstrategi", state["strategy"])
        if edit.strategy:
            add("Ny budstrategi", edit.strategy)
            add("Ny max-CPC före budjusteringar", money(edit.max_cpc_micros))
            if state["ceiling"]:
                add("Tidigare klicktak", money(state["ceiling"]))
        if edit.strategy == "MANUAL_CPC":
            for ref, bid in sorted({**state["groups"], **state["overrides"]}.items()):
                after = (
                    min(bid, edit.max_cpc_micros)
                    if ref in state["overrides"]
                    else edit.max_cpc_micros
                )
                if after != bid:
                    add(
                        "Max-CPC · " + ref.split("/")[-1],
                        f"{money(bid)} → {money(after)}",
                    )
        if edit.mobile_adjustment_percent is not None:
            add(
                "Mobilbud på kampanjnivå",
                f"{(state['mobile_modifier']-1)*100:.2f}% → {edit.mobile_adjustment_percent}%",
            )
            for ref, bid in sorted(state["mobile_overrides"].items()):
                add(
                    "Befintligt mobilundantag i annonsgrupp",
                    f"{ref.split('/')[-1]} · {(bid-1)*100:.2f}%",
                )
            if edit.mobile_adjustment_percent == -100:
                add("Konsekvens", "Mobiltrafik utesluts för kampanjen.")
    elif isinstance(edit, SearchPartnersEdit):
        labels = {True: "På", False: "Av"}
        add(
            "Googles sökpartners",
            f"{labels[state['search_partners']]} → {labels[edit.include_search_partners]}",
        )
    elif isinstance(edit, AddKeywordsEdit):
        group = state["group"]
        add("Annonsgrupp", f"{group['name']} · {edit.ad_group_id} · {group['status']}")
        add("Status för nya sökord", edit.status)
        add("Budstrategi", group["strategy"])
        if group["strategy"] == "MANUAL_CPC" and group["cpc_bid_micros"]:
            add("Annonsgruppens max-CPC", money(group["cpc_bid_micros"]))
        for item in state["keywords"]:
            add(
                "Befintligt sökord",
                f"{item['text']} · {item['match_type']} · {item['status']}",
            )
        for item in new_keywords(edit, state):
            add(
                "Lägg till sökord", f"{' '.join(item.text.split())} · {item.match_type}"
            )
    else:
        old = state["source"]
        add("Annonsgrupp", edit.ad_group_id)
        add("Sökord", f"{old['text']} · {old['match_type']} → {edit.match_type}")
        add("Befintligt sökord", f"{edit.criterion_id} · {old['status']} → PAUSED")
        if edit.keep_existing_criterion_id:
            dest = state["destination"]
            add(
                "Behåll befintligt sökord",
                f"{dest['text']} · {dest['match_type']} · {edit.keep_existing_criterion_id}",
            )
            add(
                "Bud för sökordet som behålls",
                money(dest["cpc"]) if dest["cpc"] else "Ärvs från annonsgruppen",
            )
        else:
            add(
                "Nytt sökord",
                f"{old['status']} · historiken ligger kvar på det tidigare sökordet.",
            )
    return {"changes": rows}


def render(plan):
    return (
        "<dl>"
        + "".join(
            f"<dt>{escape(row['field'])}</dt><dd>{escape(row['value'])}</dd>"
            for row in plan["review"]["changes"]
        )
        + "</dl>"
    )
