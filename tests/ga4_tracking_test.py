"""Check the read-only GA4 tracking and funnel request shapes."""

import asyncio
from unittest.mock import patch

from fastmcp import Client

from ads_mcp.tools import ga4


def test_funnel_and_tracking_configuration_are_exposed_as_read_tools():
    async def verify():
        with patch.object(ga4, "request", return_value={}) as request:
            async with Client(ga4.ga4_mcp) as client:
                await client.call_tool(
                    "list_tracking_config",
                    {"property_id": "123", "kind": "data_streams", "page_token": "next"},
                )
                assert request.call_args.args == (
                    "GET", f"{ga4.ADMIN}/properties/123/dataStreams"
                )
                assert request.call_args.kwargs["params"]["pageToken"] == "next"
                await client.call_tool(
                    "list_tracking_config",
                    {"property_id": "123", "kind": "key_events"},
                )
                assert request.call_args.args == (
                    "GET", f"{ga4.ADMIN}/properties/123/keyEvents"
                )
                await client.call_tool(
                    "run_event_funnel",
                    {
                        "property_id": "123",
                        "start_date": "2026-12-01",
                        "end_date": "2026-12-14",
                        "steps": ["view_item", "add_to_cart", "purchase"],
                    },
                )
                assert request.call_args.args == (
                    "POST", f"{ga4.FUNNEL}/123:runFunnelReport"
                )
                funnel = request.call_args.kwargs["json"]["funnel"]
                assert funnel["isOpenFunnel"] is False
                assert [
                    step["filterExpression"]["funnelEventFilter"]["eventName"]
                    for step in funnel["steps"]
                ] == ["view_item", "add_to_cart", "purchase"]
                tools = {item.name: item for item in await client.list_tools()}
                assert tools["run_event_funnel"].annotations.read_only_hint
                assert tools["list_tracking_config"].annotations.read_only_hint

    asyncio.run(verify())
