import json

import pytest

from insta_save.destinations.knowledge_extract import ops as kb_ops
from insta_save.destinations.knowledge_extract.tree import Node, build_tree, classify, plain_text, render

REEL = "https://www.instagram.com/reel/AAA/"
POST = "https://www.instagram.com/p/BBB/"
PAGE_LINKS = {REEL, POST}

ITEMS = {
    "A": {
        "source_id": "A",
        "title": "Watercolour layering",
        "summary": "Paint light to dark in 3 coats",
        "ig_link": REEL,
    },
    "B": {
        "source_id": "B",
        "title": "Pricing advice",
        "summary": "Charge for your time",
        "ig_link": POST,
    },
}


def _span(text, url=None, bold=False):
    span = {"type": "text", "text": {"content": text}, "plain_text": text, "href": url}
    if bold:
        span["annotations"] = {"bold": True}
    return span


def _block(bid, btype, spans, children=None):
    block = {"id": bid, "type": btype, btype: {"rich_text": spans}}
    if children:
        block["children"] = children
    return block


def _heading(bid, text, level=2):
    return _block(bid, f"heading_{level}", [_span(text)])


def _tree(blocks, user_blocks=None):
    nodes = build_tree(blocks)
    classify(nodes, page_item_links=PAGE_LINKS, user_blocks=user_blocks or {})
    return nodes


def _page():
    return _tree(
        [
            _heading("h-paint", "Painting"),
            _block("u1", "bulleted_list_item", [_span("My own tip about brushes")]),
            _heading("h-biz", "Business"),
        ]
    )


def _reply(ops, skipped=()):
    return json.dumps({"ops": list(ops), "skipped": list(skipped)})


def _entry_op(item="A", under="h-paint", after=None, **extra):
    op = {
        "op": "add_entry",
        "item": item,
        "under": under,
        "after": after,
        "lead": "Watercolour layering",
        "watch": False,
        "points": [{"label": "How", "text": "light to dark"}],
    }
    op.update(extra)
    return op


def _parse(text, tree=None, item_ids=("A",)):
    return kb_ops.parse_placement(text, tree=tree or _page(), item_ids=set(item_ids))


def test_parse_placement_accepts_valid_reply():
    ops, skipped = _parse(_reply([_entry_op()]))
    assert [o["op"] for o in ops] == ["add_entry"] and skipped == []


def test_parse_placement_reads_a_fenced_reply():
    ops, _ = _parse("```json\n" + _reply([_entry_op()]) + "\n```")
    assert len(ops) == 1


@pytest.mark.parametrize("field", ["under", "after"])
def test_ops_reject_unknown_block_id(field):
    with pytest.raises(ValueError, match="unknown block"):
        _parse(_reply([_entry_op(**{field: "nope"})]))


def test_ops_reject_rewrite_of_user_text():
    op = {"op": "replace_text", "block": "u1", "text": "new"}
    with pytest.raises(ValueError, match="unknown op"):
        _parse(_reply([op]), item_ids=())


def test_merge_into_keeps_target_spans_as_prefix():
    tree = _page()
    op = {"op": "merge_into", "item": "A", "block": "u1", "detail": "use 3 coats"}
    before_spans = [dict(s) for s in tree[1].rich_text]
    out = kb_ops.apply_placement(tree, [op], ITEMS)
    merged = out[1]
    assert merged.rich_text[: len(before_spans)] == before_spans
    assert (
        plain_text(merged)
        == "My own tip about brushes — use 3 coats 🎬 Watch: Watercolour layering"
    )
    assert merged.rich_text[-1]["text"]["link"]["url"] == REEL
    assert plain_text(tree[1]) == "My own tip about brushes"  # input tree untouched


def test_merge_into_twin_appends_only_the_link():
    op = {"op": "merge_into", "item": "B", "block": "u1", "detail": None}
    out = kb_ops.apply_placement(_page(), [op], ITEMS)
    assert plain_text(out[1]) == "My own tip about brushes 🔗 Pricing advice"


def test_merge_into_on_a_non_text_block_is_refused():
    tree = _tree([{"id": "bk", "type": "bookmark", "bookmark": {"url": "https://x"}}])
    op = {"op": "merge_into", "item": "A", "block": "bk", "detail": None}
    with pytest.raises(ValueError, match="merge_into"):
        _parse(_reply([op]), tree=tree)


