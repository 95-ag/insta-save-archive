from pathlib import Path

import pytest

from insta_save.setup.help import (
    HELP_HEADINGS,
    HELP_PARTS,
    TIER_TITLES,
    ensure_help,
    help_missing,
    help_passages,
    markdown_to_blocks,
)

README = (Path(__file__).resolve().parents[2] / "README.md").read_text(encoding="utf-8")


def _fake_passages(tag="x"):
    out = []
    for part in HELP_PARTS:
        for tier in TIER_TITLES:
            out.append(
                f"<!-- help:{part}:{tier} -->\n### {part} {tier} {tag}\n\nBody of {part}.\n<!-- /help -->"
            )
    return "\n\n".join(out)


class FakeClient:
    """In-memory Notion: one parent with an optional child page; records every write."""

    def __init__(self, response_mode="appended", page_size=100):
        self.response_mode = response_mode
        self.page_size = page_size
        self.calls = []
        self.blocks_by_parent = {"parent": []}
        self._count = 0
        self.blocks = self
        self.children = self
        self.pages = self

    def _new_id(self):
        self._count += 1
        return f"id{self._count}"

    def _store(self, block):
        stored = {"id": self._new_id(), "type": block["type"]}
        body = dict(block[block["type"]])
        body["rich_text"] = [
            {"plain_text": item["text"]["content"], **item} for item in body["rich_text"]
        ]
        stored[block["type"]] = body
        return stored

    def create(self, parent, properties):
        self.calls.append(("create", parent))
        page_id = self._new_id()
        title = properties["title"]["title"][0]["text"]["content"]
        self.blocks_by_parent[page_id] = []
        self.blocks_by_parent[parent["page_id"]].append(
            {"id": page_id, "type": "child_page", "child_page": {"title": title}}
        )
        return {"id": page_id}

    def list(self, block_id, page_size=100, start_cursor=None):
        everything = self.blocks_by_parent[block_id]
        start = int(start_cursor or 0)
        window = everything[start : start + self.page_size]
        more = start + self.page_size < len(everything)
        return {"results": window, "has_more": more, "next_cursor": str(start + self.page_size)}

    def append(self, block_id, children, after=None):
        assert len(children) <= 100
        self.calls.append(("append", block_id, after, len(children)))
        siblings = self.blocks_by_parent[block_id]
        position = len(siblings) if after is None else [b["id"] for b in siblings].index(after) + 1
        stored = [self._store(child) for child in children]
        siblings[position:position] = stored
        if self.response_mode == "appended":
            return {"results": stored}
        return {"results": list(siblings)}

    def add_user_paragraph(self, page_id, after_text):
        siblings = self.blocks_by_parent[page_id]
        index = next(i for i, b in enumerate(siblings) if _text(b) == after_text)
        # the user's own paragraph sits at the end of the section that follows `after_text`
        end = index + 1
        while end < len(siblings) and siblings[end]["type"] != "heading_1":
            end += 1
        block = self._store(
            {"type": "paragraph", "paragraph": {"rich_text": [{"text": {"content": "mine"}}]}}
        )
        siblings.insert(end, block)
        return block["id"]


def _text(block):
    return "".join(i["plain_text"] for i in block[block["type"]]["rich_text"])


def _page_texts(client):
    page_id = next(k for k in client.blocks_by_parent if k != "parent")
    return [(b["type"], _text(b)) for b in client.blocks_by_parent[page_id]]


def test_help_passages_reads_all_sixteen_pairs_of_the_real_readme():
    passages = help_passages(README)
    assert set(passages) == {(p, t) for p in HELP_PARTS for t in TIER_TITLES}
    assert all(text.strip() for text in passages.values())


def test_help_passages_names_a_missing_pair():
    with pytest.raises(ValueError, match="run:meals"):
        help_passages(_fake_passages().replace("<!-- help:run:meals -->", "<!-- help:xx:meals -->"))


def test_every_real_passage_converts_and_holds_no_anchor_link():
    for (part, tier), text in help_passages(README).items():
        assert "](#" not in text, (part, tier)
        assert markdown_to_blocks(text), (part, tier)


