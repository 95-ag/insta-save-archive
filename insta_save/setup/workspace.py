"""Build the parent page's sections and full-page databases for `isa build-notion`."""

import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from dotenv import dotenv_values
from notion_client.errors import APIResponseError

from insta_save.setup.files import env_value_is_set, fill_env_values
from insta_save.setup.help import HELP_PAGE_TITLE

INTRO_TEXT = (
    "Insta-Save Archive turns your saved Instagram posts into a searchable Notion database. "
    "The sections below hold the databases it fills; the Help page says how to run it."
)

_NOTION_HOSTS = {"notion.so", "www.notion.so", "notion.com", "www.notion.com", "notion.site"}
PAGE_LINK_HELP = (
    "a Notion page link looks like https://app.notion.com/p/My-Page-<32 letters and numbers>; "
    "in Notion, open the page's Share menu (or its ••• menu) and choose Copy link"
)
_BARE_ID = re.compile(r"[0-9a-fA-F]{32}|[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
_PATH_ID = re.compile(r"(?:^|[-/])([0-9a-fA-F]{32})$")


@dataclass(frozen=True)
class DatabaseSpec:
    env_key: str
    title: str


@dataclass(frozen=True)
class Section:
    key: str
    heading: str
    tier_label: str
    line: str
    databases: tuple[DatabaseSpec, ...]


ARCHIVE_SECTION = Section(
    key="archive",
    heading="Archive",
    tier_label="(Tier 1)",
    line="One row per saved Instagram post, with what was read from it.",
    databases=(DatabaseSpec("NOTION_DATABASE_ID", "Insta Saves"),),
)


def parse_page_id(link_or_id: str) -> str:
    text = link_or_id.strip()
    if _BARE_ID.fullmatch(text):
        return text.replace("-", "").lower()
    parsed = urlparse(text)
    host = (parsed.hostname or "").lower()
    if parsed.scheme in ("http", "https") and (
        host in _NOTION_HOSTS or host.endswith((".notion.site", ".notion.so", ".notion.com"))
    ):
        match = _PATH_ID.search(parsed.path.rstrip("/"))
        if match:
            return match.group(1).lower()
    raise ValueError(f"that is not a Notion page link or id — {PAGE_LINK_HELP}")


def _rich_text(text: str) -> list[dict]:
    return [{"type": "text", "text": {"content": text}}]


def _block(kind: str, text: str) -> dict:
    return {"object": "block", "type": kind, kind: {"rich_text": _rich_text(text)}}


def _children(client, block_id: str) -> list[dict]:
    blocks: list[dict] = []
    cursor = None
    while True:
        kwargs = {"block_id": block_id, "page_size": 100}
        if cursor:
            kwargs["start_cursor"] = cursor
        response = client.blocks.children.list(**kwargs)
        blocks += response["results"]
        if not response.get("has_more"):
            return blocks
        cursor = response["next_cursor"]


def _plain(block: dict) -> str:
    return "".join(part.get("plain_text", "") for part in block["heading_1"]["rich_text"])


def _is_not_found(error: APIResponseError) -> bool:
    return error.code in ("object_not_found", "restricted_resource")


def _raise_if_token_refused(error: APIResponseError) -> None:
    if error.code == "unauthorized":
        raise RuntimeError("Notion refused the token; check NOTION_TOKEN in .env") from error


def _in_trash(response: dict) -> bool:
    return bool(response.get("in_trash") or response.get("archived"))


def _check_readable(client, env_key: str, database_id: str) -> None:
    try:
        database = client.databases.retrieve(database_id=database_id)
    except APIResponseError as error:
        _raise_if_token_refused(error)
        if not _is_not_found(error):
            raise
        raise RuntimeError(
            f"{env_key} is set but Notion cannot read that database; "
            "check it is shared with the integration"
        ) from error
    if _in_trash(database):
        raise RuntimeError(
            f"{env_key} is set but that database is in the Notion trash — restore it, "
            "or empty the line in .env"
        )


def _page_title(page: dict) -> str:
    for prop in page.get("properties", {}).values():
        if prop.get("type") == "title":
            return "".join(part.get("plain_text", "") for part in prop["title"]) or "Untitled"
    return "Untitled"


def plan_workspace(client, parent_id: str, sections: list[Section], env_path: Path) -> dict:
    """What is missing under the parent: the intro, section headings, and databases without an id.

    Also carries the parent page's title, for the plan tree."""
    try:
        parent = client.pages.retrieve(page_id=parent_id)
    except APIResponseError as error:
        _raise_if_token_refused(error)
        if not _is_not_found(error):
            raise
        raise RuntimeError(
            "Notion cannot read that page; connect the integration to this page "
            "(page menu, Connections) and run isa build-notion again"
        ) from error
    if _in_trash(parent):
        raise RuntimeError(
            "that Notion page is in the trash — restore the page or pass another --page"
        )

    blocks = _children(client, parent_id)
    has_help = any(
        block["type"] == "child_page" and block["child_page"]["title"] == HELP_PAGE_TITLE
        for block in blocks
    )
    headings = {_plain(block) for block in blocks if block["type"] == "heading_1"}
    env = dotenv_values(env_path) if env_path.exists() else {}

    databases = []
    for section in sections:
        for spec in section.databases:
            if env_value_is_set(env_path, spec.env_key):
                _check_readable(client, spec.env_key, env[spec.env_key])
            else:
                databases.append(spec.env_key)
    return {
        "page_title": _page_title(parent),
        "intro": not has_help,
        "sections": [
            section.key
            for section in sections
            if section.heading not in headings
            and any(spec.env_key in databases for spec in section.databases)
        ],
        "databases": databases,
    }


def apply_workspace(
    client, parent_id: str, plan: dict, sections: list[Section], env_path: Path
) -> tuple[dict[str, str], str | None]:
    """Create what the plan lists, writing each database id to `.env` right after its create.

    Returns the new database ids by env key, and the Help page's id when this call made it.

    A crash between the intro append and the Help page create repeats the intro on the next run.
    A database planned under an already-present heading lands at the page bottom: the API cannot
    position it.
    """
    help_page_id = None
    if plan["intro"]:
        client.blocks.children.append(
            block_id=parent_id, children=[_block("paragraph", INTRO_TEXT)]
        )
        help_page = client.pages.create(
            parent={"page_id": parent_id},
            properties={"title": {"title": _rich_text(HELP_PAGE_TITLE)}},
        )
        help_page_id = help_page["id"]

    created: dict[str, str] = {}
    for section in sections:
        if section.key in plan["sections"]:
            client.blocks.children.append(
                block_id=parent_id,
                children=[
                    _block("heading_1", section.heading),
                    _block("paragraph", f"{section.line} {section.tier_label}"),
                ],
            )
        for spec in section.databases:
            if spec.env_key not in plan["databases"]:
                continue
            database = client.databases.create(
                parent={"type": "page_id", "page_id": parent_id},
                is_inline=False,
                title=_rich_text(spec.title),
                initial_data_source={"properties": {"Name": {"title": {}}}},
            )
            database_id = database["id"].replace("-", "")
            fill_env_values(env_path, {spec.env_key: database_id})
            created[spec.env_key] = database_id
    return created, help_page_id
