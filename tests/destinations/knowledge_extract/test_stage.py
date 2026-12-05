import copy
import json
import re
import types
from pathlib import Path

import pytest

from insta_save.backends.base import TerminalBackendError
from insta_save.routing.config import Routes
from insta_save.destinations.knowledge_extract import stage as dist

TAGS = {"fitness-workouts", "mobility-posture"}
CTYPES = ["tutorial", "tips-hacks", "explainer"]


def _item(sid, tags, summary="s", title=None):
    return {
        "page_id": f"p-{sid}",
        "source_id": sid,
        "title": title or f"t-{sid}",
        "summary": summary,
        "tags": tags,
        "ig_link": f"https://ig/{sid}",
        "knowledge_base": [],
    }


def test_bucket_items_groups_by_routing_tag_combo():
    items = [
        _item("a", ["fitness-workouts"]),
        _item("b", ["mobility-posture"]),
        _item("c", ["fitness-workouts", "mobility-posture"]),
    ]
    buckets = dist.bucket_items(items, TAGS, CTYPES, max_items=10, char_budget=1000)
    assert {b.name for b in buckets} == {
        "fitness-workouts",
        "mobility-posture",
        "fitness-workouts + mobility-posture",
    }


def test_bucket_items_ignores_non_routing_tags_in_the_key():
    items = [_item("a", ["fitness-workouts", "tutorial"]), _item("b", ["fitness-workouts"])]
    buckets = dist.bucket_items(items, TAGS, CTYPES, max_items=10, char_budget=1000)
    assert len(buckets) == 1 and len(buckets[0].items) == 2


def test_bucket_items_splits_an_oversized_combo_by_content_type():
    items = [
        _item("a", ["fitness-workouts", "tutorial"]),
        _item("b", ["fitness-workouts", "explainer"]),
    ]
    buckets = dist.bucket_items(items, TAGS, CTYPES, max_items=1, char_budget=1000)
    assert sorted(b.name for b in buckets) == [
        "fitness-workouts · explainer",
        "fitness-workouts · tutorial",
    ]


def test_bucket_items_splits_on_char_budget_too():
    items = [
        _item("a", ["fitness-workouts", "tutorial"], summary="x" * 100),
        _item("b", ["fitness-workouts", "explainer"], summary="y" * 100),
    ]
    buckets = dist.bucket_items(items, TAGS, CTYPES, max_items=10, char_budget=50)
    assert len(buckets) == 2


def test_bucket_items_is_stable_across_input_order():
    a, b = _item("a", ["fitness-workouts"]), _item("b", ["mobility-posture"])
    one = [x.name for x in dist.bucket_items([a, b], TAGS, CTYPES, max_items=10, char_budget=1000)]
    two = [x.name for x in dist.bucket_items([b, a], TAGS, CTYPES, max_items=10, char_budget=1000)]
    assert one == two


def test_chunk_buckets_keeps_a_fitting_page_as_one_call():
    buckets = [
        dist.Bucket("x", [_item("a", ["fitness-workouts"])]),
        dist.Bucket("y", [_item("b", ["mobility-posture"])]),
    ]
    assert len(dist.chunk_buckets(buckets, max_items=10, char_budget=1000)) == 1


def test_chunk_buckets_splits_when_over_budget():
    buckets = [
        dist.Bucket("x", [_item("a", ["fitness-workouts"])]),
        dist.Bucket("y", [_item("b", ["mobility-posture"])]),
    ]
    assert len(dist.chunk_buckets(buckets, max_items=1, char_budget=1000)) == 2


def test_bucket_items_orders_items_within_a_bucket_stably():
    a, b, c = (_item(s, ["fitness-workouts"]) for s in ("a", "b", "c"))
    one = dist.bucket_items([a, b, c], TAGS, CTYPES, max_items=10, char_budget=1000)
    two = dist.bucket_items([c, a, b], TAGS, CTYPES, max_items=10, char_budget=1000)
    assert [i["source_id"] for i in one[0].items] == ["a", "b", "c"]
    assert [i["source_id"] for i in two[0].items] == ["a", "b", "c"]


def test_bucket_items_slices_a_still_oversized_content_type_bucket():
    items = [_item(s, ["fitness-workouts", "tutorial"]) for s in ("a", "b", "c", "d", "e")]
    buckets = dist.bucket_items(items, TAGS, CTYPES, max_items=2, char_budget=1000)
    assert [b.name for b in buckets] == [
        "fitness-workouts · tutorial · part 1",
        "fitness-workouts · tutorial · part 2",
        "fitness-workouts · tutorial · part 3",
    ]
    assert [len(b.items) for b in buckets] == [2, 2, 1]


def test_bucket_items_gives_an_item_over_the_char_budget_its_own_part():
    items = [
        _item("a", ["fitness-workouts", "tutorial"], summary="x" * 500),
        _item("b", ["fitness-workouts", "tutorial"], summary="y" * 10),
    ]
    buckets = dist.bucket_items(items, TAGS, CTYPES, max_items=None, char_budget=100)
    assert [[i["source_id"] for i in b.items] for b in buckets] == [["a"], ["b"]]


PROPOSAL = """# Workouts
- cue one

```json
{"folded": ["abc"], "dropped": [{"source_id": "xyz", "reason": "meal prep"}]}
```
"""


class _Env:
    tmp_dir = None  # set per test
    notion_token = "t"
    notion_database_id = "db"
    notion_knowledge_database_id = "kdb"
    kb_user_blocks = None  # set per test: `_env` writes an empty guard file


class _Vocab:
    content_types = CTYPES


class _Budgets:
    max_items = 10
    char_budget = 10000


def _env(tmp_path):
    env = _Env()
    env.tmp_dir = str(tmp_path)
    guard = Path(tmp_path) / "no-user-blocks.json"
    guard.parent.mkdir(parents=True, exist_ok=True)
    guard.write_text("{}", encoding="utf-8")
    env.kb_user_blocks = str(guard)
    return env


ROUTES = Routes(
    by_tag=[("fitness-workouts", "Page A"), ("mobility-posture", "Page A"), ("web-dev", "Page C")]
)


# ---- prepare and fill on the block tree ------------------------------------------------------

from insta_save.destinations.knowledge_extract import ops as kb_ops, tree as kb_tree  # noqa: E402
from insta_save.destinations.knowledge_extract.tree import build_tree, classify, tree_from_json, tree_to_json  # noqa: E402

