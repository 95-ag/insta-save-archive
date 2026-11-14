import json
import logging

from insta_save.kb_guard import GuardEntry, load_user_blocks, text_sha256
from insta_save.kb_tree import build_tree, classify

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
    assert load_user_blocks(str(tmp_path / "absent.json"), "Nope") == {}


def test_text_sha256_is_utf8_sha256():
    import hashlib

    assert text_sha256("é") == hashlib.sha256("é".encode()).hexdigest()
