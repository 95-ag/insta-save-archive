"""Notion calls for the Knowledge Extract destination: resolving a page, the item relation, and block
writes under it."""

import logging

from notion_client import Client

from insta_save.adapters.notion import _get_data_source_id, _page_title, _select
from insta_save.config.env import EnvConfig, validate_notion
from insta_save.destinations.shared import (
    _DISTRIBUTE_WRITE_ERRORS,
    DEFAULT_KNOWLEDGE_RELATION,
    _distribute_row,
    archive_relations,
    relation_property,
)

log = logging.getLogger(__name__)


def _relation(env: EnvConfig) -> str:
    return relation_property(env, env.notion_knowledge_database_id, DEFAULT_KNOWLEDGE_RELATION)


def get_knowledge_page(env: EnvConfig, name: str) -> str:
    """Resolve a route_target page NAME -> page id in the knowledge database.

    Fails loud on absent or ambiguous: route_target keys on the page name, so a rename
    must stop the run rather than silently write somewhere else."""
    validate_notion(env)
    if not env.notion_knowledge_database_id:
        raise RuntimeError("Missing NOTION_TOPICS_DATABASE_ID — set it to the topic pages database")
    client = Client(auth=env.notion_token)
    ds_id = _get_data_source_id(client, env.notion_knowledge_database_id)
    matches, cursor = [], None
    while True:
        kwargs = {"page_size": 100}
        if cursor:
            kwargs["start_cursor"] = cursor
        resp = client.data_sources.query(ds_id, **kwargs)
        matches.extend(p["id"] for p in resp.get("results", []) if _page_title(p) == name)
        if not resp.get("has_more"):
            break
        cursor = resp.get("next_cursor")
    if len(matches) != 1:
        raise RuntimeError(
            f"notion: expected exactly 1 knowledge page named {name!r}, found {len(matches)}")
    return matches[0]


def get_page_boundary(env: EnvConfig, page_id: str) -> str | None:
    """The page's `Boundary` test and `Boundary owns` text, joined; None when it has neither.

    Pages without boundaries exist (workspaces, archived notes), so absence is not an error."""
    validate_notion(env)
    props = Client(auth=env.notion_token).pages.retrieve(page_id).get("properties", {})

    def _text(name):
        spans = props.get(name, {}).get("rich_text", [])
        return "".join(s.get("plain_text", "") for s in spans).strip() or None

    test, owns = _text("Boundary"), _text("Boundary owns")
    parts = [test, f"Owns: {owns}" if owns else None]
    return "\n".join(p for p in parts if p) or None


def set_knowledge_relation(env: EnvConfig, page_id: str, target_page_id: str) -> bool:
    """Idempotently link an archive item to its knowledge page. Returns True when it added
    the link, False when it was already there. Notion mirrors the knowledge-page side."""
    validate_notion(env)
    client = Client(auth=env.notion_token)
    try:
        relation = _relation(env)
        props = client.pages.retrieve(page_id=page_id)["properties"]
        current = props.get(relation, {}).get("relation", [])
        if any(r["id"] == target_page_id for r in current):
            return False
        client.pages.update(
            page_id=page_id,
            properties={relation: {"relation": current + [{"id": target_page_id}]}},
        )
        return True
    except _DISTRIBUTE_WRITE_ERRORS as e:
        raise RuntimeError(f"notion: failed to relate {page_id} -> {target_page_id}: {e}") from e


def remove_knowledge_relation(env: EnvConfig, page_id: str, target_page_id: str) -> bool:
    """Unlink an archive item from one knowledge page, keeping every other link. Returns
    True when it removed the link, False (and writes nothing) when it was not there.

    The relation is written back whole, so a truncated read (Notion caps a relation in
    pages.retrieve at 25) would silently drop the unread links — refuse instead."""
    validate_notion(env)
    client = Client(auth=env.notion_token)
    try:
        relation = _relation(env)
        prop = client.pages.retrieve(page_id=page_id)["properties"].get(relation, {})
        if prop.get("has_more"):
            raise RuntimeError(
                f"notion: {page_id}'s {relation} relation is truncated by Notion (more "
                f"than one page of links) — remove its link to {target_page_id} in Notion "
                "manually")
        current = prop.get("relation", [])
        if not any(r["id"] == target_page_id for r in current):
            return False
        kept = [{"id": r["id"]} for r in current if r["id"] != target_page_id]
        client.pages.update(page_id=page_id, properties={relation: {"relation": kept}})
        return True
    except _DISTRIBUTE_WRITE_ERRORS as e:
        raise RuntimeError(f"notion: failed to unlink {page_id} -> {target_page_id}: {e}") from e