REEL_A = "https://www.instagram.com/reel/AAA/"
REEL_B = "https://www.instagram.com/reel/BBB/"
FOLDED = "https://www.instagram.com/reel/OLD/"
NO_TABLES = '{"tables": [], "widen": []}'


def _span(text, url=None, bold=False):
    span = {"type": "text", "text": {"content": text}, "plain_text": text, "href": url}
    if bold:
        span["annotations"] = {"bold": True}
    return span


def _tblock(bid, btype, spans, children=None):
    block = {"id": bid, "type": btype, btype: {"rich_text": spans}}
    if children:
        block["children"] = children
    return block


def _routed(sid, link):
    return {
        "page_id": f"p-{sid}",
        "source_id": sid,
        "title": f"t-{sid}",
        "summary": "Paint light to dark in 3 coats",
        "tags": ["fitness-workouts"],
        "ig_link": link,
        "knowledge_base": [],
    }


def _page_blocks():
    return [
        _tblock("h1", "heading_1", [_span("Workouts")]),
        _tblock("u1", "bulleted_list_item", [_span("my own tip")]),
        _tblock("e1", "bulleted_list_item", [_span("Old entry "), _span("t-old", FOLDED)]),
    ]


def _patch_adapters(monkeypatch, *, items, blocks=None, distributed=None, on_page=()):
    monkeypatch.setattr(dist, "get_knowledge_page", lambda env, name: "kp")
    monkeypatch.setattr(dist, "query_routed_for_target", lambda env, target: list(items))
    monkeypatch.setattr(dist, "get_blocks_deep", lambda env, pid: copy.deepcopy(blocks or []))
    monkeypatch.setattr(
        dist, "get_page_boundary", lambda env, pid: "Is it fitness?\nOwns: workouts"
    )
    monkeypatch.setattr(dist, "query_items_on_page", lambda env, target, pid: list(on_page))

    def _write_distributed(env, pid, version, notes=None):
        if distributed is not None:
            distributed.append(pid)

    monkeypatch.setattr(dist, "write_distributed", _write_distributed)


def _prepare(env, target="Page A", **kw):
    return dist.prepare(
        env, target=target, routes=ROUTES, vocab=_Vocab(), budgets=_Budgets(), version="v", **kw
    )


def test_prepare_refuses_own_material_page(tmp_path, monkeypatch):
    _patch_adapters(monkeypatch, items=[_routed("a", REEL_A)])
    with pytest.raises(RuntimeError, match="Own Notes"):
        _prepare(_env(tmp_path), target="Own Notes", refuse_pages=("Own Notes",))


def test_prepare_stages_classified_tree(tmp_path, monkeypatch):
    env = _env(tmp_path)
    folded = {
        "source_id": "old",
        "ig_link": FOLDED,
        "knowledge_base": ["kp"],
        "status": "Distributed",
    }
    _patch_adapters(
        monkeypatch, items=[_routed("a", REEL_A)], blocks=_page_blocks(), on_page=[folded]
    )
    assert _prepare(env) == 1
    d = dist.staging_dir(env, "Page A")
    batch = json.loads((d / "batch.json").read_text())
    assert batch["page_id"] == "kp" and batch["boundary"] == "Is it fitness?\nOwns: workouts"
    assert [i["source_id"] for i in batch["items"]] == ["a"]
    region = json.loads((d / "current.json").read_text())["region"]
    assert [(n["id"], n["provenance"]) for n in region] == [
        ("h1", "user"),
        ("u1", "user"),
        ("e1", "isa"),
    ]


def test_prepare_does_not_count_a_merely_routed_items_link_as_isa(tmp_path, monkeypatch):
    env = _env(tmp_path)
    routed_only = {"source_id": "old", "ig_link": FOLDED, "knowledge_base": [], "status": "Routed"}
    _patch_adapters(
        monkeypatch, items=[_routed("a", REEL_A)], blocks=_page_blocks(), on_page=[routed_only]
    )
    _prepare(env)
    region = json.loads((dist.staging_dir(env, "Page A") / "current.json").read_text())["region"]
    assert region[2]["provenance"] == "user"


def test_prepare_reconciles_already_related_items(tmp_path, monkeypatch):
    done = _routed("a", REEL_A)
    done["knowledge_base"] = ["kp"]
    distributed = []
    _patch_adapters(monkeypatch, items=[done], distributed=distributed)
    assert _prepare(_env(tmp_path)) == 0
    assert distributed == ["p-a"]


def test_prepare_returns_zero_and_stages_nothing_when_nothing_is_pending(tmp_path, monkeypatch):
    env = _env(tmp_path)
    _patch_adapters(monkeypatch, items=[])
    assert _prepare(env) == 0
    assert not (dist.staging_dir(env, "Page A") / "current.json").exists()


def test_prepare_stage_empty_stages_the_page_for_a_table_pass(tmp_path, monkeypatch):
    env = _env(tmp_path)
    _patch_adapters(monkeypatch, items=[], blocks=_page_blocks())
    assert _prepare(env, stage_empty=True) == 0
    assert (dist.staging_dir(env, "Page A") / "current.json").exists()


def test_prepare_clears_a_stale_proposal_and_keeps_unrelated_files(tmp_path, monkeypatch):
    env = _env(tmp_path)
    d = dist.staging_dir(env, "Page A")
    for name in ("proposal.json", "review.txt", "diff.txt", "prompt.txt", "current.json"):
        (d / name).write_text("stale", encoding="utf-8")
    (d / "notes.txt").write_text("keep me", encoding="utf-8")
    _patch_adapters(monkeypatch, items=[])
    _prepare(env)
    for name in ("proposal.json", "review.txt", "diff.txt", "prompt.txt", "current.json"):
        assert not (d / name).exists()
    assert (d / "notes.txt").read_text(encoding="utf-8") == "keep me"


def _stage(tmp_path, *, items, blocks=None, page_items=()):
    env = _env(tmp_path)
    tree = build_tree(blocks if blocks is not None else _page_blocks())
    classify(tree, page_item_links={FOLDED}, user_blocks={})
    d = dist.staging_dir(env, "Page A")
    (d / "batch.json").write_text(
        json.dumps(
            {
                "target": "Page A",
                "page_id": "kp",
                "boundary": None,
                "items": items,
                "page_items": list(page_items),
            }
        ),
        encoding="utf-8",
    )
    (d / "current.json").write_text(json.dumps({"region": tree_to_json(tree)}), encoding="utf-8")
    return env, d


