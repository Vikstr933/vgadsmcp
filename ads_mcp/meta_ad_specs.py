"""Typed inputs for the Meta Ads operations that Viks can review and apply."""

from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from ads_mcp.meta_images import ACCOUNT_ID, HASH, PLAN_ID

MetaId = Annotated[str, Field(pattern=f"^{ACCOUNT_ID}$")]
ImageHash = Annotated[str, Field(pattern=f"^{HASH}$")]
Name = Annotated[str, Field(min_length=1, max_length=100)]
Text = Annotated[str, Field(min_length=1, max_length=2048)]
Country = Annotated[str, Field(pattern=r"^[A-Z]{2}$")]
Age = Annotated[int, Field(ge=18, le=65)]
Index = Annotated[int, Field(ge=1, le=50)]
IdList = Annotated[list[MetaId], Field(max_length=30)]
Objective = Literal[
    "OUTCOME_TRAFFIC", "OUTCOME_SALES", "OUTCOME_LEADS", "OUTCOME_AWARENESS"
]
SpecialCategory = Literal[
    "HOUSING",
    "EMPLOYMENT",
    "CREDIT",
    "FINANCIAL_PRODUCTS_SERVICES",
    "ISSUES_ELECTIONS_POLITICS",
    "ONLINE_GAMBLING_AND_GAMING",
]
AssetKind = Literal["pages", "images", "pixels", "audiences", "creatives"]
Action = Literal[
    "SHOP_NOW",
    "LEARN_MORE",
    "SIGN_UP",
    "CONTACT_US",
    "BOOK_TRAVEL",
    "GET_OFFER",
    "BUY_NOW",
]


class Spec(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Destination(Spec):
    url: Annotated[str, Field(max_length=2000)]

    @field_validator("url")
    @classmethod
    def https_url(cls, value):
        parsed = urlsplit(value)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username is not None
            or any(char.isspace() for char in value)
            or "\\" in value
        ):
            raise ValueError(
                "Use a complete HTTPS landing-page URL without credentials."
            )
        return value


class Budget(Spec):
    amount: Annotated[str, Field(pattern=r"^[0-9]{1,12}(?:\.[0-9]{1,2})?$")]
    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
    period: Literal["daily", "lifetime"] = "daily"


class Disclosure(Spec):
    payer: Annotated[str, Field(min_length=1, max_length=512)]
    beneficiary: Annotated[str, Field(min_length=1, max_length=512)]


class Campaign(Spec):
    name: Name
    objective: Objective
    special_ad_categories: Annotated[list[SpecialCategory], Field(max_length=6)]
    special_ad_category_countries: Annotated[
        list[Country], Field(max_length=30)
    ] = Field(default_factory=list)
    budget: Budget | None = None


AudienceFlag = Annotated[int, Field(strict=True, ge=0, le=1)]


class AudienceAutomation(Spec):
    """0 for original audience, 1 for Advantage+ (Meta may expand suggestions)."""

    advantage_audience: AudienceFlag


class AudienceExpansion(Spec):
    """Explicit expansion settings. 0 disables, 1 allows expansion."""

    custom_audience: AudienceFlag | None = None
    lookalike: AudienceFlag | None = None

    @model_validator(mode="after")
    def at_least_one(self):
        if self.custom_audience is None and self.lookalike is None:
            raise ValueError("Choose at least one audience expansion setting.")
        return self


class TargetCity(Spec):
    """Use a verified Meta city key. An optional radius requires its unit."""

    key: MetaId
    radius: Annotated[int, Field(strict=True, ge=1)] | None = None
    distance_unit: Literal["kilometer", "mile"] | None = None

    @model_validator(mode="after")
    def paired_radius(self):
        if (self.radius is None) != (self.distance_unit is None):
            raise ValueError("Provide radius and distance_unit together.")
        return self


CityList = Annotated[list[TargetCity], Field(max_length=50)]
CountryList = Annotated[list[Country], Field(max_length=50)]


class Targeting(Spec):
    """Included areas are additive. Use countries=[] with cities for city-only targeting."""

    countries: CountryList | None = None
    cities: CityList | None = None
    excluded_countries: CountryList | None = None
    excluded_cities: CityList | None = None
    targeting_automation: AudienceAutomation | None = None
    targeting_relaxation_types: AudienceExpansion | None = None
    age_min: Age | None = None
    age_max: Age | None = None
    genders: Annotated[list[Literal[1, 2]], Field(max_length=2)] | None = None
    custom_audience_ids: IdList | None = None
    excluded_custom_audience_ids: IdList | None = None
    interest_ids: IdList | None = Field(
        default=None, description="One OR group of Meta interests. [] removes it."
    )