def update_rich_text(env: EnvConfig, block_id: str, block_type: str, rich_text: list) -> None:
    validate_notion(env)
    client = Client(auth=env.notion_token)
    try:
        client.blocks.update(block_id=block_id, **{block_type: {"rich_text": rich_text}})
    except _DISTRIBUTE_WRITE_ERRORS as e:
        raise RuntimeError(f"notion: failed to update block {block_id}: {e}") from e


def trash_blocks(env: EnvConfig, block_ids: list) -> None:
    """Trash blocks (restorable from Notion's trash). The ids are logged first so an
    interrupted run can be traced there."""
    validate_notion(env)
    client = Client(auth=env.notion_token)
    log.info("notion: trashing blocks: %s", block_ids)
    try:
        for block_id in block_ids:
            client.blocks.delete(block_id=block_id)
    except _DISTRIBUTE_WRITE_ERRORS as e:
        raise RuntimeError(f"notion: failed to trash blocks {block_ids}: {e}") from e


def add_page_action(env: EnvConfig, page_id: str, value: str, prop: str = "stage+action") -> bool:
    """Add one value to a page's multi-select, keeping the others. Returns False and writes
    nothing when it is already there."""
    validate_notion(env)
    client = Client(auth=env.notion_token)
    try:
        current = client.pages.retrieve(page_id=page_id)["properties"].get(prop, {})
        names = [o["name"] for o in current.get("multi_select", [])]
        if value in names:
            return False
        client.pages.update(
            page_id=page_id,
            properties={prop: {"multi_select": [{"name": n} for n in names + [value]]}},
        )
        return True
    except _DISTRIBUTE_WRITE_ERRORS as e:
        raise RuntimeError(f"notion: failed to add {value!r} to {prop} on {page_id}: {e}") from e


def reset_item_to_routed(env: EnvConfig, page_id: str) -> None:
    """Item -> Routed with its distribute state cleared. `route_target` is left alone: the
    item was routed there, and a rebuild re-files it on the same page."""
    validate_notion(env)
    client = Client(auth=env.notion_token)
    props = {
        "status": _select("Routed"),
        "distribute_notes": {"rich_text": []},
        "distribute_version": {"rich_text": []},
    }
    try:
        client.pages.update(page_id=page_id, properties=props)
    except _DISTRIBUTE_WRITE_ERRORS as e:
        raise RuntimeError(f"notion: failed to reset {page_id} to Routed: {e}") from e


def query_items_on_page(env: EnvConfig, target: str, page_id: str) -> list:
    """Every item a pass over `target` concerns: items related to the page, plus items routed
    there that are Routed or Distributed. Rows carry `status`. Each status is its own branch
    of the top-level `or` because Notion allows two levels of nesting, no more."""
    validate_notion(env)
    client = Client(auth=env.notion_token)
    ds_id = _get_data_source_id(client, env.notion_database_id)
    relations = archive_relations(env)
    flt = {
        "or": [
            {"property": relations["knowledge_base"], "relation": {"contains": page_id}},
            *(
                {
                    "and": [
                        {"property": "route_target", "select": {"equals": target}},
                        {"property": "status", "select": {"equals": status}},
                    ]
                }
                for status in ("Routed", "Distributed")
            ),
        ]
    }
    rows, seen, cursor = [], set(), None
    try:
        while True:
            kwargs = {"filter": flt, "page_size": 100}
            if cursor:
                kwargs["start_cursor"] = cursor
            resp = client.data_sources.query(ds_id, **kwargs)
            for page in resp.get("results", []):
                if page["id"] in seen:
                    continue
                seen.add(page["id"])
                row = _distribute_row(page, relations)
                status = page.get("properties", {}).get("status", {}).get("select") or {}
                row["status"] = status.get("name")
                rows.append(row)
            if not resp.get("has_more"):
                break
            cursor = resp.get("next_cursor")
    except _DISTRIBUTE_WRITE_ERRORS as e:
        raise RuntimeError(f"notion: failed to query items on {target!r}: {e}") from e
    return rows
