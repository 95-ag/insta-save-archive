"""Notion adapter for the Biz Research Log.

Every read and write of it lives here. The log is the user's own database, so its schema is changed
only by `apply_intel_schema`, a one-off the user confirms. The relation's names are discovered
from the live schema, never assumed: Notion ignores a name passed when a `dual_property` is made.
"""

import json
import logging
from datetime import datetime, timezone
from pathlib import Path

from notion_client import Client

from insta_save.adapters.notion import (
    _get_data_source_id,
    _multi_select,
    _rich_text,
    _select,
    _title,
    _url,
)
from insta_save.config.env import validate_notion
from insta_save.destinations.biz_research_log.config import KIND_VALUES, IntelConfig, resolve
from insta_save.destinations.biz_research_log.match import IdbRow, normalise_domain, normalise_handle
from insta_save.destinations.shared import (
    _DISTRIBUTE_WRITE_ERRORS,
    _chunked,
    _distribute_row,
    append_children,
    archive_relations,
    get_blocks_deep,
    relation_name as relation_to,
    relation_property,
)

log = logging.getLogger(__name__)

DEFAULT_ARCHIVE_RELATION = "Biz Research Log"
STATUS_OPTIONS = ("Imported", "Enriched", "Reviewed")
_OPTION_TYPES = ("select", "multi_select")
_CREATE_CHUNK = 100  # Notion caps children per pages.create call

INTEL_DESCRIPTIONS = {
    "Kind": (
        "Whether the row is a Brand or a Lesson. Written by the research step when it adds a "
        "row; edit freely."
    ),
    "Sells": "What the brand sells. Filled from the save when it says; edit or add by hand.",
    "Price": "The price range, as the save states it. Filled when stated; edit by hand.",
    "Saved because": (
        "Why the save is worth keeping. You add the options; the research step picks from them "
        "for each row. Edit freely."
    ),
    "Instagram URL": "The brand's Instagram page. Filled by the research step; edit by hand.",
    "Website": "The brand's own site. Filled when the save shows it; edit by hand.",
    "Research Status": (
        "Imported when the research step adds the row, Enriched once more is filled in, "
        "Reviewed when you have checked it. Move it by hand."
    ),
    DEFAULT_ARCHIVE_RELATION: (
        "The research rows this save fed. Written by the research step; edit by hand only to "
        "correct a mix-up."
    ),
}


def describe_intel_column(name: str) -> str:
    """The description for a research column; a column from the user's config has no fixed text,
    so it gets one built from its name."""
    return INTEL_DESCRIPTIONS.get(name) or (
        f"{name} for this research row. Filled by the research step when the save states it; "
        "edit by hand."
    )


def _require_idb(env) -> None:
    validate_notion(env)
    if not env.notion_intel_database_id:
        raise RuntimeError("Missing NOTION_RESEARCH_DATABASE_ID — set it to the Biz Research Log")


def _title_property(props: dict) -> tuple[str, str]:
    """(name, id) of the single title property."""
    for name, prop in props.items():
        if prop.get("type") == "title":
            return name, prop["id"]
    raise RuntimeError("notion: the Biz Research Log has no title property")


def _wanted_columns(config: IntelConfig) -> dict[str, tuple[str, tuple[str, ...]]]:
    """Column name -> (type, option names setup must make sure exist) for every non-title column.
    Only the two columns whose values code writes carry options; the rest are the user's to fill."""
    code_written = {"Research Status": STATUS_OPTIONS}
    if config.kind_column:
        code_written[config.kind_column] = tuple(KIND_VALUES.values())
    return {
        name: (column_type, code_written.get(name, ()))
        for name, column_type in config.columns.items()
        if column_type != "title"
    }


