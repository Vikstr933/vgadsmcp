"""Input contracts for one Performance Max asset group."""

from typing import Literal

from pydantic import Field, model_validator

from ads_mcp.search_campaign_schema import (
    CampaignPackage,
    Description,
    Headline,
    ID,
    Name,
    ShortText,
    StrictModel,
    URL,
    printable,
)


class RetailCustomLabel(StrictModel):
    index: Literal[0, 1, 2, 3, 4]
    value: str = Field(min_length=1, max_length=100)


class PMaxMerchantFeed(StrictModel):
    merchant_id: str = Field(pattern=r"^[1-9][0-9]{0,18}$")
    feed_label: str = Field(pattern=r"^[A-Z0-9_-]{1,20}$")
    target_country: str = Field(
        pattern=r"^[A-Z]{2}$",
        description="Market for this inventory and the included campaign locations. The feed label is a separate setting.",
    )
    product_selection: Literal["all_feed_products", "custom_label"]
    custom_label: RetailCustomLabel | None = None

    @model_validator(mode="after")
    def valid_selection(self):
        if int(self.merchant_id) > 2**63 - 1:
            raise ValueError("Merchant ID exceeds the Google Ads int64 range.")
        if (self.product_selection == "custom_label") != (
            self.custom_label is not None
        ):
            raise ValueError(
                "Provide a custom label only when product_selection is custom_label."
            )
        if self.custom_label:
            printable(self.custom_label.value)
        return self


class PMaxCampaign(CampaignPackage):
    bidding: Literal["MAXIMIZE_CONVERSIONS", "MAXIMIZE_CONVERSION_VALUE"]
    asset_group_name: Name
    final_url: URL
    business_name: ShortText
    logo_asset_id: ID
    landscape_image_asset_ids: list[ID] = Field(min_length=1, max_length=20)
    square_image_asset_ids: list[ID] = Field(min_length=1, max_length=20)
    video_asset_ids: list[ID] = Field(default_factory=list, max_length=15)
    allow_auto_video: bool
    headlines: list[Headline] = Field(min_length=3, max_length=15)
    long_headlines: list[Description] = Field(min_length=1, max_length=5)
    descriptions: list[Description] = Field(min_length=2, max_length=5)
    merchant_feed: PMaxMerchantFeed | None = None

    @model_validator(mode="after")
    def bounded_assets(self):
        if self.merchant_feed and self.radius_targets:
            raise ValueError(
                "Retail PMax requires named locations in the selected market."
            )
        if not any(len(text) <= 15 for text in self.headlines):
            raise ValueError("Provide at least one headline of 15 characters or fewer.")
        if not self.video_asset_ids and not self.allow_auto_video:
            raise ValueError(
                "Select a YouTube video asset or explicitly accept Google-generated video."
            )
        for values in (
            self.headlines,
            self.long_headlines,
            self.descriptions,
            self.landscape_image_asset_ids,
            self.square_image_asset_ids,
            self.video_asset_ids,
        ):
            if len({v.strip().casefold() for v in values}) != len(values):
                raise ValueError("Duplicate assets within a role are not allowed.")
        return self


class RetailPMaxCampaign(PMaxCampaign):
    merchant_feed: PMaxMerchantFeed