PLACEMENT = Path("prompts/distribute_v3.0.txt").read_text(encoding="utf-8")
TABLES = Path("prompts/distribute_tables_v1.0.txt").read_text(encoding="utf-8")


def _fill(env, call, *, budgets=None, **kw):
    return dist.fill(
        env,
        target="Page A",
        routes=ROUTES,
        vocab=_Vocab(),
        budgets=budgets or _Budgets(),
        model="m",
        template=PLACEMENT,
        tables_template=TABLES,
        call=call,
        sleep=lambda s: None,
        **kw,
    )


def _answers(placement):
    """A fake model: the table prompt gets no tables, each placement prompt the next reply."""
    replies = iter(placement)
    calls = []

    def call(prompt, model):
        calls.append(prompt)
        if "tidying ONE" in prompt:
            return NO_TABLES
        return next(replies)

    call.prompts = calls
    return call


def _place(item, under="h1", points=(), lead="Lead"):
    return {
        "op": "add_entry",
        "item": item,
        "under": under,
        "after": None,
        "lead": lead,
        "watch": False,
        "points": list(points),
    }


def test_fill_applies_ops_and_stages_review(tmp_path):
    env, d = _stage(tmp_path, items=[_routed("a", REEL_A)])
    call = _answers([json.dumps({"ops": [_place("a")], "skipped": []})])
    out = _fill(env, call)
    assert out == {"calls": 2, "placed": 1, "skipped": 0, "tables": 0, "failed_chunks": 0}
    assert "- **Lead** 🔗 [t-a](" + REEL_A + ")" in (d / "review.txt").read_text()
    proposal = json.loads((d / "proposal.json").read_text())
    assert proposal["ops"][0]["item"] == "a" and proposal["tables"] == {"tables": [], "widen": []}
    assert "+- **Lead**" in (d / "diff.txt").read_text()


def test_fill_prompt_shows_ids_user_marks_boundary_and_numbering(tmp_path):
    env, d = _stage(tmp_path, items=[_routed("a", REEL_A)])
    batch = json.loads((d / "batch.json").read_text())
    batch["boundary"] = "Is it fitness?"
    (d / "batch.json").write_text(json.dumps(batch), encoding="utf-8")
    call = _answers([json.dumps({"ops": [_place("a")], "skipped": []})])
    _fill(env, call)
    prompt = call.prompts[0]
    assert "[u1] (yours) - my own tip" in prompt
    assert "[e1] - Old entry" in prompt
    assert "Is it fitness?" in prompt and "do not add numbers" in prompt
    assert "[a] «t-a»" in prompt


def test_page_view_marks_blocks_that_cannot_take_a_merge(tmp_path):
    blocks = _page_blocks() + [
        _tblock("c1", "code", [_span("npm run build")]),
        _tblock("h2", "heading_2", [_span("Sub")]),
    ]
    env, d = _stage(tmp_path, items=[_routed("a", REEL_A)], blocks=blocks)
    call = _answers([json.dumps({"ops": [_place("a")], "skipped": []})])
    _fill(env, call)
    prompt = call.prompts[0]
    assert "[c1] (no merge)" in prompt and "[h2] (no merge)" in prompt
    assert "[u1] (yours) - my own tip" in prompt
    assert "(no merge)" in " ".join(PLACEMENT.split())


def test_page_view_marks_a_readers_table_and_its_rows_as_closed(tmp_path):
    env, d = _stage(tmp_path, items=[_routed("a", REEL_A)])
    d_tree = tree_from_json(json.loads((d / "current.json").read_text())["region"])
    table = kb_ops._to_node(kb_ops.table_block(["Tool", "IG link"], [[[_span("Figma")], []]]))
    table.id, table.provenance = "tb", "user"
    table.children[0].id, table.children[0].provenance = "tr", "user"
    view = dist._page_for_prompt(d_tree + [table])
    assert "[tb] (yours) [table]" in view
    assert "[tr] (no merge) (yours)" in view
    assert "never `add_row`" in " ".join(PLACEMENT.split())


def test_fill_retries_an_invented_number(tmp_path):
    env, d = _stage(tmp_path, items=[_routed("a", REEL_A)])
    bad = _place("a", points=[{"label": "Cost", "text": "99 dollars"}])
    call = _answers(
        [
            json.dumps({"ops": [bad], "skipped": []}),
            json.dumps({"ops": [_place("a")], "skipped": []}),
        ]
    )
    _fill(env, call)
    assert len([p for p in call.prompts if "tidying ONE" not in p]) == 2
    assert json.loads((d / "proposal.json").read_text())["ops"][0]["points"] == []


def test_fill_retries_a_reply_that_leaves_an_item_out(tmp_path):
    env, d = _stage(tmp_path, items=[_routed("a", REEL_A), _routed("b", REEL_B)])
    short = json.dumps({"ops": [_place("a")], "skipped": []})
    full = json.dumps({"ops": [_place("a"), _place("b")], "skipped": []})
    call = _answers([short, full])
    assert _fill(env, call)["placed"] == 2


def test_fill_raises_after_three_bad_replies(tmp_path):
    env, _ = _stage(tmp_path, items=[_routed("a", REEL_A)])
    with pytest.raises(RuntimeError, match="failed after 3 attempts"):
        _fill(env, _answers(["not json"] * 3))


def test_fill_stops_immediately_on_a_terminal_backend_error(tmp_path):
    env, _ = _stage(tmp_path, items=[_routed("a", REEL_A)])
    calls = []

    def call(prompt, model):
        calls.append(1)
        raise RuntimeError("usage limit reached")

    with pytest.raises(TerminalBackendError):
        _fill(env, call)
    assert len(calls) == 1


class _OneAtATime(_Budgets):
    max_items = 1


def test_fill_keeps_succeeded_chunks(tmp_path):
    env, d = _stage(tmp_path, items=[_routed("a", REEL_A), _routed("b", REEL_B)])

    def call(prompt, model):
        if "tidying ONE" in prompt:
            return NO_TABLES
        return json.dumps({"ops": [_place("a")], "skipped": []}) if "[a] «" in prompt else "nope"

    out = _fill(env, call, budgets=_OneAtATime())
    assert out["placed"] == 1 and out["failed_chunks"] == 1
    assert [o["item"] for o in json.loads((d / "proposal.json").read_text())["ops"]] == ["a"]


