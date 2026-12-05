"""The `ISA Help` page of `isa setup`: README passages turned into Notion blocks, grown tier by tier."""

import re

from insta_save.adapters.notion import _notion_truncate

HELP_PARTS = ("run", "use", "config", "errors")
HELP_HEADINGS = {
    "run": "How to run it",
    "use": "Using what's saved",
    "config": "What to put in config",
    "errors": "Fixing errors",
}
TIER_TITLES = {
    "archive": "Archive",
    "knowledge": "Knowledge Extract",
    "meals": "Meal Planning",
    "research": "Biz Research Log",
}
HELP_PAGE_TITLE = "ISA Help"

_APPEND_LIMIT = 100
_PASSAGE = re.compile(r"<!-- help:(\w+):(\w+) -->\n(.*?)<!-- /help -->", re.DOTALL)
_INLINE = re.compile(
    r"(?P<code>`[^`]+`)" r"|\*\*(?P<bold>.+?)\*\*" r"|\[(?P<link_text>[^\]]+)\]\((?P<url>[^)\s]+)\)"
)
_FENCE = re.compile(r"^```(\S*)\s*$")
_HEADING = re.compile(r"^(#{1,6}) (.+)$")
_BULLET = re.compile(r"^(\s*)- (.*)$")
_TABLE_ROW = re.compile(r"^\s*\|.*\|\s*$")
_TABLE_RULE = re.compile(r"^\s*\|[\s:|-]+\|\s*$")
_UNSUPPORTED = re.compile(r"^(\s+```|\s*\d+[.)] |\s*[*+] |>|!\[|-{3,}\s*$)")

# Notion rejects any code language outside its fixed list.
_CODE_LANGUAGES = {
    "bash": "bash",
    "sh": "shell",
    "shell": "shell",
    "json": "json",
    "yaml": "yaml",
    "toml": "toml",
    "python": "python",
    "markdown": "markdown",
    "text": "plain text",
    "txt": "plain text",
}


def help_passages(readme: str) -> dict[tuple[str, str], str]:
    passages: dict[tuple[str, str], str] = {}
    for match in _PASSAGE.finditer(readme):
        pair = (match.group(1), match.group(2))
        if pair in passages:
            raise ValueError(f"help passage {pair[0]}:{pair[1]} appears twice in the README")
        passages[pair] = match.group(3).strip("\n")
    missing = [
        f"{part}:{tier}"
        for part in HELP_PARTS
        for tier in TIER_TITLES
        if (part, tier) not in passages
    ]
    if missing:
        raise ValueError("README help passages missing: " + ", ".join(missing))
    return passages


def _rich_text(text: str, bold=False, code=False, link=None) -> list[dict]:
    items = []
    while text:
        piece = _notion_truncate(text)
        text = text[len(piece) :]
        item: dict = {"type": "text", "text": {"content": piece}}
        if link:
            item["text"]["link"] = {"url": link}
        if bold or code:
            item["annotations"] = {"bold": bold, "code": code}
        items.append(item)
    return items


_UNSUPPORTED_INLINE = re.compile(
    r"(?<![\w*])\*[^*\s][^*]*\*(?!\*)|(?<!\w)_[^_\s][^_]*_(?!\w)|<https?://[^>]*>|</?[A-Za-z][^>]*>"
)


def _plain_run(text: str, bold: bool, link) -> list[dict]:
    found = _UNSUPPORTED_INLINE.search(text)
    if found:
        raise ValueError(f"unsupported inline markup: {found.group()[:40]!r}")
    return _rich_text(text, bold=bold, link=link)


def _inline(text: str, bold=False, link=None) -> list[dict]:
    items: list[dict] = []
    position = 0
    for match in _INLINE.finditer(text):
        items += _plain_run(text[position : match.start()], bold, link)
        if match.group("code"):
            items += _rich_text(match.group("code")[1:-1], bold=bold, code=True, link=link)
        elif match.group("bold"):
            items += _inline(match.group("bold"), bold=True, link=link)
        else:
            url = match.group("url")
            target = url if url.startswith(("http://", "https://")) else link
            items += _inline(match.group("link_text"), bold=bold, link=target)
        position = match.end()
    return items + _plain_run(text[position:], bold, link)


def _block(kind: str, rich_text: list[dict], **extra) -> dict:
    return {"object": "block", "type": kind, kind: {"rich_text": rich_text, **extra}}