def test_markdown_constructs_become_blocks():
    text = (
        "### Title\n\n"
        "#### Smaller\n\n"
        "Para with `code`, **bold** and [a link](https://x.test/p) plus [local](#anchor).\n"
        "continued line.\n\n"
        "- first\n  - nested **b**\n- second\n\n"
        "```bash\nisa run\n```\n\n"
        "```\nplain\n```\n\n"
        "| Key | What |\n|---|---|\n| `a` | one \\| two |\n| b | x | y |\n"
    )
    blocks = markdown_to_blocks(text)
    assert [b["type"] for b in blocks] == [
        "heading_3",
        "heading_3",
        "paragraph",
        "bulleted_list_item",
        "bulleted_list_item",
        "code",
        "code",
        "bulleted_list_item",
        "bulleted_list_item",
    ]
    paragraph = blocks[2]["paragraph"]["rich_text"]
    assert paragraph[1]["annotations"]["code"] and paragraph[1]["text"]["content"] == "code"
    assert paragraph[3]["annotations"]["bold"]
    link = next(i for i in paragraph if i["text"]["content"] == "a link")
    assert link["text"]["link"]["url"] == "https://x.test/p"
    local = next(i for i in paragraph if i["text"]["content"] == "local")
    assert "link" not in local["text"]
    assert paragraph[-1]["text"]["content"].endswith(" continued line.")
    nested = blocks[3]["bulleted_list_item"]["children"][0]["bulleted_list_item"]["rich_text"]
    assert nested[-1]["annotations"]["bold"]
    assert blocks[5]["code"]["language"] == "bash"
    assert blocks[6]["code"]["language"] == "plain text"
    row = blocks[7]["bulleted_list_item"]["rich_text"]
    assert row[0]["annotations"]["code"]
    assert "".join(i["text"]["content"] for i in row) == "a — one | two"
    assert "".join(i["text"]["content"] for i in blocks[8]["bulleted_list_item"]["rich_text"]) == (
        "b — x · y"
    )


@pytest.mark.parametrize(
    "text",
    [
        "1. numbered",
        "> quote",
        "## second level",
        "- a\n    - b\n      - c",
        "```\nopen",
        "| a |\n| b |",
        "- a\n    ```\n    x\n    ```",
        "an *it* word",
        "an _it_ word",
        "see <https://x.y>",
        "a <b>x</b>",
    ],
)
def test_outside_the_subset_raises(text):
    with pytest.raises(ValueError):
        markdown_to_blocks(text)


def test_long_text_is_split_not_truncated():
    emoji = "😀" * 1500
    blocks = markdown_to_blocks(emoji)
    pieces = [i["text"]["content"] for i in blocks[0]["paragraph"]["rich_text"]]
    assert "".join(pieces) == emoji
    assert all(sum(2 if ord(c) > 0xFFFF else 1 for c in p) <= 2000 for p in pieces)
    assert len(pieces) == 2


def test_ensure_help_grows_in_place():
    client = FakeClient()
    readme = _fake_passages()

    first = ensure_help(client, "parent", readme, ["archive"])
    assert first == {"created": True, "added": {p: ["archive"] for p in HELP_PARTS}}
    texts = _page_texts(client)
    assert [t for k, t in texts if k == "heading_1"] == [HELP_HEADINGS[p] for p in HELP_PARTS]
    assert [t for k, t in texts if k == "heading_2"] == ["Archive"] * 4

    page_id = next(k for k in client.blocks_by_parent if k != "parent")
    client.add_user_paragraph(page_id, HELP_HEADINGS["run"])
    client.calls.clear()
    second = ensure_help(client, "parent", readme, ["archive", "meals"])
    assert second == {"created": False, "added": {p: ["meals"] for p in HELP_PARTS}}
    texts = _page_texts(client)
    run_section = texts[texts.index(("heading_1", HELP_HEADINGS["run"])) :][:7]
    assert [t for _, t in run_section[:6]] == [
        HELP_HEADINGS["run"],
        "Archive",
        "run archive x",
        "Body of run.",
        "mine",
        "Meal Planning",
    ]
    user_id = next(b["id"] for b in client.blocks_by_parent[page_id] if _text(b) == "mine")
    run_appends = [c for c in client.calls if c[0] == "append"]
    assert run_appends[0][2] == user_id

    client.calls.clear()
    assert ensure_help(client, "parent", readme, ["archive", "meals"]) == {
        "created": False,
        "added": {},
    }
    assert not [c for c in client.calls if c[0] in ("append", "create")]


