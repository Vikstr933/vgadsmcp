"""LinkedIn image ads and drafts referencing published company videos."""

import re
from io import BytesIO
from typing import Literal
from urllib.parse import quote, urlsplit

import httpx
from PIL import Image
from pydantic import BaseModel, ConfigDict, Field, field_validator

from ads_mcp.linkedin_client import LinkedInRejected, next_offset
from ads_mcp.write_policy import WriteBlocked

IMAGE_PATTERN = r"^urn:li:image:[A-Za-z0-9_-]{1,200}$"
POST_PATTERN = r"^urn:li:(?:share|ugcPost):[1-9][0-9]{0,19}$"
VIDEO_PATTERN = r"^urn:li:video:[A-Za-z0-9_-]{1,200}$"
MAX_BYTES = 5 * 1024 * 1024


def validate_image(data):
    if not 0 < len(data) <= MAX_BYTES:
        raise WriteBlocked("Bilden får vara högst 5 MiB.")
    try:
        with Image.open(BytesIO(data), formats=["PNG", "JPEG"]) as image:
            if (
                image.width * image.height > 16_000_000
                or getattr(image, "n_frames", 1) != 1
            ):
                raise ValueError()
            image.verify()
        with Image.open(BytesIO(data)) as image:
            image.load()
    except (ValueError, OSError, SyntaxError, Image.DecompressionBombError):
        raise WriteBlocked(
            "Välj en giltig stillbild i JPG eller PNG på högst 16 megapixel."
        ) from None


def campaign_org(campaign):
    org = campaign.get("associatedEntity", "")
    if (
        not re.fullmatch(r"urn:li:organization:[1-9][0-9]{0,19}", org)
        or campaign.get("format") != "STANDARD_UPDATE"
        or campaign.get("objectiveType")
        not in ("WEBSITE_VISIT", "WEBSITE_CONVERSION")
        or campaign.get("status") != "PAUSED"
    ):
        raise WriteBlocked(
            "Välj en pausad LinkedIn-kampanj för webbplatsbesök eller webbplatskonverteringar med formatet STANDARD_UPDATE och en kopplad sida."
        )
    return org


class ImageAd(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True, str_strip_whitespace=True
    )
    image: str = Field(pattern=IMAGE_PATTERN)
    name: str = Field(min_length=1, max_length=150)
    commentary: str = Field(min_length=1, max_length=600)
    headline: str = Field(min_length=1, max_length=200)
    landing_page: str = Field(max_length=2000)
    call_to_action: Literal["LEARN_MORE", "REGISTER", "SIGN_UP", "DOWNLOAD"]

    @field_validator("landing_page")
    @classmethod
    def https_destination(cls, value):
        url = urlsplit(value)
        if (
            url.scheme != "https"
            or not url.hostname
            or url.username is not None
            or any(c.isspace() for c in value)
        ):
            raise ValueError("Use a public HTTPS landing page.")
        return value

    def payload(self, campaign, marker):
        post = {
            "author": campaign_org(campaign),
            "adContext": {
                "dscAdAccount": campaign["account"],
                "dscStatus": "ACTIVE",
            },
            "visibility": "PUBLIC",
            "lifecycleState": "PUBLISHED",
            "commentary": self.commentary,
            "contentLandingPage": self.landing_page,
            "contentCallToActionLabel": self.call_to_action,
            "content": {"media": {"title": self.headline, "id": self.image}},
        }
        return {
            "name": f"{self.name} [viks-{marker}]",
            "intendedStatus": "PAUSED",
            "campaign": f"urn:li:sponsoredCampaign:{campaign['id']}",
            "inlineContent": {"post": post},
        }


def video_post_summary(post, organization):
    media = (post.get("content") or {}).get("media") or {}
    if (
        post.get("author") != organization
        or post.get("lifecycleState") != "PUBLISHED"
        or post.get("visibility") != "PUBLIC"
        or (post.get("distribution") or {}).get("feedDistribution")
        != "MAIN_FEED"
        or (post.get("adContext") or {}).get("dscAdAccount")
        or not re.fullmatch(POST_PATTERN, post.get("id") or "")
        or not re.fullmatch(VIDEO_PATTERN, media.get("id") or "")
    ):
        return None
    return {
        "post_urn": post["id"],
        "post_url": f"https://www.linkedin.com/feed/update/{post['id']}/",
        "author": organization,
        "video": media["id"],
        "commentary": post.get("commentary") or "",
        "title": media.get("title"),
        "published_at": post.get("publishedAt"),
        "last_modified_at": post.get("lastModifiedAt"),
    }


def read_company_posts(api, path, **kwargs):
    try:
        return api.request("GET", path, **kwargs)[0]
    except LinkedInRejected as exc:
        if exc.status_code == 403:
            raise WriteBlocked(
                "LinkedIn nekar läsning av sidans inlägg. Kontrollera sidrollen och anslut med linkedin_connect(read_company_posts=true)."
            ) from None
        raise