def _split_cells(row: str) -> list[str]:
    cells = re.split(r"(?<!\\)\|", row.strip())[1:-1]
    return [cell.strip().replace("\\|", "|") for cell in cells]


def _table_bullet(cells: list[str]) -> dict:
    # Notion has no table-in-help worth the weight; a row reads as "first cell — the rest".
    rich_text = _inline(cells[0])
    if len(cells) > 1:
        rich_text += _rich_text(" — ") + _inline(" · ".join(cells[1:]))
    return _block("bulleted_list_item", rich_text)


def markdown_to_blocks(text: str) -> list[dict]:
    """Notion blocks for the README help subset.

    `###` and `####` both become heading_3: Notion has three levels and the page already uses
    H1 for a section and H2 for a tier. A table becomes one bullet per body row, the header
    row dropped. A bullet nests one level; a link that is not http(s) keeps its text only.
    Anything else raises ValueError."""
    lines = text.split("\n")
    blocks: list[dict] = []
    paragraph: list[str] = []
    bullet: dict | None = None
    child_depth = 0
    index = 0

    def flush_paragraph():
        if paragraph:
            blocks.append(_block("paragraph", _inline(" ".join(paragraph))))
            paragraph.clear()

    while index < len(lines):
        line = lines[index]
        index += 1
        fence = _FENCE.match(line)
        if fence:
            flush_paragraph()
            bullet = None
            body = []
            while index < len(lines) and not lines[index].startswith("```"):
                body.append(lines[index])
                index += 1
            if index >= len(lines):
                raise ValueError("unclosed code fence")
            index += 1
            language = _CODE_LANGUAGES.get(fence.group(1).lower(), "plain text")
            blocks.append(_block("code", _rich_text("\n".join(body)), language=language))
        elif not line.strip():
            flush_paragraph()
            bullet = None
        elif _UNSUPPORTED.match(line):
            raise ValueError(f"unsupported markdown: {line.strip()[:40]!r}")
        elif _TABLE_ROW.match(line):
            flush_paragraph()
            bullet = None
            rows = [line]
            while index < len(lines) and _TABLE_ROW.match(lines[index]):
                rows.append(lines[index])
                index += 1
            if len(rows) < 2 or not _TABLE_RULE.match(rows[1]):
                raise ValueError("table without a header rule")
            blocks += [_table_bullet(_split_cells(row)) for row in rows[2:]]
        elif heading := _HEADING.match(line):
            if len(heading.group(1)) not in (3, 4):
                raise ValueError(f"unsupported heading level: {line.strip()[:40]!r}")
            flush_paragraph()
            bullet = None
            blocks.append(_block("heading_3", _inline(heading.group(2))))
        elif item := _BULLET.match(line):
            flush_paragraph()
            depth = len(item.group(1))
            rich_text = _inline(item.group(2))
            if depth == 0:
                bullet = _block("bulleted_list_item", rich_text)
                blocks.append(bullet)
                child_depth = 0
            elif bullet is not None and depth == (child_depth or depth):
                child_depth = depth
                child = _block("bulleted_list_item", rich_text)
                bullet["bulleted_list_item"].setdefault("children", []).append(child)
            else:
                raise ValueError(f"unsupported bullet nesting: {line.strip()[:40]!r}")
        elif line.startswith(" ") and bullet is not None:
            target = bullet["bulleted_list_item"]
            children = target.get("children")
            target = children[-1]["bulleted_list_item"] if children else target
            target["rich_text"] += _rich_text(" ") + _inline(line.strip())
        elif line.startswith(" "):
            raise ValueError(f"unsupported indented text: {line.strip()[:40]!r}")
        else:
            paragraph.append(line.strip())
    flush_paragraph()
    return blocks


def _plain(block: dict) -> str:
    rich_text = block.get(block["type"], {}).get("rich_text", [])
    return "".join(
        item.get("plain_text", item.get("text", {}).get("content", "")) for item in rich_text
    )


def _children(client, block_id: str) -> list[dict]:
    blocks, cursor = [], None
    while True:
        kwargs = {"block_id": block_id, "page_size": 100}
        if cursor:
            kwargs["start_cursor"] = cursor
        response = client.blocks.children.list(**kwargs)
        blocks += response["results"]
        if not response.get("has_more"):
            return blocks
        cursor = response["next_cursor"]


def _find_page(client, parent_id: str) -> str | None:
    for block in _children(client, parent_id):
        if block["type"] == "child_page" and block["child_page"]["title"] == HELP_PAGE_TITLE:
            return block["id"]
    return None