def test_parse_rejects_item_missing_and_item_twice():
    with pytest.raises(ValueError, match="not placed or skipped"):
        _parse(_reply([_entry_op()]), item_ids=("A", "B"))
    with pytest.raises(ValueError, match="more than once"):
        _parse(_reply([_entry_op(), _entry_op()]))
    with pytest.raises(ValueError, match="unknown item"):
        _parse(_reply([_entry_op(item="Z")]))


def test_skipped_item_counts_as_accounted_for():
    ops, skipped = _parse(
        _reply([_entry_op()], [{"id": "B", "reason": "just a cover"}]), item_ids=("A", "B")
    )
    assert skipped == [{"id": "B", "reason": "just a cover"}]


def test_ref_heading_can_parent_entry():
    heading = {
        "op": "add_heading",
        "ref": "h1",
        "level": 2,
        "under": None,
        "after": "u1",
        "text": "6.4 Certification",
    }
    ops, _ = _parse(_reply([heading, _entry_op(under="h1")]))
    out = kb_ops.apply_placement(_page(), ops, ITEMS)
    texts = [plain_text(n) for n in out]
    assert texts[:4] == [
        "Painting",
        "My own tip about brushes",
        "6.4 Certification",
        "Watercolour layering 🔗 Watercolour layering",
    ]


def test_ref_used_before_defined_is_refused():
    with pytest.raises(ValueError, match="unknown block"):
        _parse(_reply([_entry_op(under="h1")]))


def test_entry_files_at_the_end_of_its_heading_section():
    out = kb_ops.apply_placement(_page(), [_entry_op()], ITEMS)
    assert [plain_text(n) for n in out] == [
        "Painting",
        "My own tip about brushes",
        "Watercolour layering 🔗 Watercolour layering",
        "Business",
    ]
    assert out[2].provenance == "isa" and out[2].id is None


def test_entry_after_a_named_block_goes_right_after_it():
    heading = {
        "op": "add_heading",
        "ref": "h1",
        "level": 3,
        "under": "h-paint",
        "after": "h-paint",
        "text": "Sub",
    }
    out = kb_ops.apply_placement(_page(), [heading], ITEMS)
    assert [plain_text(n) for n in out][:2] == ["Painting", "Sub"]


def test_after_a_nested_child_files_after_its_top_level_block():
    tree = _tree(
        [
            _heading("h-paint", "Painting"),
            _block(
                "e1",
                "bulleted_list_item",
                [_span("Entry "), _span("t", REEL)],
                children=[_block("c1", "bulleted_list_item", [_span("How: light to dark")])],
            ),
            _heading("h-biz", "Business"),
        ]
    )
    out = kb_ops.apply_placement(tree, [_entry_op(item="B", after="c1")], ITEMS)
    assert [plain_text(n) for n in out][:3] == [
        "Painting",
        "Entry t",
        "Watercolour layering 🔗 Pricing advice",
    ]


def test_parse_ignores_text_after_the_json_object():
    ops, _ = _parse(_reply([_entry_op()]) + "\n\nNote: {the item above} is done.")
    assert len(ops) == 1


def test_entry_blocks_shape():
    block = kb_ops.entry_blocks(
        ITEMS["A"],
        {
            "lead": "Layering",
            "watch": False,
            "points": [
                {"label": "How", "text": "light to dark"},
                {"label": "Steps", "steps": ["wet paper", "first wash"]},
            ],
        },
    )
    assert block["type"] == "bulleted_list_item"
    spans = block["bulleted_list_item"]["rich_text"]
    assert spans[0] == {
        "type": "text",
        "text": {"content": "Layering"},
        "annotations": {"bold": True},
    }
    assert spans[1]["text"]["content"] == " 🔗 "
    assert spans[2] == {
        "type": "text",
        "text": {"content": "Watercolour layering", "link": {"url": REEL}},
    }
    how, steps = block["children"]
    assert how["bulleted_list_item"]["rich_text"][0]["text"]["content"] == "How:"
    assert how["bulleted_list_item"]["rich_text"][0]["annotations"] == {"bold": True}
    assert how["bulleted_list_item"]["rich_text"][1]["text"]["content"] == " light to dark"
    assert steps["bulleted_list_item"]["rich_text"][0]["text"]["content"] == "Steps:"
    assert [c["type"] for c in steps["children"]] == ["numbered_list_item"] * 2
    assert (
        steps["children"][1]["numbered_list_item"]["rich_text"][0]["text"]["content"]
        == "first wash"
    )