def plan_intel_schema(env, config: IntelConfig | None = None) -> dict:
    """What the one-off setup would change. Reads only.

    `add_columns` maps each missing configured column to its type, `add_options` each existing
    column to the code-written options it lacks. A same-named property of another type, or one
    named like the relation that points elsewhere, is refused: the update would convert it and
    lose its values."""
    config = resolve(config)
    _require_idb(env)
    client = Client(auth=env.notion_token)
    idb_ds = _get_data_source_id(client, env.notion_intel_database_id)
    idb = client.data_sources.retrieve(data_source_id=idb_ds)["properties"]
    archive = client.data_sources.retrieve(
        data_source_id=_get_data_source_id(client, env.notion_database_id)
    )["properties"]

    add_columns, add_options = {}, {}
    for name, (column_type, values) in _wanted_columns(config).items():
        prop = idb.get(name)
        if prop is None:
            add_columns[name] = column_type
        elif prop.get("type") != column_type:
            raise RuntimeError(
                f"notion: the Biz Research Log's {name!r} is a {prop.get('type')} property, "
                f"not a {column_type} — change it in Notion or rename it, then re-run"
            )
        else:
            have = {option["name"] for option in prop[column_type]["options"]} if values else set()
            lacking = [value for value in values if value not in have]
            if lacking:
                add_options[name] = lacking

    add_relation = relation_to(archive, idb_ds) is None
    taken = archive.get(DEFAULT_ARCHIVE_RELATION)
    if add_relation and taken is not None:
        raise RuntimeError(
            f"notion: the archive already has a {taken.get('type')} property named "
            f"{DEFAULT_ARCHIVE_RELATION!r} that does not point at the Biz Research Log — "
            "rename or remove it in Notion, then re-run"
        )
    return {
        "rename_title": _title_property(idb)[0] != "Name",
        "add_columns": add_columns,
        "add_options": add_options,
        "add_relation": add_relation,
    }