def _sections(client, page_id: str) -> dict[str, dict]:
    """Per H1 text: its last block id and the tier titles (H2) it holds.

    Sections and tiers are found by title alone, so a user H2 repeating a tier title hides that
    tier, and a repeated H1 merges into the first section."""
    sections: dict[str, dict] = {}
    current = None
    for block in _children(client, page_id):
        if block["type"] == "heading_1":
            current = sections.setdefault(_plain(block), {"last": block["id"], "titles": set()})
            continue
        if current is None:
            continue
        current["last"] = block["id"]
        if block["type"] == "heading_2":
            current["titles"].add(_plain(block))
    return sections


def _missing_tiers(sections: dict[str, dict], tiers: list[str]) -> dict[str, list[str]]:
    missing = {}
    for part in HELP_PARTS:
        titles = sections.get(HELP_HEADINGS[part], {}).get("titles", set())
        absent = [tier for tier in TIER_TITLES if tier in tiers and TIER_TITLES[tier] not in titles]
        if absent:
            missing[part] = absent
    return missing


def help_missing(client, parent_id: str, readme: str, tiers: list[str]) -> dict[str, list[str]]:
    """Part -> tiers whose H2 is absent from the Help page; `{}` when nothing is missing."""
    help_passages(readme)
    if unknown := [tier for tier in tiers if tier not in TIER_TITLES]:
        raise ValueError(f"unknown tiers: {', '.join(unknown)}")
    page_id = _find_page(client, parent_id)
    if page_id is None:
        return {part: list(tiers) for part in HELP_PARTS} if tiers else {}
    return _missing_tiers(_sections(client, page_id), tiers)


def _last_appended(client, page_id: str, response: dict, after: str, count: int) -> str:
    """The id of the last block just appended after `after`.

    The response is taken as the new blocks only when it holds exactly `count`; otherwise the
    page is listed again and the block `count` places after `after` is the last new one."""
    ids = [block["id"] for block in response["results"]]
    if len(ids) == count:
        return ids[-1]
    ids = [block["id"] for block in _children(client, page_id)]
    return ids[ids.index(after) + count]


def _insert_after(client, page_id: str, after: str, blocks: list[dict]) -> str:
    for start in range(0, len(blocks), _APPEND_LIMIT):
        chunk = blocks[start : start + _APPEND_LIMIT]
        response = client.blocks.children.append(block_id=page_id, children=chunk, after=after)
        after = _last_appended(client, page_id, response, after, len(chunk))
    return after


def ensure_help(
    client, parent_id: str, readme: str, tiers: list[str], help_page_id: str | None = None
) -> dict:
    """Make the `ISA Help` page hold every requested tier's passages; never touch a block.

    `help_page_id` is a page the caller just created: it is used as is, because listing the
    parent right after a create can lag and miss it."""
    passages = help_passages(readme)
    converted = {}
    for part in HELP_PARTS:
        for tier in tiers:
            try:
                converted[(part, tier)] = markdown_to_blocks(passages[(part, tier)])
            except ValueError as error:
                raise ValueError(f"README help passage {part}:{tier}: {error}") from error

    page_id = help_page_id or _find_page(client, parent_id)
    created = help_page_id is not None or page_id is None
    if page_id is None:
        page = client.pages.create(
            parent={"page_id": parent_id},
            properties={"title": {"title": _rich_text(HELP_PAGE_TITLE)}},
        )
        page_id = page["id"]

    sections = _sections(client, page_id)
    absent_headings = [
        _block("heading_1", _rich_text(HELP_HEADINGS[part]))
        for part in HELP_PARTS
        if HELP_HEADINGS[part] not in sections
    ]
    if absent_headings:
        response = client.blocks.children.append(block_id=page_id, children=absent_headings)
        new_ids = [block["id"] for block in response["results"]]
        if len(new_ids) == len(absent_headings):
            for block, new_id in zip(absent_headings, new_ids):
                heading = block["heading_1"]["rich_text"][0]["text"]["content"]
                sections[heading] = {"last": new_id, "titles": set()}
        else:
            sections = _sections(client, page_id)

    added: dict[str, list[str]] = {}
    for part, absent in _missing_tiers(sections, tiers).items():
        after = sections[HELP_HEADINGS[part]]["last"]
        for tier in absent:
            blocks = [_block("heading_2", _rich_text(TIER_TITLES[tier]))] + converted[(part, tier)]
            after = _insert_after(client, page_id, after, blocks)
        added[part] = absent
    return {"created": created, "added": added}
