"""Notion calls for the route stage: adding the routing schema, writing and clearing an item's
route, and reading each Knowledge page's boundary."""

import logging
from dataclasses import dataclass

from notion_client import Client
from notion_client.errors import APIResponseError

from insta_save.adapters.notion import (
    _V2_DESCRIPTIONS,
    _get_data_source_id,
    _page_title,
    _select,
)
from insta_save.config.env import EnvConfig, validate_notion

log = logging.getLogger(__name__)


_ROUTING_PROPERTIES = {
    "route_target": {"select": {}},
    "distribute_notes": {"rich_text": {}},
    "distribute_version": {"rich_text": {}},
}
_ROUTING_STATUS_OPTIONS = ("Routed", "Distributed", "Misrouted")

_ROUTING_DESCRIPTIONS = {
    "route_target": (
        "The topic page this save goes to. Written by the route step from your routes file; "
        "edit it by hand to send one save elsewhere."
    ),
    "distribute_notes": (
        "Notes from the step that filed this save, such as why it was dropped. Written by ISA; "
        "do not edit."
    ),
    "distribute_version": (
        "Which version of the step that filed this save did it. Written by ISA; do not edit."
    ),
}


def ensure_routing_schema(env: EnvConfig) -> None:
    """Idempotently add the properties and status options routing and the destinations write.
    Additive only; a complete schema sends no write. Notion replaces the whole option set on
    update, so the status update carries the existing options plus the missing ones."""
    validate_notion(env)
    client = Client(auth=env.notion_token)
    ds_id = _get_data_source_id(client, env.notion_database_id)
    props = client.data_sources.retrieve(data_source_id=ds_id).get("properties", {})

    to_add = {
        name: {**spec, "description": _ROUTING_DESCRIPTIONS[name]}
        for name, spec in _ROUTING_PROPERTIES.items()
        if name not in props
    }
    existing = [o["name"] for o in props.get("status", {}).get("select", {}).get("options", [])]
    missing = [name for name in _ROUTING_STATUS_OPTIONS if name not in existing]
    if missing:
        options = [{"name": n} for n in existing + missing]
        to_add["status"] = {"select": {"options": options}}
        if "status" not in props:
            to_add["status"]["description"] = _V2_DESCRIPTIONS["status"]

    if not to_add:
        log.info("notion: routing schema already up to date")
        return
    client.data_sources.update(data_source_id=ds_id, properties=to_add)
    log.info("notion: added routing schema elements: %s", sorted(to_add))


def write_route(env: EnvConfig, page_id: str, route_target: str) -> None:
    """Route a Tagged item -> Routed: set route_target (select) + status. Idempotent."""
    validate_notion(env)
    client = Client(auth=env.notion_token)
    props = {
        "status": _select("Routed"),
        "route_target": _select(route_target),
    }
    try:
        client.pages.update(page_id=page_id, properties=props)
        log.info("notion: routed page %s -> %s", page_id, route_target)
    except APIResponseError as e:
        raise RuntimeError(f"notion: failed to route {page_id}: {e}") from e


def write_unroute(env: EnvConfig, page_id: str) -> None:
    """A Routed item whose route re-evaluates to no mapping -> back to Tagged,
    route_target cleared. Used by route --reroute; distribute/rebuild state is untouched
    (a Routed item never carries any)."""
    validate_notion(env)
    client = Client(auth=env.notion_token)
    props = {
        "status": _select("Tagged"),
        "route_target": {"select": None},
    }
    try:
        client.pages.update(page_id=page_id, properties=props)
        log.info("notion: unrouted page %s -> Tagged", page_id)
    except APIResponseError as e:
        raise RuntimeError(f"notion: failed to unroute {page_id}: {e}") from e


@dataclass(frozen=True)
class PageBoundary:
    page_id: str
    title: str
    boundary: str | None
    owns: str | None
    redirects: str | None


def query_knowledge_boundaries(env: EnvConfig) -> list[PageBoundary]:
    """Every Knowledge page with its live `Boundary` / `Boundary owns` / `Boundary redirects`.

    One paginated query. A page with no boundary text reads None, not an error — workspaces
    and archived notes have none."""
    validate_notion(env)
    if not env.notion_knowledge_database_id:
        raise RuntimeError(
            "Missing NOTION_KNOWLEDGE_DATABASE_ID — set it to the topic pages database"
        )
    client = Client(auth=env.notion_token)
    ds_id = _get_data_source_id(client, env.notion_knowledge_database_id)

    def _text(props, name):
        spans = props.get(name, {}).get("rich_text", [])
        return "".join(s.get("plain_text", "") for s in spans).strip() or None

    pages, cursor = [], None
    while True:
        kwargs = {"page_size": 100}
        if cursor:
            kwargs["start_cursor"] = cursor
        resp = client.data_sources.query(ds_id, **kwargs)
        for p in resp.get("results", []):
            props = p.get("properties", {})
            pages.append(PageBoundary(
                p["id"], _page_title(p), _text(props, "Boundary"),
                _text(props, "Boundary owns"), _text(props, "Boundary redirects")))
        if not resp.get("has_more"):
            break
        cursor = resp.get("next_cursor")
    return pages