def apply_intel_schema(
    env, plan: dict, snapshot_dir: Path, config: IntelConfig | None = None
) -> dict:
    """Snapshot the log's schema, apply `plan`, then re-read the schema and report what is live.

    Additive only. Notion replaces a select's whole option set on update, so a column gaining
    options resends its existing options exactly as read."""
    config = resolve(config)
    _require_idb(env)
    client = Client(auth=env.notion_token)
    idb_ds = _get_data_source_id(client, env.notion_intel_database_id)
    archive_ds = _get_data_source_id(client, env.notion_database_id)

    before = client.data_sources.retrieve(data_source_id=idb_ds)
    snapshot_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    (snapshot_dir / f"idb-schema-{stamp}.json").write_text(
        json.dumps(before, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    wanted = _wanted_columns(config)
    properties = {}
    for name, column_type in plan.get("add_columns", {}).items():
        if column_type in _OPTION_TYPES:
            options = [{"name": value} for value in wanted[name][1]]
            properties[name] = {column_type: {"options": options}}
        else:
            properties[name] = {column_type: {}}
        properties[name]["description"] = describe_intel_column(name)
    for name, lacking in plan.get("add_options", {}).items():
        column_type = wanted[name][0]
        existing = before["properties"][name][column_type]["options"]
        properties[name] = {column_type: {"options": existing + [{"name": v} for v in lacking]}}

    try:
        if plan.get("rename_title"):
            _, title_id = _title_property(before["properties"])
            client.data_sources.update(
                data_source_id=idb_ds, properties={title_id: {"name": "Name"}}
            )
        if properties:
            client.data_sources.update(data_source_id=idb_ds, properties=properties)
        if plan.get("add_relation"):
            client.data_sources.update(
                data_source_id=archive_ds,
                properties={
                    DEFAULT_ARCHIVE_RELATION: {
                        "relation": {
                            "data_source_id": idb_ds,
                            "type": "dual_property",
                            "dual_property": {},
                        },
                        "description": INTEL_DESCRIPTIONS[DEFAULT_ARCHIVE_RELATION],
                    }
                },
            )
    except _DISTRIBUTE_WRITE_ERRORS as e:
        raise RuntimeError(f"notion: Biz Research Log schema setup failed: {e}") from e

    idb = client.data_sources.retrieve(data_source_id=idb_ds)["properties"]
    archive = client.data_sources.retrieve(data_source_id=archive_ds)["properties"]
    return {
        "title": _title_property(idb)[0],
        "status_options": [
            o["name"] for o in idb.get("Research Status", {}).get("select", {}).get("options", [])
        ],
        "archive_relation": relation_to(archive, idb_ds),
        "idb_relation": relation_to(idb, archive_ds),
    }


def property_payload(column: str, value, config: IntelConfig | None = None) -> dict:
    """The Notion property body for one writable cell."""
    column_type = resolve(config).columns[column]
    if column_type == "title":
        return _title(value)
    if column_type == "select":
        return _select(value)
    if column_type == "multi_select":
        return _multi_select(value)
    if column_type == "url":
        return _url(value)
    return _rich_text(value)


def _plain(spans: list) -> str:
    return "".join(span.get("plain_text", "") for span in spans).strip()


def _is_filled(column_type: str, prop: dict) -> bool:
    if column_type == "title":
        return bool(_plain(prop.get("title", [])))
    if column_type == "rich_text":
        return bool(_plain(prop.get("rich_text", [])))
    if column_type == "select":
        return prop.get("select") is not None
    if column_type == "multi_select":
        return bool(prop.get("multi_select"))
    return bool(prop.get("url"))


def _instagram_links(blocks: list) -> set[str]:
    links: set[str] = set()
    for block in blocks:
        for span in block.get(block.get("type", ""), {}).get("rich_text", []):
            href = span.get("href") or (span.get("text", {}).get("link") or {}).get("url")
            if href and "instagram.com" in href:
                links.add(href)
        links |= _instagram_links(block.get("children", []))
    return links


def _type_values(prop: dict) -> tuple[str, ...]:
    """The type column's values, whether it is a multi_select or a select."""
    if prop.get("select"):
        return (prop["select"]["name"],)
    return tuple(o["name"] for o in prop.get("multi_select", []))


def _build_row(
    env, page: dict, title_name: str, relation_name: str | None, bot_id: str, config: IntelConfig
) -> IdbRow:
    props = page.get("properties", {})
    filled = {
        column
        for column, column_type in config.columns.items()
        if column != "Name" and _is_filled(column_type, props.get(column, {}))
    }
    name = _plain(props.get(title_name, {}).get("title", [])) or None
    if name:
        filled.add("Name")
    related = props.get(relation_name, {}).get("relation", []) if relation_name else []
    return IdbRow(
        page_id=page["id"],
        name=name,
        handle=normalise_handle(props.get(config.url_column, {}).get("url")),
        domain=normalise_domain(props.get(config.website_column, {}).get("url")),
        brand_type=_type_values(props.get(config.type_column, {})),
        research_status=(props.get("Research Status", {}).get("select") or {}).get("name"),
        filled=frozenset(filled),
        # A queried page's `created_by` carries only an id, never a type: ISA's rows are the ones
        # this integration created.
        isa_made=bool(related) and (page.get("created_by") or {}).get("id") == bot_id,
        body_links=frozenset(_instagram_links(get_blocks_deep(env, page["id"]))),
    )


def _idb_schema(client: Client, env) -> tuple[str, dict, str | None]:
    idb_ds = _get_data_source_id(client, env.notion_intel_database_id)
    props = client.data_sources.retrieve(data_source_id=idb_ds)["properties"]
    archive_ds = _get_data_source_id(client, env.notion_database_id)
    return idb_ds, props, relation_to(props, archive_ds)


def read_idb(env, config: IntelConfig | None = None) -> tuple[list[IdbRow], dict[str, set[str]]]:
    """Every row, and the live option sets of the select columns ISA may write."""
    config = resolve(config)
    _require_idb(env)
    client = Client(auth=env.notion_token)
    idb_ds, props, relation_name = _idb_schema(client, env)
    title_name, _ = _title_property(props)
    options = {
        column: {o["name"] for o in props[column][props[column]["type"]]["options"]}
        for column, column_type in config.columns.items()
        if column_type in _OPTION_TYPES and column in props
    }
    bot_id = client.users.me()["id"]
    rows, cursor = [], None
    while True:
        kwargs = {"page_size": 100}
        if cursor:
            kwargs["start_cursor"] = cursor
        resp = client.data_sources.query(idb_ds, **kwargs)
        rows.extend(
            _build_row(env, p, title_name, relation_name, bot_id, config)
            for p in resp.get("results", [])
        )
        if not resp.get("has_more"):
            return rows, options
        cursor = resp.get("next_cursor")


def read_idb_row(env, page_id: str, config: IntelConfig | None = None) -> IdbRow:
    """One row read live, for verifying a write. A Notion failure is a RuntimeError, so the
    apply loop can fail one save and go on."""
    config = resolve(config)
    _require_idb(env)
    client = Client(auth=env.notion_token)
    try:
        _, props, relation_name = _idb_schema(client, env)
        title_name, _ = _title_property(props)
        page = client.pages.retrieve(page_id=page_id)
        return _build_row(env, page, title_name, relation_name, client.users.me()["id"], config)
    except _DISTRIBUTE_WRITE_ERRORS as e:
        raise RuntimeError(f"notion: failed to read Biz Research Log row {page_id}: {e}") from e


def create_idb_row(env, *, properties: dict, children: list) -> str:
    _require_idb(env)
    client = Client(auth=env.notion_token)
    parent = {
        "type": "data_source_id",
        "data_source_id": _get_data_source_id(client, env.notion_intel_database_id),
    }
    first, *rest = list(_chunked(children, _CREATE_CHUNK)) or [[]]
    try:
        page_id = client.pages.create(parent=parent, properties=properties, children=first)["id"]
    except _DISTRIBUTE_WRITE_ERRORS as e:
        raise RuntimeError(f"notion: failed to create a Biz Research Log row: {e}") from e
    for chunk in rest:
        append_children(env, page_id, chunk)
    return page_id


def update_idb_cells(env, page_id: str, properties: dict) -> None:
    _require_idb(env)
    client = Client(auth=env.notion_token)
    try:
        client.pages.update(page_id=page_id, properties=properties)
    except _DISTRIBUTE_WRITE_ERRORS as e:
        raise RuntimeError(f"notion: failed to update row {page_id}: {e}") from e


def append_idb_body(env, page_id: str, children: list, *, after: str | None) -> None:
    _require_idb(env)
    append_children(env, page_id, children, after=after)


def set_intel_relation(env, item_page_id: str, row_ids: list[str]) -> bool:
    """Link an archive item to all its rows in one write, keeping the links it already has, so the
    save is never left related to only some of them. True when it added a link."""
    validate_notion(env)
    client = Client(auth=env.notion_token)
    try:
        relation = relation_property(env, env.notion_intel_database_id, DEFAULT_ARCHIVE_RELATION)
        props = client.pages.retrieve(page_id=item_page_id)["properties"]
        current = props.get(relation, {}).get("relation", [])
        held = {r["id"] for r in current}
        added = [{"id": row_id} for row_id in dict.fromkeys(row_ids) if row_id not in held]
        if not added:
            return False
        client.pages.update(
            page_id=item_page_id,
            properties={relation: {"relation": current + added}},
        )
        return True
    except _DISTRIBUTE_WRITE_ERRORS as e:
        raise RuntimeError(f"notion: failed to relate {item_page_id} -> {row_ids}: {e}") from e


def write_intel_none(env, item_page_id: str, reason: str) -> None:
    """Record why a save fits no row. Status is untouched: the save stays Routed."""
    validate_notion(env)
    client = Client(auth=env.notion_token)
    try:
        client.pages.update(
            page_id=item_page_id,
            properties={"distribute_notes": _rich_text(f"intel: none — {reason}")},
        )
    except _DISTRIBUTE_WRITE_ERRORS as e:
        raise RuntimeError(f"notion: failed to note {item_page_id}: {e}") from e


def query_routed_intel(env, config: IntelConfig | None = None) -> list[dict]:
    """Routed items bound for the log, with the notes, collections and rows each already holds."""
    target = resolve(config).target
    validate_notion(env)
    client = Client(auth=env.notion_token)
    ds_id = _get_data_source_id(client, env.notion_database_id)
    relations = archive_relations(env)
    intel_relation = relation_property(env, env.notion_intel_database_id, DEFAULT_ARCHIVE_RELATION)
    flt = {
        "and": [
            {"property": "status", "select": {"equals": "Routed"}},
            {"property": "route_target", "select": {"equals": target}},
        ]
    }
    items, cursor = [], None
    while True:
        kwargs = {"filter": flt, "page_size": 100}
        if cursor:
            kwargs["start_cursor"] = cursor
        resp = client.data_sources.query(ds_id, **kwargs)
        for page in resp.get("results", []):
            props = page.get("properties", {})
            items.append(
                {
                    **_distribute_row(page, relations),
                    "distribute_notes": _plain(
                        props.get("distribute_notes", {}).get("rich_text", [])
                    )
                    or None,
                    "collections": [
                        c["name"] for c in props.get("collection", {}).get("multi_select", [])
                    ],
                    "intel": [r["id"] for r in props.get(intel_relation, {}).get("relation", [])],
                }
            )
        if not resp.get("has_more"):
            return items
        cursor = resp.get("next_cursor")