def test_fill_still_raises_when_the_very_first_chunk_fails(tmp_path):
    env, _ = _stage(tmp_path, items=[_routed("a", REEL_A), _routed("b", REEL_B)])
    with pytest.raises(RuntimeError, match="failed after 3 attempts"):
        _fill(env, lambda prompt, model: "nope", budgets=_OneAtATime())


def _user_table():
    rows = [
        {
            "id": "r0",
            "type": "table_row",
            "table_row": {"cells": [[_span("Site")], [_span("Why")]]},
        },
        {
            "id": "r1",
            "type": "table_row",
            "table_row": {"cells": [[_span("a.com")], [_span("mine")]]},
        },
    ]
    return [
        _tblock("h1", "heading_1", [_span("Sites")]),
        {
            "id": "t1",
            "type": "table",
            "table": {"table_width": 2, "has_column_header": True},
            "children": rows,
        },
    ]


def _widen(cell):
    return json.dumps(
        {
            "tables": [],
            "widen": [
                {
                    "table": "t1",
                    "columns": ["Site", "Why", "IG link"],
                    "rows": [{"from_row": "r1", "cells": ["a.com", cell, ""]}],
                }
            ],
        }
    )


def test_fill_tables_only_runs_one_call_with_no_items(tmp_path):
    env, d = _stage(tmp_path, items=[], blocks=_user_table())
    calls = []
    out = _fill(env, lambda p, m: calls.append(p) or NO_TABLES, tables_only=True)
    assert len(calls) == 1 and "tidying ONE" in calls[0]
    assert out["calls"] == 1 and out["placed"] == 0


def test_fill_retries_a_widen_that_rewrites_a_user_cell(tmp_path):
    env, d = _stage(tmp_path, items=[], blocks=_user_table())
    replies = iter([_widen("CHANGED"), _widen("mine")])
    calls = []

    def call(prompt, model):
        calls.append(prompt)
        return next(replies)

    out = _fill(env, call, tables_only=True, widen_tables=("t1",))
    assert len(calls) == 2 and out["tables"] == 1
    assert "| a.com | mine |" in (d / "review.txt").read_text()


def test_prompt_files_carry_every_slot_and_rule():
    for slot in ("{page_name}", "{boundary}", "{numbering}", "{page}", "{items}"):
        assert slot in PLACEMENT
    for slot in ("{page_name}", "{page}", "{widen_tables}"):
        assert slot in TABLES
    assert "never dropped" in PLACEMENT and "merge_into" in PLACEMENT
    assert "IG link is the last column" in TABLES


def test_placement_prompt_carries_the_no_overlap_and_small_group_rules():
    flat = " ".join(PLACEMENT.split())
    assert "HEADINGS THAT DO NOT OVERLAP" in flat
    assert "Use one axis where the content lets you" in flat
    assert "each item has one obvious home" in flat
    assert "the one doing the structural work" in flat
    assert "KEEP GROUPS SMALL" in flat and "split it on the same axis into level-3 headings" in flat


def test_placement_prompt_carries_the_heading_level_rule():
    flat = " ".join(PLACEMENT.split())
    assert "HEADING LEVELS" in flat
    assert "group at level 1 and put a group's sub-headings at level 2" in flat
    assert "a heading with nothing under it is refused" in flat


def test_table_prompt_tells_the_model_to_convert_the_top_level_entry():
    flat = " ".join(TABLES.split())
    assert "Convert the top-level entry" in flat and "its sub-points fold into the row" in flat


def test_template_substitution_is_one_pass():
    out = dist._fill_template("{page} then {items}", {"page": "{items}", "items": "X"})
    assert out == "{items} then X"


# ---- apply on the block tree -----------------------------------------------------------------


class _Live:
    """A live Knowledge page the fake adapters read and write, recording the call order."""

    def __init__(self, blocks):
        self.blocks = copy.deepcopy(blocks)
        self.events = []
        self.related = []
        self.distributed = []
        self.trashed = []
        self.fail_trash = False
        self.corrupt_appends = False
        self._n = 0

    def _find(self, bid, blocks=None):
        for block in self.blocks if blocks is None else blocks:
            if block["id"] == bid:
                return block, (self.blocks if blocks is None else blocks)
            found = self._find(bid, block.get("children", []))
            if found:
                return found
        return None

    def _as_read(self, block):
        self._n += 1
        body = dict(block[block["type"]])
        kids = body.pop("children", [])
        read = {"id": f"n{self._n}", "type": block["type"], block["type"]: body}
        if self.corrupt_appends and "rich_text" in body:
            body["rich_text"] = [{"type": "text", "text": {"content": "garbled"}}]
        if kids:
            read["children"] = [self._as_read(k) for k in kids]
        return read

    def get_blocks_deep(self, env, pid):
        self.events.append("read")
        return copy.deepcopy(self.blocks)

    def append_children(self, env, parent_id, blocks, *, after=None):
        self.events.append("append")
        siblings = (
            self.blocks
            if parent_id == "kp"
            else self._find(parent_id)[0].setdefault("children", [])
        )
        index = (
            len(siblings)
            if after is None
            else next(i for i, b in enumerate(siblings) if b["id"] == after) + 1
        )
        made = [self._as_read(b) for b in blocks]
        siblings[index:index] = made
        return [m["id"] for m in made]

    def update_rich_text(self, env, block_id, block_type, rich_text):
        self.events.append("update")
        block = self._find(block_id)[0]
        block[block_type]["rich_text"] = rich_text

    def trash_blocks(self, env, ids):
        self.events.append("trash")
        if self.fail_trash:
            raise RuntimeError("trash failed")
        for bid in ids:
            block, siblings = self._find(bid)
            siblings.remove(block)
            self.trashed.append(bid)

    def install(self, monkeypatch):
        monkeypatch.setattr(dist, "get_blocks_deep", self.get_blocks_deep)
        monkeypatch.setattr(dist, "append_children", self.append_children)
        monkeypatch.setattr(dist, "update_rich_text", self.update_rich_text)
        monkeypatch.setattr(dist, "trash_blocks", self.trash_blocks)
        monkeypatch.setattr(
            dist, "set_knowledge_relation", lambda env, pid, kp: self._rec("relation", pid)
        )
        monkeypatch.setattr(
            dist,
            "write_distributed",
            lambda env, pid, version, notes=None: self.distributed.append((pid, notes))
            or self.events.append("distributed"),
        )
        monkeypatch.setattr(
            dist, "add_page_action", lambda env, pid, value: self._rec("action", value) or True
        )

    def _rec(self, kind, value):
        self.events.append(kind)
        if kind == "relation":
            self.related.append(value)


