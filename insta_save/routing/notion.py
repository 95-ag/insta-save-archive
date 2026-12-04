"""Notion calls for the route stage: writing and clearing an item's route, and reading each
Knowledge page's boundary."""

import logging
from dataclasses import dataclass

from notion_client import Client
from notion_client.errors import APIResponseError

from insta_save.adapters.notion import _get_data_source_id, _page_title, _select
from insta_save.config.env import EnvConfig, validate_notion

log = logging.getLogger(__name__)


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
        raise RuntimeError("Missing NOTION_TOPICS_DATABASE_ID — set it to the topic pages database")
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
