"""Notion calls every destination shares: reading Routed items, marking an item done, appending and
reading blocks, and the entry blocks a destination writes."""

import logging

import httpx
from notion_client import Client
from notion_client.errors import APIResponseError, HTTPResponseError, RequestTimeoutError

from insta_save.adapters.notion import _get_data_source_id, _rich_text, _select
from insta_save.config.env import EnvConfig, validate_notion


log = logging.getLogger(__name__)

_relation_cache: dict[tuple[str, str], str] = {}


def relation_name(props: dict, data_source_id: str) -> str | None:
    """The property in `props` that is a relation to `data_source_id`, if any."""
    for name, prop in props.items():
        if (
            prop.get("type") == "relation"
            and prop["relation"].get("data_source_id") == data_source_id
        ):
            return name
    return None


def relation_property(env: EnvConfig, target_database_id: str | None, default: str) -> str:
    """The archive property whose relation points at `target_database_id`, else `default`.

    A destination's relation is named by whoever set it up, so it is found by what it points at.
    With no target configured, or no relation pointing at it, the default is used; a configured
    target that cannot be read raises. The schema is read once per archive/target pair for the
    life of the process."""
    if not target_database_id:
        return default
    key = (env.notion_database_id, target_database_id)
    if key not in _relation_cache:
        try:
            client = Client(auth=env.notion_token)
            archive_ds = _get_data_source_id(client, env.notion_database_id)
            archive = client.data_sources.retrieve(data_source_id=archive_ds)["properties"]
            target_ds = _get_data_source_id(client, target_database_id)
        except (RuntimeError, *_DISTRIBUTE_WRITE_ERRORS) as e:
            # The default can be the wrong property name for an owner's archive, and writing
            # through it would fold or create twice, so a configured target must be readable.
            raise RuntimeError(
                f"could not read database {target_database_id} to find its relation — check it "
                f"is shared with the integration: {e}"
            ) from e
        _relation_cache[key] = relation_name(archive, target_ds) or default
    return _relation_cache[key]


DEFAULT_KNOWLEDGE_RELATION = "Knowledge Extract"
DEFAULT_RECIPES_RELATION = "Recipes"


def archive_relations(env: EnvConfig) -> dict[str, str]:
    """The archive properties holding the item's Knowledge Extract and Recipes relations."""
    return {
        "knowledge_base": relation_property(
            env, env.notion_knowledge_database_id, DEFAULT_KNOWLEDGE_RELATION
        ),
        "recipes": relation_property(env, env.notion_recipe_database_id, DEFAULT_RECIPES_RELATION),
    }


def _distribute_row(page: dict, relations: dict[str, str]) -> dict:
    props = page.get("properties", {})

    def _text(name):
        spans = props.get(name, {}).get("rich_text", [])
        return "".join(b.get("plain_text", "") for b in spans) or None

    title_spans = props.get("title", {}).get("title", [])
    return {
        "page_id": page["id"],
        "source_id": _text("source_id"),
        "title": "".join(b.get("plain_text", "") for b in title_spans) or None,
        "summary": _text("summary"),
        "tags": [t["name"] for t in props.get("tags", {}).get("multi_select", [])],
        "ig_link": props.get("ig_link", {}).get("url"),
        **{
            key: [r["id"] for r in props.get(name, {}).get("relation", [])]
            for key, name in relations.items()
        },
    }


def query_routed_for_target(env: EnvConfig, target: str) -> list:
    """Routed items whose route_target is `target`, carrying everything distribute needs.

    One query, no per-item reads. The item side of the Knowledge Extract relation holds at
    most one page, so the 25-item relation cap (which bites on the page side) never applies."""
    validate_notion(env)
    client = Client(auth=env.notion_token)
    ds_id = _get_data_source_id(client, env.notion_database_id)
    relations = archive_relations(env)
    flt = {"and": [{"property": "status", "select": {"equals": "Routed"}},
                   {"property": "route_target", "select": {"equals": target}}]}
    items, cursor = [], None
    while True:
        kwargs = {"filter": flt, "page_size": 100}
        if cursor:
            kwargs["start_cursor"] = cursor
        resp = client.data_sources.query(ds_id, **kwargs)
        items.extend(_distribute_row(p, relations) for p in resp.get("results", []))
        if not resp.get("has_more"):
            break
        cursor = resp.get("next_cursor")
    return items


