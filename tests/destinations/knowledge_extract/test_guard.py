import copy
import json
import logging

import pytest

from insta_save.destinations.knowledge_extract import guard
from insta_save.destinations.knowledge_extract.guard import GuardEntry, load_user_blocks
from insta_save.destinations.knowledge_extract.tree import Node, build_tree, classify, text_sha256

IG = "https://www.instagram.com/reel/AAA/"
IG_OTHER = "https://www.instagram.com/reel/ZZZ/"
PAGE_LINKS = {IG, "https://www.instagram.com/p/BBB/"}


def _span(text, url=None):
    return {"type": "text", "text": {"content": text}, "plain_text": text, "href": url}


def _bullet(bid, spans, children=None):
    block = {"id": bid, "type": "bulleted_list_item", "bulleted_list_item": {"rich_text": spans}}
    if children:
        block["children"] = children
    return block


def _para(bid, spans):
    return {"id": bid, "type": "paragraph", "paragraph": {"rich_text": spans}}


def _heading(bid, text, level=2):
    return {"id": bid, "type": f"heading_{level}", f"heading_{level}": {"rich_text": [_span(text)]}}


def _entry(bid, text, kind="yours", prefix=None):
    return GuardEntry(id=bid, kind=kind, sha256=text_sha256(text), user_prefix_chars=prefix)


def _run(blocks, user_blocks=None):
    nodes = build_tree(blocks)
    classify(nodes, page_item_links=PAGE_LINKS, user_blocks=user_blocks or {})
    return nodes


def test_listed_block_is_users_even_with_item_link():
    text = "mine see it"
    nodes = _run([_bullet("a", [_span("mine "), _span("see it", IG)])], {"a": _entry("a", text)})
    assert nodes[0].provenance == "user"


def test_unlisted_text_without_item_link_is_users():
    nodes = _run([_bullet("a", [_span("written after the guard file was made")])])
    assert nodes[0].provenance == "user"


def test_foreign_ig_link_does_not_make_block_isa():
    nodes = _run([_bullet("a", [_span("saw this "), _span("reel", IG_OTHER)])])
    assert nodes[0].provenance == "user"


def test_item_link_of_this_page_makes_block_isa():
    nodes = _run([_bullet("a", [_span("Lead "), _span("Title", IG)])])
    assert nodes[0].provenance == "isa"


def test_link_match_ignores_query_and_slash():
    nodes = _run([_bullet("a", [_span("t", "https://instagram.com/reel/AAA?igsh=1")])])
    assert nodes[0].provenance == "isa"


def test_children_of_isa_entry_are_isa():
    nodes = _run(
        [
            _bullet(
                "a",
                [_span("Lead", IG)],
                [_bullet("c", [_span("How: x")], [_bullet("g", [_span("y")])])],
            )
        ]
    )
    child = nodes[0].children[0]
    assert child.provenance == "isa" and child.children[0].provenance == "isa"


def test_listed_child_under_isa_entry_stays_users():
    nodes = _run(
        [_bullet("a", [_span("Lead", IG)], [_bullet("c", [_span("my note")])])],
        {"c": _entry("c", "my note")},
    )
    assert nodes[0].provenance == "isa" and nodes[0].children[0].provenance == "user"


def test_consolidated_section_is_isa_in_full():
    nodes = _run(
        [
            _heading("h", "Tips"),
            _bullet("b1", [_span("ISA prose bullet")]),
            _bullet("b2", [_span("another")]),
            _bullet("b3", [_span("the user's own")]),
            _para(
                "p",
                [
                    _span("🔗 "),
                    _span("A", IG),
                    _span(" · "),
                    _span("B", "https://instagram.com/p/BBB/"),
                ],
            ),
        ],
        {"b3": _entry("b3", "the user's own")},
    )
    assert [n.provenance for n in nodes] == ["user", "isa", "isa", "user", "isa"]


def test_section_rule_stops_at_next_heading():
    nodes = _run(
        [
            _heading("h1", "A"),
            _para("p", [_span("🔗 "), _span("A", IG)]),
            _heading("h2", "B"),
            _bullet("b", [_span("unrelated")]),
        ]
    )
    assert nodes[3].provenance == "user"


def test_bookmark_is_always_users():
    block = {"id": "k", "type": "bookmark", "bookmark": {"url": IG, "caption": []}}
    assert _run([block])[0].provenance == "user"


def test_table_row_with_page_link_is_isa_and_table_follows_rows():
    def row(rid, cell):
        return {"id": rid, "type": "table_row", "table_row": {"cells": [[cell]]}}

    isa_table = {
        "id": "t1",
        "type": "table",
        "table": {},
        "children": [row("r1", _span("x", IG))],
    }
    mixed = {
        "id": "t2",
        "type": "table",
        "table": {},
        "children": [row("r2", _span("x", IG)), row("r3", _span("mine"))],
    }
    nodes = _run([isa_table, mixed])
    assert nodes[0].provenance == "isa"
    assert [c.provenance for c in nodes[1].children] == ["isa", "user"]
    assert nodes[1].provenance == "user"