@pytest.mark.parametrize("mode", ["appended", "all"])
def test_ensure_help_chunks_at_one_hundred_and_orders_blocks(mode):
    client = FakeClient(response_mode=mode, page_size=7)
    big = "\n".join(f"- item {i}" for i in range(250))
    readme = _fake_passages().replace("Body of run.\n<!-- /help -->", big + "\n<!-- /help -->", 1)
    ensure_help(client, "parent", readme, ["archive"])
    sizes = [c[3] for c in client.calls if c[0] == "append" and c[2] is not None]
    assert max(sizes) == 100 and 100 in sizes
    texts = _page_texts(client)
    bullets = [t for k, t in texts if k == "bulleted_list_item"]
    assert bullets == [f"item {i}" for i in range(250)]
    start = texts.index(("heading_1", HELP_HEADINGS["run"]))
    assert texts[start + 1] == ("heading_2", "Archive")
    assert texts[start + 2] == ("heading_3", "run archive x")
    assert texts[start + 3 + 250][0] == "heading_1"


def test_ensure_help_names_the_bad_passage_before_writing():
    client = FakeClient()
    readme = _fake_passages().replace("Body of use.", "1. numbered", 1)
    with pytest.raises(ValueError, match="use:archive"):
        ensure_help(client, "parent", readme, ["archive"])
    assert not client.calls


def test_ensure_help_names_the_passage_with_inline_markup():
    readme = _fake_passages().replace("Body of errors.", "an *it* word", 1)
    with pytest.raises(ValueError, match=r"errors:archive.*unsupported inline markup"):
        ensure_help(FakeClient(), "parent", readme, ["archive"])


def test_help_missing():
    client = FakeClient()
    readme = _fake_passages()
    assert help_missing(client, "parent", readme, ["archive"]) == {
        p: ["archive"] for p in HELP_PARTS
    }
    assert help_missing(client, "parent", readme, []) == {}
    ensure_help(client, "parent", readme, ["archive"])
    assert help_missing(client, "parent", readme, ["archive"]) == {}
    assert help_missing(client, "parent", readme, ["archive", "research"]) == {
        p: ["research"] for p in HELP_PARTS
    }


def test_snake_case_and_lone_asterisk_are_plain_text():
    blocks = markdown_to_blocks("use my_var_name and 2 * 3")
    assert blocks[0]["paragraph"]["rich_text"][0]["text"]["content"] == "use my_var_name and 2 * 3"


def test_tiers_are_inserted_in_the_page_order_whatever_the_request_order():
    client = FakeClient()
    result = ensure_help(client, "parent", _fake_passages(), ["research", "archive"])
    assert result["added"]["run"] == ["archive", "research"]
    texts = [t for k, t in _page_texts(client) if k == "heading_2"]
    assert texts[:2] == ["Archive", "Biz Research Log"]


def test_help_missing_rejects_an_unknown_tier():
    with pytest.raises(ValueError, match="nope"):
        help_missing(FakeClient(), "parent", _fake_passages(), ["nope"])


def test_ensure_help_uses_the_given_page_without_listing_the_parent():
    client = FakeClient()
    client.blocks_by_parent["made"] = []
    result = ensure_help(client, "parent", _fake_passages(), ["archive"], help_page_id="made")
    assert result["created"] is True
    assert not any(call[0] == "create" for call in client.calls)
    assert client.blocks_by_parent["made"]
    assert client.blocks_by_parent["parent"] == []