class Placements(Spec):
    mode: Literal["automatic", "manual"]
    facebook: Annotated[
        list[
            Literal[
                "feed",
                "story",
                "facebook_reels",
                "marketplace",
                "video_feeds",
                "right_hand_column",
                "search",
            ]
        ],
        Field(max_length=12),
    ] = Field(default_factory=list)
    instagram: Annotated[
        list[
            Literal[
                "stream",
                "story",
                "reels",
                "explore",
                "explore_home",
                "profile_feed",
                "ig_search",
            ]
        ],
        Field(max_length=12),
    ] = Field(default_factory=list)
    messenger: Annotated[
        list[Literal["story", "messenger_home"]], Field(max_length=12)
    ] = Field(default_factory=list)
    audience_network: Annotated[
        list[Literal["classic", "rewarded_video"]], Field(max_length=12)
    ] = Field(default_factory=list)
    threads: Annotated[list[Literal["threads_feed"]], Field(max_length=1)] = (
        Field(default_factory=list)
    )

    @model_validator(mode="after")
    def placement_choices(self):
        has_platforms = any(self.model_dump(exclude={"mode"}).values())
        if has_platforms != (self.mode == "manual"):
            raise ValueError(
                "Provide specific positions for manual placements only."
            )
        return self


class AdSet(Spec):
    name: Name
    campaign_id: MetaId
    optimization_goal: Literal[
        "LINK_CLICKS",
        "LANDING_PAGE_VIEWS",
        "OFFSITE_CONVERSIONS",
        "REACH",
        "IMPRESSIONS",
    ]
    budget: Budget | None = None
    targeting: Targeting
    placements: Placements
    start_time: AwareDatetime | None = None
    end_time: AwareDatetime | None = None
    payer: Annotated[str, Field(min_length=1, max_length=512)] | None = None
    beneficiary: Annotated[str, Field(min_length=1, max_length=512)] | None = (
        None
    )
    pixel_id: MetaId | None = None
    conversion_event: (
        Literal[
            "PURCHASE",
            "ADD_TO_CART",
            "INITIATED_CHECKOUT",
            "CONTENT_VIEW",
            "LEAD",
            "COMPLETE_REGISTRATION",
            "CONTACT",
        ]
        | None
    ) = None

    @model_validator(mode="after")
    def disclosure_pair(self):
        if (self.payer is None) != (self.beneficiary is None):
            raise ValueError(
                "Provide both payer and beneficiary or use the account defaults."
            )
        return self


class CarouselCard(Destination):
    image_hash: ImageHash
    headline: Text
    description: Text | None = None


class UploadedVideo(Spec):
    video_id: MetaId
    upload_plan_id: Annotated[str, Field(pattern=f"^{PLAN_ID}$")]
    thumbnail_image_hash: ImageHash


class WebsiteCreative(Destination):
    page_id: MetaId
    instagram_user_id: MetaId | None = None
    primary_text: Text
    headline: Text | None = None
    description: Text | None = None
    call_to_action: Action
    image_hash: ImageHash | None = None
    portrait_image_hash: ImageHash | None = None
    carousel_cards: (
        Annotated[list[CarouselCard], Field(min_length=2, max_length=10)] | None
    ) = None
    video: UploadedVideo | None = None
    url_tags: Annotated[str, Field(min_length=1, max_length=1024)] | None = None

    @model_validator(mode="after")
    def media_choice(self):
        if (
            sum(
                item is not None
                for item in (self.image_hash, self.carousel_cards, self.video)
            )
            != 1
        ):
            raise ValueError(
                "Supply a single image, 2–10 carousel cards, or one verified video."
            )
        if self.portrait_image_hash and (
            not self.image_hash or self.portrait_image_hash == self.image_hash
        ):
            raise ValueError(
                "Placement variants require distinct square and portrait image hashes."
            )
        return self


class Ad(Spec):
    name: Name
    ad_set_id: MetaId
    creative_id: MetaId | None = None
    website_creative: WebsiteCreative | None = None
    website_pixel_id: MetaId | None = None

    @model_validator(mode="after")
    def creative_choice(self):
        if (self.creative_id is None) == (self.website_creative is None):
            raise ValueError(
                "Supply one existing creative ID or a new website creative."
            )
        return self


class CardEdit(Spec):
    position: Annotated[int, Field(ge=1, le=10)]
    headline: Text | None = None
    description: Text | None = None
    image_hash: ImageHash | None = None


class VariantEdit(Spec):
    position: Index
    asset_type: Literal["primary_text", "headline", "description", "image"]
    value: Text


class CreativeEdit(Spec):
    primary_text: Text | None = None
    headline: Text | None = None
    description: Text | None = None
    image_hash: ImageHash | None = None
    carousel_cards: Annotated[list[CardEdit], Field(max_length=10)] = Field(
        default_factory=list
    )
    variants: Annotated[list[VariantEdit], Field(max_length=25)] = Field(
        default_factory=list
    )
