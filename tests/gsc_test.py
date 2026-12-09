from contextlib import nullcontext
from datetime import date
from unittest.mock import MagicMock, patch

import pytest
from fastmcp.exceptions import ToolError

from ads_mcp import google_grant, google_media
from ads_mcp.tools import gsc


def test_search_console_uses_member_read_grant_and_fixed_google_endpoints():
    session = MagicMock()
    session.request.return_value.status_code = 200
    session.request.return_value.json.return_value = {"rows": [{"clicks": 2}]}
    site = "sc-domain:example.com"
    day = date(2026, 12, 1)
    with (
        patch.object(gsc, "principal", return_value="verified-member"),
        patch.object(
            google_media, "google_session", return_value=nullcontext(session)
        ) as grant,
    ):
        result = gsc.search_analytics(
            site,
            day,
            day,
            ["query"],
            [gsc.SearchFilter(dimension="country", expression="SWE")],
            limit=1,
            start_row=7,
        )
        assert result["next_start_row"] == 8
        grant.assert_called_once_with("verified-member", google_grant.GSC_READ)
        assert session.request.call_args.args == (
            "POST",
            gsc.SITES + "/sc-domain%3Aexample.com/searchAnalytics/query",
        )
        body = session.request.call_args.kwargs
        assert body["allow_redirects"] is False
        assert body["json"]["dimensionFilterGroups"][0]["filters"] == [
            {"dimension": "country", "operator": "equals", "expression": "SWE"}
        ]
        gsc.inspect_url(site, "https://example.com/product")
        assert session.request.call_args.args == ("POST", gsc.INSPECTION)
        assert session.request.call_args.kwargs["json"]["siteUrl"] == site


def test_search_console_compare_validates_both_ranges_and_preserves_no_data():
    day = date(2026, 12, 1)
    second = date(2026, 12, 2)
    with patch.object(gsc, "request") as requests:
        with pytest.raises(ToolError, match="Slutdatum"):
            gsc.compare_periods("sc-domain:example.com", day, day, second, day)
        with pytest.raises(ToolError):
            gsc.list_sitemaps("http://user:pass@example.com/")
        requests.assert_not_called()
        requests.side_effect = [{"rows": [{"clicks": 8, "ctr": 0.1}]}, {}]
        result = gsc.compare_periods(
            "sc-domain:example.com", day, second, day, day
        )
        assert result["current"]["totals"]["clicks"] == 8
        assert result["previous"]["totals"] is None
        assert result["equal_length"] is False
        assert all(
            call.kwargs["json"]["dataState"] == "final"
            for call in requests.call_args_list
        )
