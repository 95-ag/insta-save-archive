"""Notion blocks for an Intelligence Database row's body, built directly — never markdown, which
cannot carry the inline link span every save's 🔗 line depends on. A save is written as one
entry in the knowledge pages' shape, so the two read alike."""

from insta_save.destinations.biz_research_log.cells import Entity
from insta_save.destinations.knowledge_extract.ops import entry_blocks

FROM_SAVES = "From saves"
# Advice and warnings read after the method, as on the knowledge pages.
_AFTER_STEPS = frozenset({"tip", "watch out"})


def from_saves_heading() -> dict:
    return {
        "object": "block",
        "type": "heading_2",
        "heading_2": {"rich_text": [{"type": "text", "text": {"content": FROM_SAVES}}]},
    }


def save_entry(entity: Entity, title: str, ig_link: str) -> dict:
    """One bullet: bold lead, then the save's link (text = the save's title), its points below."""
    before = [p for p in entity.points if p[0].lower() not in _AFTER_STEPS]
    after = [p for p in entity.points if p[0].lower() in _AFTER_STEPS]
    points = [{"label": label, "text": text} for label, text in before]
    if entity.steps:
        points.append({"label": "Steps", "steps": list(entity.steps)})
    points += [{"label": label, "text": text} for label, text in after]
    op = {"lead": entity.lead or entity.name, "watch": entity.watch, "points": points}
    return _for_api(entry_blocks({"title": title, "ig_link": ig_link}, op))


def _for_api(block: dict) -> dict:
    """`entry_blocks` keeps children beside the body, as distribute's tree does; the append call
    takes them inside it."""
    block = dict(block)
    children = block.pop("children", None)
    if children:
        block[block["type"]] = {**block[block["type"]], "children": [_for_api(c) for c in children]}
    return block
