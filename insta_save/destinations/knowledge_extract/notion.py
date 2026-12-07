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
    relation_name,
    relation_property,
)

log = logging.getLogger(__name__)


ACTION_PROPERTY = "stage+action"
ACTION_INBOX = "inbox"
BOUNDARY_PROPERTIES = ("Boundary", "Boundary owns", "Boundary redirects")

TOPIC_DESCRIPTIONS = {
    "Knowledge Extract": (
        "The topic page a save was filed into. Written by the file-into-topic step once the "
        "entry is on the page; edit it by hand only to move a save."
    ),
    ACTION_PROPERTY: (
        "ISA adds `inbox` when it files new entries onto this page. Clear it, or add your own "
        "tags, by hand."
    ),
    "Boundary": (
        "One sentence on what this topic page is for. Fill it by hand; the boundary check "
        "reads it when it re-judges where saves belong."
    ),
    "Boundary owns": (
        "What belongs on this page, in plain words. Fill it by hand; the boundary check reads "
        "it when it re-judges where saves belong."
    ),
    "Boundary redirects": (
        "What looks like it belongs here but goes to another page, and which page. Fill it by "
        "hand; the boundary check reads it."
    ),
}


def _require_topics_database(env: EnvConfig) -> None:
    validate_notion(env)
    if not env.notion_knowledge_database_id:
        raise RuntimeError(
            "Missing NOTION_KNOWLEDGE_DATABASE_ID — set it to the topic pages database"
        )


def plan_setup(env: EnvConfig) -> dict:
    """What `setup` would add. Reads only.

    `add_relation` is True when no archive property points at the topic pages database;
    `add_action` is "create" when the topic pages have no `stage+action`, "add_inbox" when it
    lacks the `inbox` option, else None; `add_boundary` lists the Boundary columns the topic
    pages lack (one that exists, of any type, is the user's and is left alone).

    The archive relation is created under `DEFAULT_KNOWLEDGE_RELATION`; if a property of that
    name already exists and is not the relation to the topic pages database, the update below
    would convert or repoint it and lose its values, so planning refuses instead."""
    _require_topics_database(env)
    client = Client(auth=env.notion_token)
    topics_ds = _get_data_source_id(client, env.notion_knowledge_database_id)
    archive = client.data_sources.retrieve(
        data_source_id=_get_data_source_id(client, env.notion_database_id)
    )["properties"]
    topics = client.data_sources.retrieve(data_source_id=topics_ds)["properties"]
    action = topics.get(ACTION_PROPERTY)
    if action is None:
        add_action = "create"
    elif action.get("type") != "multi_select":
        raise RuntimeError(
            f"notion: the topic pages' {ACTION_PROPERTY!r} is a {action.get('type')} property, "
            "not a multi-select — change it in Notion or rename it, then re-run"
        )
    elif ACTION_INBOX in [o["name"] for o in action["multi_select"]["options"]]:
        add_action = None
    else:
        add_action = "add_inbox"
    add_relation = relation_name(archive, topics_ds) is None
    taken = archive.get(DEFAULT_KNOWLEDGE_RELATION)
    if add_relation and taken is not None:
        raise RuntimeError(
            f"notion: the archive already has a {taken.get('type')} property named "
            f"{DEFAULT_KNOWLEDGE_RELATION!r} that does not point at the topic pages database — "
            "rename or remove it in Notion, then re-run"
        )
    return {
        "add_relation": add_relation,
        "add_action": add_action,
        "add_boundary": [name for name in BOUNDARY_PROPERTIES if name not in topics],
    }


