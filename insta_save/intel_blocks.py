"""Notion blocks for an Intelligence Database row's body, built directly — never markdown, which
cannot carry the inline link span every save's 🔗 line depends on."""

FROM_SAVES = "From saves"


def _span(text: str, link: str | None = None) -> dict:
    content = {"content": text}
    if link:
        content["link"] = {"url": link}
    return {"type": "text", "text": content}


def _link_spans(title: str, ig_link: str) -> list[dict]:
    return [_span("🔗 "), _span(title, ig_link)]


def from_saves_heading() -> dict:
    return {
        "object": "block",
        "type": "heading_2",
        "heading_2": {"rich_text": [_span(FROM_SAVES)]},
    }


def _numbered(text: str) -> dict:
    return {
        "object": "block",
        "type": "numbered_list_item",
        "numbered_list_item": {"rich_text": [_span(text)]},
    }


def save_bullet(title: str, summary: str | None, ig_link: str, steps: list[str]) -> dict:
    spans = [_span(f"{summary} ")] if summary else []
    block = {
        "object": "block",
        "type": "bulleted_list_item",
        "bulleted_list_item": {"rich_text": spans + _link_spans(title, ig_link)},
    }
    if steps:
        block["bulleted_list_item"]["children"] = [_numbered(step) for step in steps]
    return block


def lesson_body(steps: list[str], title: str, ig_link: str) -> list[dict]:
    link = {
        "object": "block",
        "type": "paragraph",
        "paragraph": {"rich_text": _link_spans(title, ig_link)},
    }
    return [*(_numbered(step) for step in steps), link]