OLD_ITEM = {
    "page_id": "p-old",
    "source_id": "old",
    "title": "t-old",
    "summary": "s",
    "ig_link": FOLDED,
}
TO_TABLE = {
    "tables": [
        {
            "under": "h1",
            "after": None,
            "columns": ["Name", "IG link"],
            "rows": [{"from": "e1", "cells": ["Old entry"]}],
        }
    ],
    "widen": [],
}


def _stage_proposal(
    tmp_path, *, ops, items, skipped=(), tables=None, page_items=(OLD_ITEM,), blocks=None
):
    env, d = _stage(tmp_path, items=items, blocks=blocks, page_items=page_items)
    proposal = {
        "ops": ops,
        "skipped": list(skipped),
        "tables": tables or {"tables": [], "widen": []},
    }
    (d / "proposal.json").write_text(json.dumps(proposal), encoding="utf-8")
    return env, d


def _live(monkeypatch):
    live = _Live(_page_blocks())
    live.install(monkeypatch)
    return live


def _apply(env):
    return dist.apply(env, target="Page A", version="v")


def test_apply_appends_then_verifies_then_trashes(tmp_path, monkeypatch):
    env, _ = _stage_proposal(
        tmp_path, ops=[_place("a")], items=[_routed("a", REEL_A)], tables=TO_TABLE
    )
    live = _live(monkeypatch)
    out = _apply(env)
    assert live.events == [
        "read",
        "append",
        "read",
        "trash",
        "relation",
        "distributed",
        "action",
    ]
    assert live.trashed == ["e1"] and live.related == ["p-a"]
    assert out == {
        "placed": 1,
        "skipped": 0,
        "unverified": 0,
        "unaccounted": 0,
        "inbox_added": True,
    }
    assert [b["type"] for b in live.blocks] == ["heading_1", "bulleted_list_item"] * 1 + [
        "bulleted_list_item",
        "table",
    ]


def _anchor_page(*, under_anchor=False):
    blocks = [
        _tblock("a0", "heading_1", []),
        _tblock("h1", "heading_1", [_span("Workouts")]),
        _tblock("u1", "bulleted_list_item", [_span("my own tip")]),
        _tblock("e1", "bulleted_list_item", [_span("Old entry "), _span("t-old", FOLDED)]),
    ]
    if under_anchor:
        blocks.insert(1, _tblock("x1", "bulleted_list_item", [_span("note under the anchor")]))
    return blocks


def _apply_on(tmp_path, monkeypatch, blocks):
    env, _ = _stage_proposal(
        tmp_path, ops=[_place("a")], items=[_routed("a", REEL_A)], tables=TO_TABLE, blocks=blocks
    )
    live = _Live(blocks)
    live.install(monkeypatch)
    _apply(env)
    return live


def test_apply_trashes_an_empty_template_heading_followed_by_another_h1(tmp_path, monkeypatch):
    live = _apply_on(tmp_path, monkeypatch, _anchor_page())
    assert set(live.trashed) == {"e1", "a0"}
    assert live.blocks[0]["id"] == "h1"


def test_apply_keeps_an_empty_template_heading_with_a_block_under_it(tmp_path, monkeypatch):
    live = _apply_on(tmp_path, monkeypatch, _anchor_page(under_anchor=True))
    assert live.trashed == ["e1"] and live.blocks[0]["id"] == "a0"


def test_apply_keeps_a_template_heading_that_has_text(tmp_path, monkeypatch):
    blocks = _anchor_page()
    blocks[0] = _tblock("a0", "heading_1", [_span("Notes")])
    live = _apply_on(tmp_path, monkeypatch, blocks)
    assert live.trashed == ["e1"]


def test_apply_keeps_an_empty_template_heading_when_no_h1_follows(tmp_path, monkeypatch):
    blocks = _anchor_page()
    blocks[1] = _tblock("h1", "heading_2", [_span("Workouts")])
    live = _apply_on(tmp_path, monkeypatch, blocks)
    assert live.trashed == ["e1"]


def _apply_blank(tmp_path, monkeypatch, blocks):
    env, _ = _stage_proposal(
        tmp_path,
        ops=[_place("a", under=None)],
        items=[_routed("a", REEL_A)],
        page_items=(),
        blocks=blocks,
    )
    live = _Live(blocks)
    live.install(monkeypatch)
    return live, _apply(env)


def test_blank_page_appends_at_the_end(tmp_path, monkeypatch):
    live, out = _apply_blank(tmp_path, monkeypatch, [])
    assert [b["type"] for b in live.blocks] == ["bulleted_list_item"]
    assert out["placed"] == 1 and live.trashed == []


def test_paragraph_only_page_appends_after_it(tmp_path, monkeypatch):
    blocks = [_tblock("p1", "paragraph", [_span("my own note")])]
    live, out = _apply_blank(tmp_path, monkeypatch, blocks)
    assert [b["type"] for b in live.blocks] == ["paragraph", "bulleted_list_item"]
    assert live.blocks[0]["id"] == "p1" and out["placed"] == 1 and live.trashed == []


def test_apply_stops_before_trash_on_verify_mismatch(tmp_path, monkeypatch):
    env, _ = _stage_proposal(
        tmp_path, ops=[_place("a")], items=[_routed("a", REEL_A)], tables=TO_TABLE
    )
    live = _live(monkeypatch)
    live.corrupt_appends = True
    with pytest.raises(RuntimeError, match="verify"):
        _apply(env)
    assert "trash" not in live.events and live.related == [] and live.trashed == []


def test_apply_refuses_when_live_tree_changed(tmp_path, monkeypatch):
    env, _ = _stage_proposal(tmp_path, ops=[_place("a")], items=[_routed("a", REEL_A)])
    live = _live(monkeypatch)
    live.blocks[1]["bulleted_list_item"]["rich_text"] = [_span("edited by hand")]
    with pytest.raises(RuntimeError, match="changed since prepare"):
        _apply(env)
    assert "append" not in live.events


def test_apply_resumes_when_proposal_already_on_page(tmp_path, monkeypatch):
    env, _ = _stage_proposal(
        tmp_path, ops=[_place("a")], items=[_routed("a", REEL_A)], tables=TO_TABLE
    )
    live = _live(monkeypatch)
    live.fail_trash = True
    with pytest.raises(RuntimeError, match="trash failed"):
        _apply(env)
    appended = live.events.count("append")
    live.fail_trash = False
    live.events.clear()
    out = _apply(env)
    assert "append" not in live.events and live.trashed == ["e1"] and appended == 1
    assert out["placed"] == 1


