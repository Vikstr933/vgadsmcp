"""Original trademarks used to identify integrations inside Viks."""

from importlib.resources import files

PRODUCTS = {
    # https://www.snapchat.com/apple-touch-icon-yellow-192.png
    "snapchat": ("Snapchat Ads", "snapchat.png", "image/png"),
    "drive": ("Google Drive", "google-drive.png", "image/png"),
    # https://merchants.google.com/favicon.ico (32px original pixels saved as PNG)
    "merchant": ("Merchant Center", "google-merchant-center.png", "image/png"),
    "ga4": ("Google Analytics 4", "google-analytics.svg", "image/svg+xml"),
    # https://www.gstatic.com/search-console/scfe/favicon.png
    "gsc": ("Google Search Console", "google-search-console.png", "image/png"),
    # https://about.google/brand-resource-center/products-and-services/
    "google": ("Google Ads", "google-ads.webp", "image/webp"),
    # https://brand.linkedin.com/downloads — in-logo.zip, LI-In-Bug.png
    "linkedin": ("LinkedIn Ads", "linkedin-in.png", "image/png"),
    # https://play.google.com/store/apps/details?id=com.facebook.adsmanager
    "meta": ("Meta Ads", "meta-ads-manager.png", "image/png"),
    # https://www.gstatic.com/analytics-suite/header/suite/v2/ic_tag_manager.svg
    "gtm": ("Google Tag Manager", "google-tag-manager.svg", "image/svg+xml"),
}


def product_icon(key):
    _, filename, _ = PRODUCTS[key]
    if not filename:
        return ""
    return (
        f'<span class="product-icon"><img src="/icons/{filename}" '
        'width="32" height="32" alt=""></span>'
    )


def product_icon_assets():
    directory = files("ads_mcp").joinpath("brand_assets")
    return {
        f"/icons/{filename}": (
            directory.joinpath(filename).read_bytes(),
            media_type,
        )
        for _, filename, media_type in PRODUCTS.values()
        if filename
    }