def company_video_posts(api, organization_id, start, count):
    org = f"urn:li:organization:{organization_id}"
    page = read_company_posts(
        api,
        "posts",
        params={"q": "author", "author": org, "start": start, "count": count},
        finder=True,
    )
    return {
        "organization": org,
        "posts": [
            video
            for row in page.get("elements", [])
            if (video := video_post_summary(row, org))
        ],
        "next_start": next_offset(page),
    }


class ExistingVideoAd(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True, str_strip_whitespace=True
    )
    post_urn: str = Field(pattern=POST_PATTERN)
    name: str = Field(min_length=1, max_length=150)

    def snapshot(self, api, campaign):
        org = campaign.get("associatedEntity") or ""
        if (
            not re.fullmatch(r"urn:li:organization:[1-9][0-9]{0,19}", org)
            or campaign.get("type") != "SPONSORED_UPDATES"
            or campaign.get("format") != "SINGLE_VIDEO"
            or campaign.get("status") not in {"ACTIVE", "PAUSED", "DRAFT"}
            or campaign.get("objectiveType") == "LEAD_GENERATION"
        ):
            raise WriteBlocked(
                "Välj en videokampanj (SINGLE_VIDEO) med rätt företagssida och ett mål utan leadformulär."
            )
        post = read_company_posts(api, "posts/" + quote(self.post_urn, safe=""))
        match = video_post_summary(post, org)
        if not match or match["post_urn"] != self.post_urn:
            raise WriteBlocked(
                "LinkedIn bekräftade inte ett publicerat organiskt videoinlägg från kampanjens företagssida."
            )
        return match

    def payload(self, campaign, marker):
        return {
            "name": f"{self.name} [viks-{marker}]",
            "intendedStatus": "DRAFT",
            "campaign": f"urn:li:sponsoredCampaign:{campaign['id']}",
            "content": {"reference": self.post_urn},
        }


def upload(api, account, org, data):
    value = api.request(
        "POST",
        "images",
        params={"action": "initializeUpload"},
        body={
            "initializeUploadRequest": {
                "owner": org,
                "mediaLibraryMetadata": {
                    "associatedAccount": f"urn:li:sponsoredAccount:{account}",
                    "assetName": "Viks Annonsverktyg",
                },
            }
        },
    )[0]["value"]
    urn, url = value["image"], value["uploadUrl"]
    parsed = urlsplit(url)
    if (
        not re.fullmatch(IMAGE_PATTERN, urn)
        or parsed.scheme != "https"
        or parsed.netloc != "www.linkedin.com"
        or not parsed.path.startswith("/dms-uploads/")
    ):
        raise WriteBlocked(
            "LinkedIn returnerade en oväntad uppladdningsadress."
        )
    response = httpx.put(
        url,
        content=data,
        headers={
            "Authorization": "Bearer " + api.token,
            "Content-Type": "application/octet-stream",
        },
        timeout=30,
        follow_redirects=False,
    )
    if not 200 <= response.status_code < 300:
        raise WriteBlocked("LinkedIn kunde inte bekräfta bilduppladdningen.")
    return urn


def image_status(api, image, organization):
    if not re.fullmatch(IMAGE_PATTERN, image):
        raise WriteBlocked("Invalid LinkedIn image ID.")
    data = api.request("GET", "images/" + quote(image, safe=""))[0]
    if data.get("id") != image or data.get("owner") != organization:
        raise WriteBlocked("LinkedIn image belongs to a different Page.")
    return data.get("status")


def verify_creative(api, account, proposed, receipt):
    base = f"adAccounts/{account}/creatives"
    urn = (receipt or {}).get("creative_id")
    if not urn:
        params = {
            "q": "criteria",
            "campaigns": [proposed["campaign"]],
            "pageSize": 100,
        }
        matches = []
        for _ in range(50):
            page = api.request("GET", base, params=params, finder=True)[0]
            matches.extend(
                row["id"]
                for row in page.get("elements", [])
                if row.get("name") == proposed["name"]
            )
            if not (token := page.get("metadata", {}).get("nextPageToken")):
                break
            params["pageToken"] = token
        else:
            raise WriteBlocked("Creative search incomplete.")
        if len(matches) != 1:
            raise WriteBlocked(
                "Could not identify one matching creative. No write retried."
            )
        urn = matches[0]
    if not re.fullmatch(r"urn:li:sponsoredCreative:[1-9][0-9]{0,19}", urn):
        raise WriteBlocked("Invalid LinkedIn creative receipt.")
    data = api.request("GET", base + "/" + quote(urn, safe=""))[0]
    expected_post = proposed.get("content", {}).get("reference")
    content = data.get("content") or {}
    actual_post = content.get("reference") or (
        content.get("videoAd") or {}
    ).get("reference")
    if (
        data.get("account") != f"urn:li:sponsoredAccount:{account}"
        or data.get("id") != urn
        or any(
            data.get(key) != proposed[key]
            for key in ("campaign", "intendedStatus", "name")
        )
        or data.get("isServing") is True
        or (expected_post is not None and actual_post != expected_post)
    ):
        raise WriteBlocked("Could not verify the approved LinkedIn creative.")
    return {
        "creative_id": urn,
        "status": data["intendedStatus"],
        "campaign": data["campaign"],
    }