def test_apply_resume_trashes_only_blocks_still_on_the_page(tmp_path, monkeypatch):
    env, _ = _stage_proposal(
        tmp_path, ops=[_place("a")], items=[_routed("a", REEL_A)], tables=TO_TABLE
    )
    live = _live(monkeypatch)
    real_write = dist.write_distributed
    state = {"fail": True}

    def flaky(env_, pid, version, notes=None):
        if state["fail"]:
            raise RuntimeError("items failed")
        return real_write(env_, pid, version, notes=notes)

    monkeypatch.setattr(dist, "write_distributed", flaky)
    with pytest.raises(RuntimeError, match="items failed"):
        _apply(env)
    assert live.trashed == ["e1"]
    state["fail"] = False
    out = _apply(env)  # e1 is already trashed: it must not be trashed a second time
    assert live.trashed == ["e1"] and out["placed"] == 1


def test_apply_never_writes_misrouted(tmp_path, monkeypatch):
    assert not hasattr(dist, "write_misrouted")


def test_apply_stamps_inbox_once_and_only_when_something_was_placed(tmp_path, monkeypatch):
    env, _ = _stage_proposal(
        tmp_path,
        ops=[_place("a"), _place("b")],
        items=[_routed("a", REEL_A), _routed("b", REEL_B)],
    )
    live = _live(monkeypatch)
    assert _apply(env)["inbox_added"] and live.events.count("action") == 1

    env2, _ = _stage_proposal(
        tmp_path / "second",
        ops=[],
        items=[_routed("a", REEL_A)],
        skipped=[{"id": "a", "reason": "already covered"}],
    )
    live2 = _live(monkeypatch)
    out = _apply(env2)
    assert out["skipped"] == 1 and not out["inbox_added"] and "action" not in live2.events
    assert live2.distributed == [("p-a", "already covered")] and live2.related == []


def test_apply_relation_only_for_items_on_the_live_page(tmp_path, monkeypatch):
    linkless = _routed("b", None)
    env, _ = _stage_proposal(
        tmp_path, ops=[_place("a"), _place("b")], items=[_routed("a", REEL_A), linkless]
    )
    live = _live(monkeypatch)
    out = _apply(env)
    assert live.related == ["p-a"] and out["placed"] == 1 and out["unverified"] == 1


def test_apply_leaves_an_item_in_no_op_routed(tmp_path, monkeypatch):
    env, _ = _stage_proposal(
        tmp_path, ops=[_place("a")], items=[_routed("a", REEL_A), _routed("b", REEL_B)]
    )
    live = _live(monkeypatch)
    out = _apply(env)
    assert out["unaccounted"] == 1 and live.related == ["p-a"]


def test_apply_writes_items_when_a_heading_op_names_no_item(tmp_path, monkeypatch):
    heading = {"op": "add_heading", "ref": "n1", "level": 2, "under": "h1", "after": "u1", "text": "6.1 New"}
    place = {**_place("a"), "under": "n1", "after": None}
    env, _ = _stage_proposal(tmp_path, ops=[heading, place], items=[_routed("a", REEL_A)])
    live = _live(monkeypatch)
    out = _apply(env)
    assert out["placed"] == 1 and live.related == ["p-a"]


def test_apply_refuses_when_the_staged_ops_break_a_guard(tmp_path, monkeypatch):
    bad = _place("a", points=[{"label": "Cost", "text": "99 dollars"}])
    env, _ = _stage_proposal(tmp_path, ops=[bad], items=[_routed("a", REEL_A)])
    live = _live(monkeypatch)
    with pytest.raises(RuntimeError, match="99"):
        _apply(env)
    assert live.events == []


def test_apply_removes_staged_files_only_after_success(tmp_path, monkeypatch):
    env, d = _stage_proposal(tmp_path, ops=[_place("a")], items=[_routed("a", REEL_A)])
    live = _live(monkeypatch)
    live.corrupt_appends = True
    with pytest.raises(RuntimeError):
        _apply(env)
    assert (d / "proposal.json").exists()
    live.corrupt_appends = False
    live.blocks = _page_blocks()
    _apply(env)
    assert not (d / "proposal.json").exists()


def test_apply_refuses_when_nothing_is_staged_or_not_filled(tmp_path):
    env = _env(tmp_path)
    with pytest.raises(RuntimeError, match="nothing staged"):
        _apply(env)
    env, d = _stage(tmp_path / "x", items=[_routed("a", REEL_A)])
    with pytest.raises(RuntimeError, match="not filled"):
        _apply(env)


def test_preview_lists_placed_skipped_and_unplaced_without_touching_notion(tmp_path, monkeypatch):
    env, _ = _stage_proposal(
        tmp_path,
        ops=[_place("a")],
        items=[
            _routed("a", REEL_A),
            _routed("b", REEL_B),
            _routed("c", "https://www.instagram.com/reel/CCC/"),
        ],
        skipped=[{"id": "b", "reason": "covered"}],
        tables=TO_TABLE,
    )

    def boom(*args, **kwargs):
        raise AssertionError("preview touched Notion")

    for name in (
        "get_blocks_deep",
        "append_children",
        "write_distributed",
        "set_knowledge_relation",
    ):
        monkeypatch.setattr(dist, name, boom)
    out = dist.preview(env, target="Page A")
    assert out.placed == [("a", "t-a", "add_entry")]
    assert out.skipped == [("b", "t-b", "covered")]
    assert out.unplaced == [("c", "t-c")]
    assert out.tables == 1 and out.violations == []
    assert "+- **Lead**" in out.diff_text


def test_preview_handles_a_heading_op_that_names_no_item(tmp_path):
    heading = {"op": "add_heading", "ref": "n1", "level": 2, "under": "h1", "after": "u1", "text": "6.1 New"}
    place = {**_place("a"), "under": "n1", "after": None}
    env, _ = _stage_proposal(
        tmp_path, ops=[heading, place], items=[_routed("a", REEL_A)]
    )
    out = dist.preview(env, target="Page A")
    assert out.placed == [("a", "t-a", "add_entry")]