def test_hash_drift_keeps_user_and_warns(caplog):
    caplog.set_level(logging.WARNING)
    nodes = _run([_bullet("a", [_span("edited since")])], {"a": _entry("a", "the original text")})
    assert nodes[0].provenance == "user"
    assert "drift" in caplog.text and "edited since" not in caplog.text


def test_merged_entry_records_prefix(caplog):
    caplog.set_level(logging.WARNING)
    prefix = "Start new chat"
    nodes = _run(
        [_bullet("a", [_span(prefix), _span(" — detail "), _span("T", IG)])],
        {"a": _entry("a", prefix, kind="merged", prefix=len(prefix))},
    )
    assert nodes[0].provenance == "user"
    assert nodes[0].user_prefix == len(prefix)
    assert "drift" not in caplog.text


def test_load_user_blocks_reads_page(tmp_path):
    path = tmp_path / "g.json"
    path.write_text(
        json.dumps(
            {
                "Page A": {
                    "page_id": "p",
                    "blocks": [
                        {"id": "1", "kind": "yours", "text": "t", "sha256": "h"},
                        {
                            "id": "2",
                            "kind": "merged",
                            "text": "t",
                            "sha256": "h",
                            "user_prefix_chars": 7,
                        },
                    ],
                }
            }
        )
    )
    got = load_user_blocks(str(path), "Page A")
    assert got["1"] == GuardEntry("1", "yours", "h", None)
    assert got["2"].user_prefix_chars == 7


def test_load_user_blocks_missing_page_returns_empty(tmp_path, caplog):
    path = tmp_path / "g.json"
    path.write_text("{}")
    assert load_user_blocks(str(path), "Nope") == {}


def test_load_user_blocks_refuses_without_the_guard_file(tmp_path):
    with pytest.raises(RuntimeError, match="absent.json"):
        load_user_blocks(str(tmp_path / "absent.json"), "Nope")


def test_text_sha256_is_utf8_sha256():
    import hashlib

    assert text_sha256("é") == hashlib.sha256("é".encode()).hexdigest()


# ---- Task 4: the guards --------------------------------------------------------------------


def _n(nid, text, prov, *, type="bulleted_list_item", children=None, href=None, prefix=None):
    span = {"type": "text", "text": {"content": text}, "plain_text": text, "href": href}
    return Node(
        id=nid,
        type=type,
        rich_text=[span],
        children=children or [],
        raw={},
        provenance=prov,
        user_prefix=prefix,
    )


def _row(rid, cells, prov):
    spans = [[{"type": "text", "plain_text": c, "text": {"content": c}}] for c in cells]
    return Node(
        id=rid, type="table_row", rich_text=[], raw={"table_row": {"cells": spans}}, provenance=prov
    )


def _table(tid, rows, prov="user"):
    return Node(
        id=tid, type="table", rich_text=[], children=rows, raw={"table": {}}, provenance=prov
    )


def _violations(before, after, widen=()):
    return guard.user_block_violations(before, after, widen_tables=set(widen))


def test_guard_passes_append_after_user_text():
    before = [_n("u", "mine", "user")]
    after = copy.deepcopy(before)
    after[0].rich_text.append({"type": "text", "plain_text": " — extra 🔗"})
    after.append(_n(None, "new entry", "isa"))
    assert _violations(before, after) == []


def test_guard_refuses_reworded_user_block():
    before = [_n("u", "yours", "user")]
    assert _violations(before, [_n("u", "ours", "user")])


def test_guard_refuses_removed_user_block():
    assert _violations([_n("u", "yours", "user")], [])


def test_guard_refuses_user_block_moved_under_new_parent():
    before = [_n("p", "parent", "isa"), _n("u", "yours", "user")]
    after = [_n("p", "parent", "isa", children=[_n("u", "yours", "user")])]
    assert _violations(before, after)


def test_guard_refuses_reordered_user_siblings():
    before = [_n("a", "one", "user"), _n("b", "two", "user")]
    after = [_n("b", "two", "user"), _n("a", "one", "user")]
    assert _violations(before, after)


def test_guard_allows_isa_between_user_siblings():
    before = [_n("a", "one", "user"), _n("b", "two", "user")]
    after = [_n("a", "one", "user"), _n(None, "new", "isa"), _n("b", "two", "user")]
    assert _violations(before, after) == []


def test_guard_refuses_dropped_inline_link():
    before = [_n("u", "see this", "user", href="https://example.com/x")]
    after = [_n("u", "see this", "user")]
    assert _violations(before, after)


