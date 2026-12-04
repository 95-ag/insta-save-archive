"""Boundary check — does the page the tags propose actually own the item?

Tags propose a page; this asks a model, in batches, whether that page's live `Boundary` accepts
the item and, if not, which page's boundary owns it. Nothing here writes to Notion."""

import re
import time
from dataclasses import dataclass
from pathlib import Path

from insta_save.adapters.notion import PageBoundary
from insta_save.backends import claude_p
from insta_save.backends.base import parse_results_jsonl
from insta_save.helpers.model_call import call_checked

PROMPT_PATH = Path("prompts/route_boundary_v1.0.txt")
_SLOT = re.compile(r"\{(pages|items)\}")
_ID = re.compile(r'"id"\s*:\s*"([^"]+)"')
_PAGE = re.compile(r'"page"\s*:\s*(null|"((?:[^"\\]|\\.)*)")')
_SUMMARY_CAP = 800  # keeps a 25-item batch well inside one call


@dataclass(frozen=True)
class Decision:
    page_id: str
    target: str | None
    changed: bool
    reason: str | None


def _page_block(page: PageBoundary) -> str:
    lines = [f"- {page.title}", f"  Boundary: {page.boundary}"]
    if page.owns:
        lines.append(f"  Owns: {page.owns}")
    if page.redirects:
        lines.append(f"  Redirects: {page.redirects}")
    return "\n".join(lines)


def _item_block(item: dict, proposed: str | None) -> str:
    summary = (item.get("summary") or "").strip()
    if len(summary) > _SUMMARY_CAP:
        summary = summary[:_SUMMARY_CAP] + "…"
    return "\n".join(
        [
            f"[{item['page_id']}] {item.get('title') or '(untitled)'}",
            f"  Summary: {summary or '(none)'}",
            f"  Tags: {', '.join(item.get('tags', [])) or '(none)'}",
            f"  Proposed page: {proposed or '(none)'}",
        ]
    )


def render_prompt(items, proposals, candidates) -> str:
    values = {
        "pages": "\n".join(_page_block(p) for p in candidates),
        "items": "\n".join(_item_block(i, proposals.get(i["page_id"])) for i in items),
    }
    template = PROMPT_PATH.read_text(encoding="utf-8")
    return _SLOT.sub(lambda m: values[m.group(1)], template)


def _salvage(line: str) -> dict:
    """The decision on a line whose free-text reason broke the JSON. The id and page are what a
    write needs; the reason is only a note, so losing it costs nothing. A line with no readable id
    and page is still an error, so a guess is never written."""
    id_match, page_match = _ID.search(line), _PAGE.search(line)
    if not id_match or not page_match:
        raise ValueError("a reply line is not valid JSON and holds no readable id and page")
    page = None if page_match.group(1) == "null" else page_match.group(2)
    return {"id": id_match.group(1), "page": page, "reason": None}


def parse_decisions(reply: str, ids, candidates) -> dict[str, tuple[str | None, str | None]]:
    """Validate a JSON-Lines reply against the batch. Any bad line, unknown or refused page,
    unknown id, missing id or duplicated id raises ValueError, so the caller retries rather
    than writing a guess."""
    objects, bad_lines = parse_results_jsonl(reply)
    for line in bad_lines:
        objects.append(_salvage(line))
    wanted, names, found = set(ids), set(candidates), {}
    for obj in objects:
        item_id, page = obj.get("id"), obj.get("page")
        if item_id not in wanted:
            raise ValueError(f"reply names id {item_id!r}, which is not in this batch")
        if item_id in found:
            raise ValueError(f"reply names id {item_id!r} more than once")
        if page is not None and page not in names:
            raise ValueError(f"reply names page {page!r}, which is not a candidate page")
        found[item_id] = (page, obj.get("reason"))
    missing = wanted - set(found)
    if missing:
        raise ValueError(f"reply is missing {len(missing)} id(s): {sorted(missing)[:3]}")
    return found


def check_boundaries(
    items: list[dict],
    proposals: dict[str, str | None],
    pages: list[PageBoundary],
    *,
    refuse: set[str],
    model: str,
    call=claude_p.consolidate,
    sleep=time.sleep,
    batch_size: int = 25,
    keep: Path | None = None,
) -> dict[str, Decision]:
    """Decide each item's page. A proposal that is not a candidate (no boundary, refused, or
    another stage's destination) stands untouched with no call; every other item — proposal a
    candidate, or none — goes in a batch."""
    candidates = [p for p in pages if p.boundary and p.title not in refuse]
    names = {p.title for p in candidates}
    decisions: dict[str, Decision] = {}
    to_check = []
    for item in items:
        proposal = proposals.get(item["page_id"])
        if proposal is not None and proposal not in names:
            decisions[item["page_id"]] = Decision(item["page_id"], proposal, False, None)
        else:
            to_check.append(item)
    for start in range(0, len(to_check), batch_size):
        batch = to_check[start : start + batch_size]
        ids = [i["page_id"] for i in batch]
        found = call_checked(
            render_prompt(batch, proposals, candidates),
            model,
            call=call,
            sleep=sleep,
            label=f"route.boundary batch {start // batch_size + 1}",
            check=lambda reply, ids=ids: parse_decisions(reply, ids, names),
            keep=keep,
        )
        for item_id, (target, reason) in found.items():
            decisions[item_id] = Decision(item_id, target, target != proposals.get(item_id), reason)
    return decisions