def test_preview_reports_a_guard_violation(tmp_path):
    bad = _place("a", points=[{"label": "Cost", "text": "99 dollars"}])
    env, _ = _stage_proposal(tmp_path, ops=[bad], items=[_routed("a", REEL_A)])
    assert any("99" in v for v in dist.preview(env, target="Page A").violations)


# ---- rebuild keeps the user's text ------------------------------------------------------------

LINK_OLD = FOLDED
LINK_A = REEL_A
WRITE_KINDS = {"trash", "update", "reset", "unrelate"}


class _RebuildLive(_Live):
    """The live page plus the archive items pointing at it, one ordered event log."""

    def __init__(self, blocks, items):
        super().__init__(blocks)
        self.items = {i["page_id"]: copy.deepcopy(i) for i in items}
        self.mutate_on_unrelate = None

    def query_items_on_page(self, env, target, page_id):
        self.events.append("query")
        return [
            copy.deepcopy(i)
            for i in self.items.values()
            if page_id in i["knowledge_base"]
            or (i["route_target"] == target and i["status"] in ("Routed", "Distributed"))
        ]

    def remove_knowledge_relation(self, env, pid, kp):
        item = self.items[pid]
        if kp not in item["knowledge_base"]:
            return False
        self.events.append("unrelate")
        item["knowledge_base"] = [k for k in item["knowledge_base"] if k != kp]
        if self.mutate_on_unrelate:
            self.mutate_on_unrelate(self)
        return True

    def reset_item_to_routed(self, env, pid):
        self.events.append("reset")
        self.items[pid]["status"] = "Routed"

    def install(self, monkeypatch):
        super().install(monkeypatch)
        monkeypatch.setattr(dist, "get_knowledge_page", lambda env, name: "kp")
        monkeypatch.setattr(dist, "query_items_on_page", self.query_items_on_page)
        monkeypatch.setattr(dist, "remove_knowledge_relation", self.remove_knowledge_relation)
        monkeypatch.setattr(dist, "reset_item_to_routed", self.reset_item_to_routed)
        return self

    def writes(self):
        return [e for e in self.events if e in WRITE_KINDS]


def _row(pid, link, status="Distributed", *, related=True, target="Page A"):
    return {
        "page_id": pid,
        "source_id": pid,
        "title": f"t-{pid}",
        "ig_link": link,
        "status": status,
        "route_target": target,
        "knowledge_base": ["kp"] if related else [],
    }


def _rebuild_page():
    return [
        _tblock("h1", "heading_1", [_span("Workouts")]),
        _tblock("u1", "bulleted_list_item", [_span("my own tip")]),
        _tblock("e1", "bulleted_list_item", [_span("Old entry "), _span("t-old", LINK_OLD)]),
        _tblock("e2", "bulleted_list_item", [_span("A entry "), _span("t-a", LINK_A)]),
    ]


def _rebuild_env(tmp_path, guard=None):
    env = _env(tmp_path)
    if guard is not None:
        path = tmp_path / "guard.json"
        path.write_text(json.dumps({"Page A": {"blocks": guard}}), encoding="utf-8")
        env.kb_user_blocks = str(path)
    return env


def _rebuild(tmp_path, monkeypatch, blocks, items, guard=None):
    live = _RebuildLive(blocks, items).install(monkeypatch)
    return live, _rebuild_env(tmp_path, guard)


TWO_ITEMS = [_row("old", LINK_OLD), _row("a", LINK_A)]


def test_rebuild_trashes_only_isa_blocks(tmp_path, monkeypatch):
    live, env = _rebuild(tmp_path, monkeypatch, _rebuild_page(), TWO_ITEMS)
    counts = dist.rebuild(env, target="Page A")
    assert live.trashed == ["e1", "e2"]  # the user's bullet and the anchor heading stay
    assert counts["isa_blocks_trashed"] == 2


@pytest.mark.parametrize(
    "blocks",
    [
        [],
        [_tblock("p1", "paragraph", [_span("my own note")])],
        [
            _tblock("p1", "paragraph", [_span("my own note")]),
            _tblock("e2", "bulleted_list_item", [_span("A entry "), _span("t-a", LINK_A)]),
        ],
    ],
    ids=["empty", "paragraph-only", "entry-without-heading"],
)
def test_rebuild_and_preview_refuse_a_page_with_no_heading_1(tmp_path, monkeypatch, blocks):
    live, env = _rebuild(tmp_path, monkeypatch, blocks, TWO_ITEMS)
    for call in (dist.rebuild_preview, dist.rebuild):
        with pytest.raises(RuntimeError) as refused:
            call(env, target="Page A")
        message = str(refused.value)
        assert "'Page A'" in message
        assert "nothing was changed" in message and "no items were reset" in message
        assert "has no heading_1" in message and "could delete your text" in message
        assert "add a heading_1 above the content" in message
        assert "Normal distribute runs still add entries" in message
    assert live.writes() == []
    assert all(i["status"] == "Distributed" for i in live.items.values())
    assert not (dist.staging_dir(env, "Page A") / "rebuild-links.json").exists()


def test_rebuild_strips_merged_tail_to_prefix(tmp_path, monkeypatch):
    blocks = _rebuild_page() + [
        _tblock(
            "m1",
            "bulleted_list_item",
            [_span("my tip"), _span(" — more "), _span("t-a", LINK_A)],
        )
    ]
    guard = [
        {
            "id": "m1",
            "kind": "merged",
            "sha256": kb_tree.text_sha256("my tip"),
            "user_prefix_chars": 6,
        }
    ]
    live, env = _rebuild(tmp_path, monkeypatch, blocks, TWO_ITEMS, guard)
    counts = dist.rebuild(env, target="Page A")
    kept = live._find("m1")[0]["bulleted_list_item"]["rich_text"]
    assert [s["text"]["content"] for s in kept] == ["my tip"]
    assert "m1" not in live.trashed and counts["tails_stripped"] == 1


def test_rebuild_keeps_unrecorded_merged_block_and_its_item(tmp_path, monkeypatch):
    blocks = _rebuild_page()[:3] + [
        _tblock("k1", "bulleted_list_item", [_span("mine "), _span("t-a", LINK_A)])
    ]
    guard = [{"id": "k1", "kind": "yours", "sha256": kb_tree.text_sha256("mine t-a")}]
    live, env = _rebuild(tmp_path, monkeypatch, blocks, TWO_ITEMS, guard)
    preview = dist.rebuild_preview(env, target="Page A")
    assert preview.unrecorded_merged == ["k1"]
    counts = dist.rebuild(env, target="Page A")
    assert live.items["a"]["status"] == "Distributed"
    assert live.items["a"]["knowledge_base"] == ["kp"]
    assert live.items["old"]["status"] == "Routed"
    assert "k1" not in live.trashed and counts["kept_distributed"] == 1