def test_guard_checks_only_the_user_prefix_of_a_merged_block():
    before = [_n("u", "mine — isa tail", "user", prefix=4)]
    assert _violations(before, [_n("u", "mine", "user")]) == []
    assert _violations(before, [_n("u", "mind", "user")])


def _merged(href_in_prefix, href_in_tail):
    def span(text, href):
        return {"type": "text", "text": {"content": text}, "plain_text": text, "href": href}

    spans = [span("mine", href_in_prefix), span(" — tail", href_in_tail)]
    return Node(
        id="u", type="bulleted_list_item", rich_text=spans, provenance="user", user_prefix=4
    )


def test_guard_lets_a_merged_blocks_tail_link_go_but_not_its_prefix_link():
    before = [_merged("https://example.com/mine", "https://www.instagram.com/reel/A/")]
    tail_cut = Node(
        id="u",
        type="bulleted_list_item",
        rich_text=before[0].rich_text[:1],
        provenance="user",
        user_prefix=4,
    )
    assert _violations(before, [tail_cut]) == []
    prefix_link_gone = Node(
        id="u",
        type="bulleted_list_item",
        rich_text=[{**before[0].rich_text[0], "href": None}],
        provenance="user",
        user_prefix=4,
    )
    assert _violations(before, [prefix_link_gone])


def test_guard_allows_emptied_isa_heading_delete():
    before = [_n("h", "Tools", "user", type="heading_2"), _n("e", "entry", "isa")]
    assert _violations(before, []) == []


def test_guard_refuses_delete_of_users_empty_heading():
    before = [_n("h", "Mine", "user", type="heading_2")]
    assert _violations(before, [])


def test_guard_refuses_heading_delete_when_users_text_sits_under_it():
    before = [
        _n("h", "Tools", "user", type="heading_2"),
        _n("e", "entry", "isa"),
        _n("u", "mine", "user"),
    ]
    after = [_n("u", "mine", "user")]
    assert _violations(before, after)


def test_guard_heading_delete_stops_at_the_next_heading():
    before = [
        _n("h1", "A", "user", type="heading_2"),
        _n("e", "entry", "isa"),
        _n("h2", "B", "user", type="heading_2"),
        _n("u", "mine", "user"),
    ]
    after = before[2:]
    assert _violations(before, after) == []


def _widen_case(new_cells):
    old = _table("t", [_row("r1", ["Site", "Link"], "user"), _row("r2", ["a", "b"], "user")])
    new = _table(None, [_row(None, c, "isa") for c in new_cells], prov="isa")
    return [old], [new]


def test_guard_widen_allowed_only_for_listed_table():
    before, after = _widen_case([["Site", "Link", "IG"], ["a", "b", "x"]])
    assert _violations(before, after, widen={"t"}) == []
    assert _violations(before, after)


def test_guard_widen_refused_when_a_cell_changed():
    before, after = _widen_case([["Site", "Link", "IG"], ["a", "B", "x"]])
    assert _violations(before, after, widen={"t"})


def test_guard_message_has_no_block_text():
    secret = "TOPSECRET-token"
    before = [_n("u", secret, "user"), _n("v", secret, "user", children=[])]
    after = [_n("u", "changed", "user")]
    assert secret not in " ".join(_violations(before, after))


def test_fact_loss_finds_dropped_number():
    old = _n("e", "3 coats of paint", "isa", children=[_n("c", "dry for 24h", "isa")])
    assert guard.fact_loss(old, ["coats of paint, dry for 24h"]) == {"3"}


def test_fact_loss_ignores_what_is_kept_and_sentence_initial_words():
    old = _n("e", "Use Procreate. Then 3 layers", "isa")
    assert guard.fact_loss(old, ["Use Procreate then 3 layers"]) == set()
    assert "Then" not in guard.fact_tokens("Use Procreate. Then 3 layers")


def test_fact_tokens_cover_numbers_urls_names_and_code():
    tokens = guard.fact_tokens("Try Midjourney v6 at https://x.ai/a, run `npx foo` for 50%")
    assert {"6", "50%", "https://x.ai/a", "Midjourney", "`npx foo`"} <= tokens


def test_ungrounded_flags_invented_url():
    source = "title summary https://instagram.com/reel/A/ 3 steps"
    assert guard.ungrounded("see https://made.up/x for 3 steps", source) == {"https://made.up/x"}
    assert guard.ungrounded("3 steps", source) == set()


def test_a_ratio_restating_two_source_percentages_is_grounded():
    source = "Cream is 30% water: 70% paint; milk is 50% water: 50% paint"
    assert guard.ungrounded("Mix cream at 30:70 and milk at 50:50", source) == set()


def test_a_ratio_with_a_number_the_source_never_states_is_still_flagged():
    source = "Cream is 30% water: 70% paint"
    assert guard.ungrounded("Mix cream at 30:80", source) == {"30:80"}