_APPEND_CHUNK = 100  # Notion caps children per blocks.children.append call
# A distribute write that times out, gets a non-API HTTP error, or fails at the transport
# level (dropped connection, DNS, etc.) must stop apply as cleanly as an API error does, so
# the stage sees one exception type for every failed write.
_DISTRIBUTE_WRITE_ERRORS = (
    APIResponseError,
    HTTPResponseError,
    RequestTimeoutError,
    httpx.TransportError,
)


def _chunked(items, size):
    for start in range(0, len(items), size):
        yield items[start:start + size]


def write_distributed(env: EnvConfig, page_id: str, version: str, *, notes=None) -> None:
    """Item -> Distributed. `notes` records why nothing was added when the item was fed
    but folded nothing in (a pure duplicate); omitted when it genuinely landed."""
    validate_notion(env)
    client = Client(auth=env.notion_token)
    props = {"status": _select("Distributed"), "distribute_version": _rich_text(version)}
    if notes is not None:
        props["distribute_notes"] = _rich_text(notes)
    try:
        client.pages.update(page_id=page_id, properties=props)
    except _DISTRIBUTE_WRITE_ERRORS as e:
        raise RuntimeError(f"notion: failed to mark {page_id} Distributed: {e}") from e


def append_children(
    env: EnvConfig, parent_id: str, blocks: list, *, after: str | None = None
) -> list:
    """Append `blocks` under a page or block, in chunks of 100 re-anchored on the previous
    chunk's last block so a long run lands in order. Returns the new top-level ids in order."""
    validate_notion(env)
    client = Client(auth=env.notion_token)
    new_ids, anchor = [], after
    try:
        for chunk in _chunked(blocks, _APPEND_CHUNK):
            kwargs = {"block_id": parent_id, "children": chunk}
            if anchor is not None:
                kwargs["after"] = anchor
            resp = client.blocks.children.append(**kwargs)
            chunk_ids = [r["id"] for r in resp["results"]]
            new_ids.extend(chunk_ids)
            anchor = chunk_ids[-1]
    except _DISTRIBUTE_WRITE_ERRORS as e:
        raise RuntimeError(f"notion: failed to append blocks under {parent_id}: {e}") from e
    return new_ids


def get_blocks_deep(env: EnvConfig, block_id: str, *, max_depth: int = 4) -> list:
    """Every block under `block_id`, with each block's own children attached under "children".

    A one-level listing reads a recipe row as `[column_list, paragraph]` and hides every
    ingredient and step nested in the columns. Depth is capped because a cycle
    would otherwise recurse forever, and recipe bodies nest three levels at most."""
    validate_notion(env)
    client = Client(auth=env.notion_token)

    def _children(bid, depth):
        out, cursor = [], None
        while True:
            kwargs = {"block_id": bid, "page_size": 100}
            if cursor:
                kwargs["start_cursor"] = cursor
            resp = client.blocks.children.list(**kwargs)
            for block in resp.get("results", []):
                if block.get("has_children") and depth < max_depth:
                    block["children"] = _children(block["id"], depth + 1)
                out.append(block)
            if not resp.get("has_more"):
                return out
            cursor = resp.get("next_cursor")

    return _children(block_id, 0)


def _span(text: str, *, bold: bool = False, url: str | None = None) -> dict:
    span: dict = {"type": "text", "text": {"content": text}}
    if url:
        span["text"]["link"] = {"url": url}
    if bold:
        span["annotations"] = {"bold": True}
    return span


def _glue(watch: bool) -> list:
    if watch:
        return [_span(" 🎬 "), _span("Watch:", bold=True), _span(" ")]
    return [_span(" 🔗 ")]


def _link_span(item: dict) -> dict:
    return _span(item["title"], url=item["ig_link"])


def _bullet(spans: list, children: list | None = None, kind: str = "bulleted_list_item") -> dict:
    block: dict = {"type": kind, kind: {"rich_text": spans}}
    if children:
        block["children"] = children
    return block


def _point_block(point: dict) -> dict:
    label = point.get("label")
    head = [_span(f"{label}:", bold=True)] if label else []
    if "steps" in point:
        steps = [_bullet([_span(s)], kind="numbered_list_item") for s in point["steps"]]
        return _bullet(head, steps)
    prefix = " " if label else ""
    return _bullet(head + [_span(prefix + point["text"])])


def entry_blocks(item: dict, op: dict) -> dict:
    """One bullet: bold lead, glue and the item link (text = title), the points nested below."""
    spans = [_span(op["lead"], bold=True)] + _glue(bool(op.get("watch"))) + [_link_span(item)]
    return _bullet(spans, [_point_block(p) for p in op.get("points", [])])