def test_reel_link_uses_watch_glue():
    block = kb_ops.entry_blocks(ITEMS["A"], {"lead": "Layering", "watch": True, "points": []})
    glue = block["bulleted_list_item"]["rich_text"][1:-1]
    assert "".join(s["text"]["content"] for s in glue) == " 🎬 Watch: "
    assert glue[1]["annotations"] == {"bold": True}


def test_pointer_block_carries_its_link():
    block = kb_ops.pointer_block(ITEMS["B"], {"text": "Pricing advice lives here"})
    spans = block["bulleted_list_item"]["rich_text"]
    assert spans[0]["text"]["content"] == "Pricing advice lives here"
    assert spans[-1]["text"]["link"]["url"] == POST


def test_table_block_shape():
    cell = lambda t: [{"type": "text", "text": {"content": t}}]
    block = kb_ops.table_block(["A", "B"], [[cell("1"), cell("2")]])
    assert block["table"]["table_width"] == 2 and block["table"]["has_column_header"] is True
    assert [r["type"] for r in block["children"]] == ["table_row", "table_row"]


def _entry_tree():
    entry = kb_ops.entry_blocks(
        ITEMS["A"],
        {"lead": "Site", "watch": False, "points": [{"label": "Cost", "text": "3 coats"}]},
    )
    nodes = build_tree([_heading("h-paint", "Painting")])
    entry_node = build_tree(
        [{"id": "e1", **entry, "children": [{"id": "e1c", **entry["children"][0]}]}]
    )
    nodes.extend(entry_node)
    classify(nodes, page_item_links=PAGE_LINKS, user_blocks={})
    return nodes


def _table_reply(cells, under="h-paint"):
    return json.dumps(
        {
            "tables": [
                {
                    "under": under,
                    "after": None,
                    "columns": ["Site", "Cost", "IG link"],
                    "rows": [{"from": "e1", "cells": cells}],
                }
            ],
            "widen": [],
        }
    )


def test_table_ig_cell_built_from_item_not_model():
    tree = _entry_tree()
    tables = kb_ops.parse_tables(
        _table_reply(["Site", "3 coats", "http://evil.example"]), tree=tree, widen_tables=set()
    )
    out = kb_ops.apply_tables(tree, tables, ITEMS)
    table = [n for n in out if n.type == "table"][0]
    last_cell = table.children[1].raw["table_row"]["cells"][-1]
    assert last_cell[0]["text"]["content"] == "Watercolour layering"
    assert last_cell[0]["text"]["link"]["url"] == REEL
    assert "e1" not in [n.id for n in out]
    assert render(out).splitlines()[1].startswith("| Site | Cost | IG link |")


def test_apply_tables_refuses_fact_loss():
    tree = _entry_tree()
    tables = kb_ops.parse_tables(_table_reply(["Site", "cheap"]), tree=tree, widen_tables=set())
    after = kb_ops.apply_tables(tree, tables, ITEMS)
    problems = kb_ops.ops_violations(tree, after, widen_tables=set(), items=ITEMS)
    assert problems and "e1" in problems[0] and "3" in problems[0]


def test_converting_an_entry_with_every_fact_kept_is_clean():
    tree = _entry_tree()
    tables = kb_ops.parse_tables(
        _table_reply(["Site", "3 coats", ""]), tree=tree, widen_tables=set()
    )
    after = kb_ops.apply_tables(tree, tables, ITEMS)
    assert kb_ops.ops_violations(tree, after, widen_tables=set(), items=ITEMS) == []


def test_parse_tables_refuses_a_user_entry():
    tree = _page()
    reply = _table_reply(["u", "v"]).replace('"e1"', '"u1"')
    with pytest.raises(ValueError, match="not ISA"):
        kb_ops.parse_tables(reply, tree=tree, widen_tables=set())


