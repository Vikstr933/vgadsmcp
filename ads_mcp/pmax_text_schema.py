"""Typed replacements of existing advertiser PMax text links."""

from typing import Literal

from pydantic import Field, model_validator

from ads_mcp.search_campaign_schema import Description, ID, StrictModel


class PMaxTextReplacement(StrictModel):
    asset_id: ID
    field_type: Literal["HEADLINE", "LONG_HEADLINE", "DESCRIPTION"]
    text: Description

    @model_validator(mode="after")
    def headline_length(self):
        if self.field_type == "HEADLINE" and len(self.text) > 30:
            raise ValueError("A PMax headline can contain at most 30 characters.")
        return self


class PMaxTextEdit(StrictModel):
    campaign_id: ID
    asset_group_id: ID
    replacements: list[PMaxTextReplacement] = Field(min_length=1, max_length=25)

    @model_validator(mode="after")
    def unique_targets(self):
        if len({(item.asset_id, item.field_type) for item in self.replacements}) != len(
            self.replacements
        ):
            raise ValueError("Select each asset and field type at most once.")
        return self
