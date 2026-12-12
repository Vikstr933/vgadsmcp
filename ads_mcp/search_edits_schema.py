"""Inputs for approved changes to existing Search campaigns."""

from typing import Annotated, Literal

from pydantic import Field, model_validator

from ads_mcp.search_campaign_schema import ID, Micros, Name, SearchKeyword, StrictModel


class NegativeKeyword(SearchKeyword):
    match_type: Literal["BROAD", "PHRASE", "EXACT"]


class NegativeListEdit(StrictModel):
    campaign_ids: list[ID] = Field(min_length=1, max_length=30)
    list_name: Name
    shared_set_id: ID | None = Field(
        default=None, description="Existing list ID. Omit only for a new list."
    )
    keywords: list[NegativeKeyword] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def unique(self):
        if not self.keywords and not self.shared_set_id:
            raise ValueError(
                "Supply negative keywords for a new list, or select an existing list ID to attach."
            )
        if len(set(self.campaign_ids)) != len(self.campaign_ids):
            raise ValueError("Duplicate campaigns.")
        if len(
            {(k.text.strip().casefold(), k.match_type) for k in self.keywords}
        ) != len(self.keywords):
            raise ValueError("Duplicate negative keywords.")
        return self


class KeywordMatchEdit(StrictModel):
    campaign_id: ID
    ad_group_id: ID
    criterion_id: ID
    match_type: Literal["EXACT", "PHRASE", "BROAD"]
    keep_existing_criterion_id: ID | None = Field(
        default=None,
        description="To keep an existing enabled destination keyword, supply its verified ID. Only the original keyword will be paused.",
    )


class AddedKeyword(SearchKeyword):
    match_type: Literal["EXACT", "PHRASE", "BROAD"]


class AddKeywordsEdit(StrictModel):
    campaign_id: ID
    ad_group_id: ID
    keywords: list[AddedKeyword] = Field(min_length=1, max_length=50)
    status: Literal["ENABLED", "PAUSED"]

    @model_validator(mode="after")
    def unique(self):
        keys = {
            (" ".join(item.text.split()).casefold(), item.match_type)
            for item in self.keywords
        }
        if len(keys) != len(self.keywords):
            raise ValueError("Duplicate keyword and match-type pairs.")
        return self


class SearchPartnersEdit(StrictModel):
    campaign_id: ID
    include_search_partners: bool = Field(strict=True)


class BiddingEdit(StrictModel):
    campaign_id: ID
    strategy: Literal["MANUAL_CPC", "MAXIMIZE_CLICKS"] | None = None
    max_cpc_micros: Micros | None = None
    mobile_adjustment_percent: Annotated[int, Field(ge=-100, le=0)] | None = None

    @model_validator(mode="after")
    def valid(self):
        if (self.strategy is None) != (self.max_cpc_micros is None):
            raise ValueError("Supply both a strategy and its positive max CPC.")
        if self.strategy is None and self.mobile_adjustment_percent is None:
            raise ValueError("Choose a strategy or mobile adjustment.")
        if (
            self.mobile_adjustment_percent is not None
            and -100 < self.mobile_adjustment_percent < -90
        ):
            raise ValueError("Choose -100 to exclude, or -90 to 0 percent.")
        return self