def test_parse_tables_refuses_unlisted_widen():
    tree = _tree([{"id": "t1", "type": "table", "table": {"table_width": 1}, "children": []}])
    reply = json.dumps({"tables": [], "widen": [{"table": "t1", "columns": ["a"], "rows": []}]})
    with pytest.raises(ValueError, match="widen"):
        kb_ops.parse_tables(reply, tree=tree, widen_tables=set())


def test_ungrounded_number_in_new_entry_is_violation():
    ops = [_entry_op(points=[{"label": "Cost", "text": "costs 99 dollars"}])]
    after = kb_ops.apply_placement(_page(), ops, ITEMS)
    problems = kb_ops.ops_violations(_page(), after, widen_tables=set(), items=ITEMS)
    assert problems and "99" in problems[0]


def test_grounded_entry_passes_every_check():
    after = kb_ops.apply_placement(
        _page(), [_entry_op(points=[{"label": "Coats", "text": "3"}])], ITEMS
    )
    assert kb_ops.ops_violations(_page(), after, widen_tables=set(), items=ITEMS) == []


def test_ungrounded_number_in_a_merge_detail_is_violation():
    op = {"op": "merge_into", "item": "A", "block": "u1", "detail": "takes 45 minutes"}
    before = _page()
    after = kb_ops.apply_placement(before, [op], ITEMS)
    problems = kb_ops.ops_violations(before, after, widen_tables=set(), items=ITEMS)
    assert problems and "45" in problems[0]


def test_add_row_only_on_isa_or_widened_table():
    rows = [
        {"id": "r1", "type": "table_row", "table_row": {"cells": [[_span("x", REEL)]]}},
    ]
    tree = _tree([{"id": "t1", "type": "table", "table": {"table_width": 1}, "children": rows}])
    op = {"op": "add_row", "item": "B", "table": "t1", "cells": ["new"]}
    out = kb_ops.apply_placement(tree, [op], ITEMS)
    assert len(out[0].children) == 2
    assert out[0].children[1].raw["table_row"]["cells"][-1][0]["text"]["link"]["url"] == POST
    user_rows = [{"id": "r2", "type": "table_row", "table_row": {"cells": [[_span("mine")]]}}]
    user_tree = _tree(
        [{"id": "t2", "type": "table", "table": {"table_width": 1}, "children": user_rows}]
    )
    with pytest.raises(ValueError, match="add_row"):
        kb_ops.parse_placement(
            _reply([{"op": "add_row", "item": "B", "table": "t2", "cells": ["n"]}]),
            tree=user_tree,
            item_ids={"B"},
        )


def test_add_row_on_a_widen_listed_user_table_is_allowed():
    rows = [{"id": "r2", "type": "table_row", "table_row": {"cells": [[_span("mine")]]}}]
    tree = _tree([{"id": "t2", "type": "table", "table": {"table_width": 1}, "children": rows}])
    ops, _ = kb_ops.parse_placement(
        _reply([{"op": "add_row", "item": "B", "table": "t2", "cells": ["n"]}]),
        tree=tree,
        item_ids={"B"},
        widen_tables={"t2"},
    )
    assert len(ops) == 1


def test_a_converted_entrys_own_facts_count_as_grounded():
    entry = kb_ops.entry_blocks(
        ITEMS["A"],
        {"lead": "Site", "watch": False, "points": [{"label": "Cost", "text": "5 steps"}]},
    )
    nodes = build_tree(
        [
            _heading("h-paint", "Painting"),
            {"id": "e1", **entry, "children": [{"id": "e1c", **entry["children"][0]}]},
        ]
    )
    classify(nodes, page_item_links=PAGE_LINKS, user_blocks={})
    tables = kb_ops.parse_tables(_table_reply(["Site", "5 steps"]), tree=nodes, widen_tables=set())
    after = kb_ops.apply_tables(nodes, tables, ITEMS)
    assert kb_ops.ops_violations(nodes, after, widen_tables=set(), items=ITEMS) == []


def _utf16(text):
    return len(text.encode("utf-16-le")) // 2


