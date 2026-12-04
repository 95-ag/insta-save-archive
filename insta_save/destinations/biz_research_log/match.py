"""Matching a save's brand to a row of the Intelligence Database.

Pure logic, no Notion client. Order: Instagram handle, shop domain, then brand keys.
A brand's keys are its name, handle and shop-domain stem with case, accents, spaces and punctuation
removed, so whichever of them a model writes as the name, the save reaches the same row. A key-only
match to a row the user made is only proposed — a looser merge links the wrong brand. A host many
brands share (link-in-bio, chat, marketplace, short link) says nothing about which brand a link is.
"""

import re
import unicodedata
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlparse

_INSTAGRAM_PREFIX = re.compile(r"^(?:https?://)?(?:www\.)?instagram\.com/", re.IGNORECASE)
_GENERIC_SUBDOMAINS = {"shop", "store", "m"}
# Matched by suffix, so `api.whatsapp.com` is shared too. Builders that give each shop its own
# subdomain (`*.myshopify.com`, `*.wixsite.com`, `*.carrd.co`, `*.blogspot.com`) stay out: there
# the subdomain is the brand.
SHARED_HOSTS = frozenset(
    {
        "linktr.ee", "linkin.bio", "beacons.ai", "bio.link", "lnk.bio", "taplink.cc",
        "campsite.bio", "milkshake.app", "superprofile.bio", "topmate.io", "cosmofeed.com",
        "wa.me", "whatsapp.com", "t.me", "telegram.me",
        "bit.ly", "tinyurl.com", "rb.gy", "cutt.ly", "amzn.to", "amzn.in",
        "instamojo.com", "razorpay.me", "razorpay.com", "rzp.io", "mydukaan.io", "dukaan.app",
        "shop.app", "checkout.shopify.com",
        "etsy.com", "amazon.in", "amazon.com", "flipkart.com", "meesho.com", "myntra.com",
        "ajio.com", "nykaa.com", "nykaafashion.com",
        "facebook.com", "fb.com", "youtube.com", "youtu.be", "docs.google.com", "forms.gle",
        "sites.google.com",
    }
)  # fmt: skip


@dataclass(frozen=True)
class IdbRow:
    page_id: str
    name: str | None
    handle: str | None
    domain: str | None
    brand_type: tuple[str, ...]
    research_status: str | None
    filled: frozenset[str]
    isa_made: bool
    body_links: frozenset[str]


@dataclass(frozen=True)
class Match:
    kind: Literal["row", "new", "possible"]
    page_id: str | None


def normalise_handle(url_or_handle: str | None) -> str | None:
    if not url_or_handle:
        return None
    text = _INSTAGRAM_PREFIX.sub("", url_or_handle.strip()).lstrip("@")
    handle = re.split(r"[/?#]", text, maxsplit=1)[0].lower()
    return handle or None


def normalise_domain(url: str | None) -> str | None:
    if not url or not url.strip():
        return None
    text = url.strip()
    host = urlparse(text if "//" in text else f"//{text}").hostname
    if not host:
        return None
    host = host.lower().removeprefix("www.")
    if host == "instagram.com" or host.endswith(".instagram.com"):
        return None
    return host


def normalise_name(name: str | None) -> str | None:
    if not name:
        return None
    folded = "".join(c for c in unicodedata.normalize("NFKD", name) if not unicodedata.combining(c))
    return "".join(c for c in folded.lower() if c.isalnum()) or None


def _is_shared_host(host: str) -> bool:
    return any(host == shared or host.endswith("." + shared) for shared in SHARED_HOSTS)


def _own_domain(url: str | None) -> str | None:
    host = normalise_domain(url)
    return None if host is None or _is_shared_host(host) else host


def _domain_stem(url: str | None) -> str | None:
    host = _own_domain(url)
    if not host:
        return None
    labels = host.split(".")
    if len(labels) > 2 and labels[0] in _GENERIC_SUBDOMAINS:
        labels = labels[1:]
    return normalise_name(labels[0])


def brand_keys(name: str | None, handle: str | None, shop_url: str | None) -> set[str]:
    keys = {normalise_name(name), normalise_name(normalise_handle(handle)), _domain_stem(shop_url)}
    return {key for key in keys if key}


def _row_keys(row: IdbRow) -> set[str]:
    return brand_keys(row.name, row.handle, row.domain)


def _is_candidate(row: IdbRow, lesson_value: str | None) -> bool:
    return lesson_value is None or row.brand_type != (lesson_value,)


def match_brand(
    name: str | None,
    handle: str | None,
    shop_url: str | None,
    rows: list[IdbRow],
    new_names: dict[str, str],
    lesson_value: str | None = None,
) -> Match:
    """`new_names` maps each brand key to the temp key of a row this run will create; a
    second save of that brand gets `Match("new", key)` so both land on one row. A row whose type
    is only `lesson_value` is a lesson, never a brand."""
    candidates = [row for row in rows if _is_candidate(row, lesson_value)]

    wanted_handle = normalise_handle(handle)
    if wanted_handle:
        for row in candidates:
            if normalise_handle(row.handle) == wanted_handle:
                return Match("row", row.page_id)

    wanted_domain = _own_domain(shop_url)
    if wanted_domain:
        for row in candidates:
            if normalise_domain(row.domain) == wanted_domain:
                return Match("row", row.page_id)

    wanted_keys = brand_keys(name, handle, shop_url)
    if wanted_keys:
        for row in candidates:
            if row.isa_made and wanted_keys & _row_keys(row):
                return Match("row", row.page_id)
        for key in sorted(wanted_keys):
            if key in new_names:
                return Match("new", new_names[key])
        for row in candidates:
            if not row.isa_made and wanted_keys & _row_keys(row):
                return Match("possible", row.page_id)
    return Match("new", None)
