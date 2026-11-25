"""Matching a save's brand to a row of the Intelligence Database.

Pure logic, no Notion client. Order: Instagram handle, shop domain, then exact normalised name.
A name-only match to a row the user made is only proposed — a looser merge links the wrong brand.
"""

import re
import unicodedata
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlparse

_INSTAGRAM_PREFIX = re.compile(r"^(?:https?://)?(?:www\.)?instagram\.com/", re.IGNORECASE)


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
    kept = "".join(c for c in folded.lower() if c.isalnum() or c.isspace())
    return " ".join(kept.split()) or None


def _is_candidate(row: IdbRow) -> bool:
    return row.brand_type != ("Learning",)


def match_brand(
    name: str | None,
    handle: str | None,
    shop_url: str | None,
    rows: list[IdbRow],
    new_names: dict[str, str],
) -> Match:
    """`new_names` maps a normalised name to the temp key of a row this run will create; a
    second save of that brand gets `Match("new", key)` so both land on one row."""
    candidates = [row for row in rows if _is_candidate(row)]

    wanted_handle = normalise_handle(handle)
    if wanted_handle:
        for row in candidates:
            if normalise_handle(row.handle) == wanted_handle:
                return Match("row", row.page_id)

    wanted_domain = normalise_domain(shop_url)
    if wanted_domain:
        for row in candidates:
            if normalise_domain(row.domain) == wanted_domain:
                return Match("row", row.page_id)

    wanted_name = normalise_name(name)
    if wanted_name:
        for row in candidates:
            if row.isa_made and normalise_name(row.name) == wanted_name:
                return Match("row", row.page_id)
        if wanted_name in new_names:
            return Match("new", new_names[wanted_name])
        for row in candidates:
            if not row.isa_made and normalise_name(row.name) == wanted_name:
                return Match("possible", row.page_id)
    return Match("new", None)