def test_write_block_nests_children_and_converts_read_spans():
    read_span = {
        "type": "text",
        "text": {"content": "hi", "link": {"url": REEL}},
        "annotations": {"bold": True, "italic": False},
        "plain_text": "hi",
        "href": REEL,
    }
    block = _block(
        "x", "bulleted_list_item", [read_span], [_block("y", "paragraph", [_span("kid")])]
    )
    node = build_tree([block])[0]
    out = kb_ops.write_block(node)
    assert out == {
        "type": "bulleted_list_item",
        "bulleted_list_item": {
            "rich_text": [
                {
                    "type": "text",
                    "text": {"content": "hi", "link": {"url": REEL}},
                    "annotations": {"bold": True, "italic": False},
                }
            ],
            "children": [
                {
                    "type": "paragraph",
                    "paragraph": {"rich_text": [{"type": "text", "text": {"content": "kid"}}]},
                }
            ],
        },
    }


def test_write_block_puts_table_rows_under_the_table_body():
    node = build_tree([kb_ops.table_block(["A", "B"], [[[], []]])])[0]
    out = kb_ops.write_block(node)
    assert out["table"]["table_width"] == 2
    assert [r["type"] for r in out["table"]["children"]] == ["table_row", "table_row"]


def test_write_block_splits_a_span_over_the_text_limit():
    long_text = "é" * 1000 + "😀" * 900  # 1000 + 1800 UTF-16 units
    node = build_tree([_block("x", "paragraph", [_span(long_text, REEL)])])[0]
    spans = kb_ops.write_block(node)["paragraph"]["rich_text"]
    assert "".join(s["text"]["content"] for s in spans) == long_text
    assert all(_utf16(s["text"]["content"]) <= 1900 for s in spans) and len(spans) == 2
    assert all(s["text"]["link"]["url"] == REEL for s in spans)


def test_write_spans_is_the_converter_for_an_update():
    spans = kb_ops.write_spans([_span("a"), _span("b", REEL, bold=True)])
    assert spans[1] == {
        "type": "text",
        "text": {"content": "b", "link": {"url": REEL}},
        "annotations": {"bold": True},
    }


def _heading_op(ref, text, level=2, after="h-biz"):
    return {
        "op": "add_heading",
        "ref": ref,
        "level": level,
        "under": None,
        "after": after,
        "text": text,
    }


def _placed_problems(ops):
    parsed, _ = _parse(_reply(ops), item_ids=tuple({o["item"] for o in ops if "item" in o}))
    tree = _page()
    after = kb_ops.apply_placement(tree, parsed, ITEMS)
    return kb_ops.ops_violations(tree, after, widen_tables=set(), items=ITEMS)


def test_a_new_heading_with_nothing_under_it_is_refused():
    problems = _placed_problems(
        [
            _heading_op("h1", "6.1 Hardening"),
            _heading_op("h2", "6.2 Gateways", after="h1"),
            _entry_op(under="h2"),
        ]
    )
    assert len(problems) == 1 and "6.1 Hardening" in problems[0] and "6.2" not in problems[0]


def test_a_new_heading_holding_an_entry_is_clean():
    assert _placed_problems([_heading_op("h1", "6.4 Certification"), _entry_op(under="h1")]) == []


def test_a_level_one_heading_holding_only_a_filled_subheading_is_clean():
    ops = [
        _heading_op("h1", "Pencil and paper", level=1),
        _heading_op("h2", "Fundamentals", level=2, after="h1"),
        _entry_op(under="h2"),
    ]
    assert _placed_problems(ops) == []


def test_a_level_one_heading_holding_only_an_empty_subheading_is_refused():
    ops = [
        _heading_op("h1", "Pencil and paper", level=1),
        _heading_op("h2", "Fundamentals", after="h1"),
    ]
    problems = _placed_problems(ops)
    assert {p for p in problems if "Pencil" in p or "Fundamentals" in p} and len(problems) == 2


def test_an_existing_empty_heading_is_not_this_checks_business():
    assert _placed_problems([_entry_op()]) == []


def test_parse_tables_refuses_a_sub_point_that_carries_no_item_link():
    reply = _table_reply(["Site", "3 coats"]).replace('"e1"', '"e1c"')
    with pytest.raises(ValueError, match="e1c.*no item link"):
        kb_ops.parse_tables(reply, tree=_entry_tree(), widen_tables=set())