def test_rebuild_resets_items_to_routed_keeping_target(tmp_path, monkeypatch):
    items = [
        _row("old", LINK_OLD),
        _row("mis", "https://www.instagram.com/reel/MIS/", "Misrouted"),
        _row("ext", "https://www.instagram.com/reel/EXT/", "Extracted"),
    ]
    live, env = _rebuild(tmp_path, monkeypatch, _rebuild_page()[:3], items)
    counts = dist.rebuild(env, target="Page A")
    assert [live.items[p]["status"] for p in ("old", "mis", "ext")] == [
        "Routed",
        "Routed",
        "Extracted",
    ]
    assert all(i["knowledge_base"] == [] for i in live.items.values())
    assert all(i["route_target"] == "Page A" for i in live.items.values())
    assert counts["items_reset"] == 2 and counts["relations_removed"] == 3


def test_rebuild_trashes_heading_emptied_by_it_but_not_users_empty_heading(tmp_path, monkeypatch):
    blocks = [
        _tblock("h1", "heading_1", [_span("Workouts")]),
        _tblock("h2", "heading_2", [_span("Sub")]),
        _tblock("e2", "bulleted_list_item", [_span("A entry "), _span("t-a", LINK_A)]),
        _tblock("h3", "heading_2", [_span("Mine, empty")]),
    ]
    live, env = _rebuild(tmp_path, monkeypatch, blocks, [_row("a", LINK_A)])
    counts = dist.rebuild(env, target="Page A")
    assert live.trashed == ["e2", "h2"] and counts["headings_trashed"] == 1


def test_rebuild_refuses_when_guard_violation_predicted(tmp_path, monkeypatch):
    isa = _tblock(
        "e1",
        "bulleted_list_item",
        [_span("Old entry "), _span("t-old", LINK_OLD)],
        children=[_tblock("c1", "bulleted_list_item", [_span("my note under it")])],
    )
    blocks = [_tblock("h1", "heading_1", [_span("Workouts")]), isa]
    guard = [{"id": "c1", "kind": "yours", "sha256": kb_tree.text_sha256("my note under it")}]
    live, env = _rebuild(tmp_path, monkeypatch, blocks, [_row("old", LINK_OLD)], guard)
    with pytest.raises(RuntimeError, match="user block c1"):
        dist.rebuild(env, target="Page A")
    assert live.writes() == []


def test_rebuild_refuses_a_quick_access_heading_in_the_region(tmp_path, monkeypatch):
    blocks = _rebuild_page() + [_tblock("qa", "heading_2", [_span("🔗 Quick Access")])]
    live, env = _rebuild(tmp_path, monkeypatch, blocks, TWO_ITEMS)
    with pytest.raises(RuntimeError, match="Quick Access"):
        dist.rebuild(env, target="Page A")
    assert live.writes() == []


def test_rebuild_refuses_when_the_page_changes_during_the_item_loop(tmp_path, monkeypatch):
    live, env = _rebuild(tmp_path, monkeypatch, _rebuild_page(), TWO_ITEMS)
    live.mutate_on_unrelate = lambda page: page.blocks.append(
        _tblock("late", "bulleted_list_item", [_span("typed meanwhile")])
    )
    with pytest.raises(RuntimeError, match="changed during rebuild"):
        dist.rebuild(env, target="Page A")
    assert live.trashed == []


def test_rebuild_rerun_is_noop(tmp_path, monkeypatch):
    live, env = _rebuild(tmp_path, monkeypatch, _rebuild_page(), TWO_ITEMS)
    dist.rebuild(env, target="Page A")
    done = list(live.writes())
    counts = dist.rebuild(env, target="Page A")
    assert live.writes() == done
    assert counts["isa_blocks_trashed"] == 0 and counts["items_reset"] == 0


def test_rebuild_clears_the_staging_files(tmp_path, monkeypatch):
    live, env = _rebuild(tmp_path, monkeypatch, _rebuild_page(), TWO_ITEMS)
    staged = dist.staging_dir(env, "Page A") / "batch.json"
    staged.write_text("{}", encoding="utf-8")
    dist.rebuild(env, target="Page A")
    assert not staged.exists()


def test_rebuild_preview_counts_without_writing(tmp_path, monkeypatch):
    live, env = _rebuild(tmp_path, monkeypatch, _rebuild_page(), TWO_ITEMS)
    preview = dist.rebuild_preview(env, target="Page A")
    assert preview.isa_blocks == 2 and preview.merged_tails == 0
    assert preview.user_blocks_kept == 2 and preview.headings_emptied == []
    assert [(sid, status) for sid, _, status in preview.items] == [
        ("old", "Distributed"),
        ("a", "Distributed"),
    ]
    assert live.writes() == []


def test_rebuild_rerun_after_an_interrupted_run_still_trashes_isa_entries(tmp_path, monkeypatch):
    live, env = _rebuild(tmp_path, monkeypatch, _rebuild_page(), TWO_ITEMS)
    live.mutate_on_unrelate = lambda page: page.blocks.append(
        _tblock("late", "bulleted_list_item", [_span("typed meanwhile")])
    )
    with pytest.raises(RuntimeError, match="changed during rebuild"):
        dist.rebuild(env, target="Page A")
    live.mutate_on_unrelate = None
    counts = dist.rebuild(env, target="Page A")
    assert live.trashed == ["e1", "e2"] and counts["isa_blocks_trashed"] == 2
    assert "late" not in live.trashed


def test_rebuild_keeps_a_toggle_heading_that_holds_a_user_block(tmp_path, monkeypatch):
    heading = _tblock(
        "h2",
        "heading_2",
        [_span("Sub")],
        children=[_tblock("c1", "bulleted_list_item", [_span("my note under it")])],
    )
    blocks = [
        _tblock("h1", "heading_1", [_span("Workouts")]),
        heading,
        _tblock("e2", "bulleted_list_item", [_span("A entry "), _span("t-a", LINK_A)]),
    ]
    live, env = _rebuild(tmp_path, monkeypatch, blocks, [_row("a", LINK_A)])
    counts = dist.rebuild(env, target="Page A")
    assert live.trashed == ["e2"] and counts["headings_trashed"] == 0
