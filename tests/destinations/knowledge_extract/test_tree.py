import pytest

from insta_save.destinations.knowledge_extract import tree
from insta_save.destinations.knowledge_extract.tree import Node, build_tree, item_links, normalise, plain_text, render


def _span(text, *, url=None, bold=False):
    span = {
        "type": "text",
        "text": {"content": text, "link": {"url": url} if url else None},
        "annotations": {"bold": bold},
        "plain_text": text,
        "href": url,
    }
    return span


def _block(btype, spans=(), *, bid="b", children=None, **extra):
    body = {"rich_text": list(spans), **extra}
    block = {"id": bid, "type": btype, btype: body, "has_children": bool(children)}
    if children is not None:
        block["children"] = children
    return block


def test_build_tree_attaches_children_and_strips_nulls():
    block = _block(
        "bulleted_list_item",
        [_span("lead")],
        bid="p",
        children=[_block("bulleted_list_item", [_span("kid")], bid="c")],
    )
    block["icon"] = None
    block["bulleted_list_item"]["icon"] = None
    [node] = build_tree([block])
    assert "icon" not in node.raw and "icon" not in node.raw["bulleted_list_item"]
    assert "children" not in node.raw
    assert [c.id for c in node.children] == ["c"]
    assert node.children[0].raw["bulleted_list_item"]["rich_text"][0]["text"] == {"content": "kid"}
    assert node.provenance is None


def test_render_nested_bullets_and_table():
    lead = _block(
        "bulleted_list_item",
        [
            _span("Layering", bold=True),
            _span(" "),
            _span("title", url="https://instagram.com/p/A/"),
        ],
        children=[
            _block("bulleted_list_item", [_span("How: light to dark")]),
            _block("bulleted_list_item", [_span("Steps")]),
        ],
    )
    table = {
        "id": "t",
        "type": "table",
        "table": {"table_width": 2, "has_column_header": True},
        "has_children": True,
        "children": [
            {"id": "r1", "type": "table_row", "table_row": {"cells": [[_span("A")], [_span("B")]]}},
            {"id": "r2", "type": "table_row", "table_row": {"cells": [[_span("1")], [_span("2")]]}},
        ],
    }
    head = _block("heading_2", [_span("Tools")])
    assert render(build_tree([head, lead, table])) == (
        "## Tools\n"
        "- **Layering** [title](https://instagram.com/p/A/)\n"
        "  - How: light to dark\n"
        "  - Steps\n"
        "| A | B |\n"
        "| --- | --- |\n"
        "| 1 | 2 |"
    )


def test_render_non_text_blocks():
    nodes = build_tree(
        [
            {"id": "x", "type": "bookmark", "bookmark": {"url": "https://x", "caption": []}},
            {"id": "y", "type": "image", "image": {"type": "external"}},
            _block("toggle", [_span("more")]),
        ]
    )
    assert render(nodes) == "[bookmark: https://x]\n[image]\n[toggle] more"


def test_normalise_ignores_span_split():
    one = build_tree([_block("paragraph", [_span("ab")], bid="1")])
    two = build_tree([_block("paragraph", [_span("a"), _span("b")], bid="2")])
    assert normalise(one) == normalise(two)
    other = build_tree([_block("paragraph", [_span("ac")])])
    assert normalise(one) != normalise(other)


def test_item_links_finds_reel_and_p_only():
    node = build_tree(
        [
            _block(
                "paragraph",
                [
                    _span("a", url="https://www.instagram.com/reel/X/"),
                    _span("b", url="https://www.instagram.com/p/Y/?x=1"),
                    _span("c", url="https://www.instagram.com/name/"),
                ],
            )
        ]
    )[0]
    assert item_links(node) == [
        "https://www.instagram.com/reel/X/",
        "https://www.instagram.com/p/Y/?x=1",
    ]


def test_plain_text_falls_back_to_text_content():
    node = Node(
        id=None,
        type="paragraph",
        rich_text=[{"type": "text", "text": {"content": "built"}}],
        children=[],
        raw={},
    )
    assert plain_text(node) == "built"


def test_content_region_starts_at_first_heading_1():
    nodes = build_tree(
        [
            _block("table_of_contents", bid="toc"),
            _block("heading_1", [_span("Tips")], bid="h"),
            _block("paragraph", [_span("x")], bid="p"),
        ]
    )
    assert [n.id for n in tree.content_region(nodes)] == ["h", "p"]


def test_content_region_of_a_page_with_no_heading_1_is_the_whole_page():
    nodes = build_tree(
        [_block("paragraph", [_span("x")], bid="p"), _block("heading_2", [_span("y")], bid="h2")]
    )
    assert [n.id for n in tree.content_region(nodes)] == ["p", "h2"]
    assert tree.content_region([]) == []


def test_content_region_refuses_quick_access_h1():
    nodes = build_tree([_block("heading_1", [_span("🔗 Quick Access")])])
    with pytest.raises(RuntimeError, match="Quick Access"):
        tree.content_region(nodes)


def test_tree_survives_a_json_round_trip_with_provenance():
    import json

    from insta_save.destinations.knowledge_extract.tree import tree_from_json, tree_to_json

    block = {
        "id": "a",
        "type": "bulleted_list_item",
        "bulleted_list_item": {"rich_text": [{"type": "text", "text": {"content": "x"}}]},
        "children": [{"id": "b", "type": "paragraph", "paragraph": {"rich_text": []}}],
    }
    nodes = build_tree([block])
    nodes[0].provenance = "user"
    nodes[0].user_prefix = 1
    back = tree_from_json(json.loads(json.dumps(tree_to_json(nodes))))
    assert back == nodes
    assert back[0].rich_text is back[0].raw["bulleted_list_item"]["rich_text"]