def setup(env: EnvConfig) -> dict:
    """Create what Knowledge Extract writes and the archive lacks, then report what is live.

    Additive only (planning refuses rather than touch a clashing property); a complete schema
    sends no write. Notion replaces a multi-select's whole
    option set on update, so adding `inbox` resends the existing options unchanged."""
    plan = plan_setup(env)
    client = Client(auth=env.notion_token)
    topics_ds = _get_data_source_id(client, env.notion_knowledge_database_id)
    try:
        if plan["add_relation"]:
            client.data_sources.update(
                data_source_id=_get_data_source_id(client, env.notion_database_id),
                properties={
                    DEFAULT_KNOWLEDGE_RELATION: {
                        "relation": {
                            "data_source_id": topics_ds,
                            "type": "dual_property",
                            "dual_property": {},
                        },
                        "description": TOPIC_DESCRIPTIONS[DEFAULT_KNOWLEDGE_RELATION],
                    }
                },
            )
        if plan["add_action"]:
            existing, action = [], {}
            if plan["add_action"] == "add_inbox":
                topics = client.data_sources.retrieve(data_source_id=topics_ds)["properties"]
                existing = topics[ACTION_PROPERTY]["multi_select"]["options"]
            else:
                action = {"description": TOPIC_DESCRIPTIONS[ACTION_PROPERTY]}
            client.data_sources.update(
                data_source_id=topics_ds,
                properties={
                    ACTION_PROPERTY: {
                        "multi_select": {"options": existing + [{"name": ACTION_INBOX}]},
                        **action,
                    }
                },
            )
        if plan["add_boundary"]:
            client.data_sources.update(
                data_source_id=topics_ds,
                properties={
                    name: {"rich_text": {}, "description": TOPIC_DESCRIPTIONS[name]}
                    for name in plan["add_boundary"]
                },
            )
    except _DISTRIBUTE_WRITE_ERRORS as e:
        raise RuntimeError(f"notion: Knowledge Extract column add failed: {e}") from e

    archive = client.data_sources.retrieve(
        data_source_id=_get_data_source_id(client, env.notion_database_id)
    )["properties"]
    return {"relation": relation_name(archive, topics_ds), "action_property": ACTION_PROPERTY}


def _relation(env: EnvConfig) -> str:
    return relation_property(env, env.notion_knowledge_database_id, DEFAULT_KNOWLEDGE_RELATION)


def create_sample_topics(env: EnvConfig, titles: tuple[str, ...]) -> list[str]:
    """Create an empty topic page for each of `titles` that is absent; return those created."""
    _require_topics_database(env)
    client = Client(auth=env.notion_token)
    ds_id = _get_data_source_id(client, env.notion_knowledge_database_id)
    present, cursor = set(), None
    while True:
        kwargs = {"page_size": 100}
        if cursor:
            kwargs["start_cursor"] = cursor
        response = client.data_sources.query(ds_id, **kwargs)
        present.update(_page_title(page) for page in response.get("results", []))
        if not response.get("has_more"):
            break
        cursor = response.get("next_cursor")

    missing = [title for title in titles if title not in present]
    if not missing:
        return []
    schema = client.data_sources.retrieve(data_source_id=ds_id)["properties"]
    title_property = next(name for name, prop in schema.items() if prop.get("type") == "title")
    parent = {"type": "data_source_id", "data_source_id": ds_id}
    try:
        for title in missing:
            client.pages.create(
                parent=parent,
                properties={
                    title_property: {"title": [{"type": "text", "text": {"content": title}}]}
                },
            )
    except _DISTRIBUTE_WRITE_ERRORS as e:
        raise RuntimeError(f"notion: failed to create the sample topic pages: {e}") from e
    return missing


def get_knowledge_page(env: EnvConfig, name: str) -> str:
    """Resolve a route_target page NAME -> page id in the knowledge database.

    Fails loud on absent or ambiguous: route_target keys on the page name, so a rename
    must stop the run rather than silently write somewhere else."""
    validate_notion(env)
    if not env.notion_knowledge_database_id:
        raise RuntimeError(
            "Missing NOTION_KNOWLEDGE_DATABASE_ID — set it to the topic pages database"
        )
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
