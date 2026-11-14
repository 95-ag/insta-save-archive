import copy
import json
import re
import types
from pathlib import Path

import pytest

from insta_save.backends.base import TerminalBackendError
from insta_save.config.routes import Routes
from insta_save.markdown_blocks import blocks_to_markdown
from insta_save.stages import distribute as dist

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
    kb_user_blocks = "no-such-guard-file.json"


class _Vocab:
    content_types = CTYPES


class _Budgets:
    max_items = 10
    char_budget = 10000


def _env(tmp_path):
    env = _Env()
    env.tmp_dir = str(tmp_path)
    return env


def _h1(text, bid="h1"):
    return {
        "id": bid,
        "type": "heading_1",
        "heading_1": {"rich_text": [{"plain_text": text, "annotations": {"bold": False}}]},
    }


def _bullet(text, bid):
    return {
        "id": bid,
        "type": "bulleted_list_item",
        "bulleted_list_item": {"rich_text": [{"plain_text": text, "annotations": {"bold": False}}]},
    }


ROUTES = Routes(
    by_tag=[("fitness-workouts", "Page A"), ("mobility-posture", "Page A"), ("web-dev", "Page C")]
)


def test_content_blocks_starts_at_the_first_h1():
    blocks = [
        {"id": "toc", "type": "table_of_contents", "table_of_contents": {}},
        {"id": "d", "type": "divider", "divider": {}},
        _h1("Workouts"),
        _bullet("a", "b1"),
    ]
    assert [b["id"] for b in dist._content_blocks(blocks)] == ["h1", "b1"]


def test_content_blocks_refuses_when_quick_access_is_an_h1():
    with pytest.raises(RuntimeError, match="Quick Access"):
        dist._content_blocks([_h1("🔗 Quick Access")])


def _read_block(bid, btype, text="", *, has_children=False):
    body = {}
    if btype != "divider":
        spans = [{"plain_text": text, "annotations": {"bold": False}, "href": None}] if text else []
        body = {"rich_text": spans}
    return {"id": bid, "type": btype, "has_children": has_children, btype: body}


def _to_read_shape(block, bid):
    btype = block["type"]
    spans = []
    for span in block[btype]["rich_text"]:
        text = span["text"]
        spans.append(
            {
                "plain_text": text["content"],
                "annotations": {"bold": bool((span.get("annotations") or {}).get("bold"))},
                "href": (text.get("link") or {}).get("url"),
            }
        )
    return {"id": bid, "type": btype, "has_children": False, btype: {"rich_text": spans}}


class _FakePage:
    """A live page's ordered top-level blocks, mutated the way the Notion adapter would."""

    WRITES = {
        "replace_section_blocks",
        "set_heading_text",
        "set_knowledge_relation",
        "write_distributed",
    }

    def __init__(self, blocks, *, fail_on_replace=False):
        self.blocks = copy.deepcopy(blocks)
        self.log = []
        self.fail_on_replace = fail_on_replace
        self._ids = 0

    def patch(self, monkeypatch):
        for name in ("get_page_blocks", *self.WRITES):
            monkeypatch.setattr(dist, name, getattr(self, name))
        return self

    def writes(self):
        return [entry for entry in self.log if entry[0] in self.WRITES]

    def ids(self):
        return [b["id"] for b in self.blocks]

    def render(self):
        return blocks_to_markdown(dist._content_blocks(self.blocks))

    def get_page_blocks(self, env, pid):
        self.log.append(("get_page_blocks", pid))
        return copy.deepcopy(self.blocks)

    def replace_section_blocks(self, env, pid, *, after_block_id, delete_block_ids, blocks):
        self.log.append(("replace_section_blocks", after_block_id, list(delete_block_ids)))
        if self.fail_on_replace:
            raise RuntimeError("notion down")
        self.blocks = [b for b in self.blocks if b["id"] not in delete_block_ids]
        position = self.ids().index(after_block_id) + 1
        last = after_block_id
        for block in blocks:
            self._ids += 1
            last = f"new{self._ids}"
            self.blocks.insert(position, _to_read_shape(block, last))
            position += 1
        return last

    def set_heading_text(self, env, bid, text):
        self.log.append(("set_heading_text", bid, text))
        block = next(b for b in self.blocks if b["id"] == bid)
        block["heading_1"]["rich_text"] = (
            [{"plain_text": text, "annotations": {"bold": False}, "href": None}] if text else []
        )

    def set_knowledge_relation(self, env, pid, kp):
        self.log.append(("set_knowledge_relation", pid, kp))
        return True

    def write_distributed(self, env, pid, version, notes=None):
        self.log.append(("write_distributed", pid, notes))


# ---------------------------------------------------------------------------
# preview
# ---------------------------------------------------------------------------


class _RebuildPage(_FakePage):
    """A live page plus the archive items pointing at it, sharing ONE ordered call log so a
    test can assert that every item write precedes every page write."""

    ITEM_WRITES = {"remove_knowledge_relation", "reset_item_to_tagged"}
    PAGE_WRITES = {"replace_section_blocks", "set_heading_text"}
    WRITES = _FakePage.WRITES | ITEM_WRITES

    def __init__(self, blocks, items=(), *, fail_on_reset=None):
        super().__init__(blocks)
        self.items = {item["page_id"]: copy.deepcopy(item) for item in items}
        self.fail_on_reset = fail_on_reset

    def patch(self, monkeypatch):
        super().patch(monkeypatch)
        for name in ("get_knowledge_page", "query_items_for_rebuild"):
            monkeypatch.setattr(dist, name, getattr(self, name))
        return self

    def get_knowledge_page(self, env, name):
        self.log.append(("get_knowledge_page", name))
        return "kp"

    def query_items_for_rebuild(self, env, target, page_id):
        self.log.append(("query_items_for_rebuild", target, page_id))
        return [
            {k: item[k] for k in ("page_id", "source_id", "title", "status", "knowledge_base")}
            for item in copy.deepcopy(list(self.items.values()))
            if page_id in item["knowledge_base"]
            or (item["route_target"] == target and item["status"] in {"Distributed", "Misrouted"})
        ]

    def remove_knowledge_relation(self, env, pid, kp):
        self.log.append(("remove_knowledge_relation", pid, kp))
        item = self.items[pid]
        if kp not in item["knowledge_base"]:
            return False
        item["knowledge_base"] = [k for k in item["knowledge_base"] if k != kp]
        return True

    def reset_item_to_tagged(self, env, pid):
        self.log.append(("reset_item_to_tagged", pid))
        if pid == self.fail_on_reset:
            raise RuntimeError("notion down")
        self.items[pid].update(
            status="Tagged", route_target=None, distribute_notes=None, distribute_version=None
        )

    def page_writes(self):
        return [entry for entry in self.log if entry[0] in self.PAGE_WRITES]


def _archive_item(pid, status, *, knowledge_base=(), route_target="Page A", title=None):
    return {
        "page_id": pid,
        "source_id": f"s-{pid}",
        "title": title,
        "status": status,
        "route_target": route_target,
        "knowledge_base": list(knowledge_base),
        "distribute_notes": "note",
        "distribute_version": "v",
    }


def _distributed_page_blocks():
    return [
        {"id": "toc", "type": "table_of_contents", "has_children": False},
        _read_block("qa", "heading_2", "🔗 Quick Access"),
        _read_block("qdv", "divider"),
        _read_block("qp", "paragraph", "links"),
        _read_block("hx", "heading_1", "X"),
        _read_block("x2", "heading_2", "X topic"),
        _read_block("xb", "bulleted_list_item", "x tip"),
        _read_block("xp", "paragraph", "x prose"),
        _read_block("dv", "divider"),
        _read_block("ep", "paragraph"),
        _read_block("hy", "heading_1", "Y"),
        _read_block("y3", "heading_3", "Y detail"),
        _read_block("yb", "bulleted_list_item", "y tip"),
    ]


def _rebuild_items():
    return [
        _archive_item("folded", "Distributed", knowledge_base=["other-kp", "kp"], title="F"),
        _archive_item("skipped", "Distributed"),
        _archive_item("dropped", "Misrouted", title="D"),
        _archive_item("moved", "Routed", knowledge_base=["kp"], route_target="Page B"),
        _archive_item("pending", "Routed"),
    ]


_TEMPLATE_ABOVE = ["toc", "qa", "qdv", "qp"]


def test_rebuild_preview_reports_sections_counts_and_items_without_writing(tmp_path, monkeypatch):
    page = _RebuildPage(_distributed_page_blocks(), _rebuild_items()).patch(monkeypatch)
    result = dist.rebuild_preview(_env(tmp_path), target="Page A")
    assert result == dist.RebuildPreview(
        sections=[("X", 3), ("Y", 3)],
        blocks_to_delete=6,
        blocks_kept=2,
        items=[
            ("s-folded", "F", "Distributed"),
            ("s-skipped", None, "Distributed"),
            ("s-dropped", "D", "Misrouted"),
            ("s-moved", None, "Routed"),
        ],
        relations_only=[],
        refused=[],
        heading_needs_clearing=True,
    )
    assert page.writes() == []


def test_rebuild_preview_reports_refusals(tmp_path, monkeypatch):
    blocks = _distributed_page_blocks() + [
        _read_block("hz", "heading_1", "Z", has_children=True),
        _read_block("zn", "numbered_list_item", "hidden"),
        _read_block("zc", "bulleted_list_item", "parent", has_children=True),
    ]
    page = _RebuildPage(blocks).patch(monkeypatch)
    result = dist.rebuild_preview(_env(tmp_path), target="Page A")
    assert result.refused == [("Z", ["has_children", "numbered_list_item"])]
    assert page.writes() == []


@pytest.mark.parametrize(
    "bad_blocks, kind",
    [
        ([_read_block("zn", "numbered_list_item", "hidden")], "numbered_list_item"),
        ([_read_block("zc", "bulleted_list_item", "parent", has_children=True)], "has_children"),
        ([{"id": "zt", "type": "toggle", "has_children": False, "toggle": {}}], "toggle"),
    ],
)
def test_rebuild_refuses_unshowable_content_before_any_write(
    tmp_path, monkeypatch, bad_blocks, kind
):
    blocks = _distributed_page_blocks() + [_read_block("hz", "heading_1", "Z")] + bad_blocks
    page = _RebuildPage(blocks, _rebuild_items()).patch(monkeypatch)
    before_items = copy.deepcopy(page.items)
    with pytest.raises(RuntimeError, match=rf"section 'Z' holds blocks .*{kind}") as exc:
        dist.rebuild(_env(tmp_path), target="Page A")
    assert "'X'" not in str(exc.value) and "'Y'" not in str(exc.value)
    assert page.writes() == []
    assert page.items == before_items


def test_rebuild_refuses_a_heading_1_with_children(tmp_path, monkeypatch):
    blocks = _distributed_page_blocks()
    blocks[10] = _read_block("hy", "heading_1", "Y", has_children=True)
    page = _RebuildPage(blocks, _rebuild_items()).patch(monkeypatch)
    with pytest.raises(RuntimeError, match=r"section 'Y' holds blocks .*has_children"):
        dist.rebuild(_env(tmp_path), target="Page A")
    assert page.writes() == []


def test_rebuild_writes_every_item_before_touching_the_page(tmp_path, monkeypatch):
    page = _RebuildPage(_distributed_page_blocks(), _rebuild_items()).patch(monkeypatch)
    dist.rebuild(_env(tmp_path), target="Page A")
    kinds = [entry[0] for entry in page.writes()]
    last_item_write = max(i for i, k in enumerate(kinds) if k in _RebuildPage.ITEM_WRITES)
    first_page_write = min(i for i, k in enumerate(kinds) if k in _RebuildPage.PAGE_WRITES)
    assert last_item_write < first_page_write


def test_rebuild_resets_scoped_items_and_preserves_other_relations(tmp_path, monkeypatch):
    page = _RebuildPage(_distributed_page_blocks(), _rebuild_items()).patch(monkeypatch)
    counts = dist.rebuild(_env(tmp_path), target="Page A")
    assert page.items["folded"]["knowledge_base"] == ["other-kp"]
    for pid in ("folded", "skipped", "dropped", "moved"):
        item = page.items[pid]
        assert item["status"] == "Tagged" and item["route_target"] is None
        assert item["distribute_notes"] is None and item["distribute_version"] is None
        assert "kp" not in item["knowledge_base"]
    assert page.items["pending"]["status"] == "Routed"
    assert page.items["pending"]["route_target"] == "Page A"
    assert counts == {
        "items_reset": 4,
        "relations_removed": 2,
        "relations_only": 0,
        "blocks_deleted": 6,
        "heading_cleared": True,
        "page_skipped": False,
    }


def test_rebuild_restores_the_page_to_its_template(tmp_path, monkeypatch):
    page = _RebuildPage(_distributed_page_blocks(), _rebuild_items()).patch(monkeypatch)
    dist.rebuild(_env(tmp_path), target="Page A")
    assert page.ids() == _TEMPLATE_ABOVE + ["hx", "dv", "ep"]
    assert page.blocks[: len(_TEMPLATE_ABOVE)] == _distributed_page_blocks()[: len(_TEMPLATE_ABOVE)]
    assert dist._heading_text(page.blocks[4]) == ""
    assert ("set_heading_text", "hx", "") in page.log


def test_rebuild_stops_before_the_page_when_an_item_write_fails(tmp_path, monkeypatch):
    page = _RebuildPage(
        _distributed_page_blocks(), _rebuild_items(), fail_on_reset="skipped"
    ).patch(monkeypatch)
    with pytest.raises(RuntimeError, match="notion down"):
        dist.rebuild(_env(tmp_path), target="Page A")
    assert page.page_writes() == []
    assert page.ids() == [b["id"] for b in _distributed_page_blocks()]


def test_rebuild_clears_the_staging_files(tmp_path, monkeypatch):
    page = _RebuildPage(_distributed_page_blocks(), _rebuild_items()).patch(monkeypatch)
    env = _env(tmp_path)
    d = dist.staging_dir(env, "Page A")
    for name in dist._STAGED_FILES:
        (d / name).write_text("stale", encoding="utf-8")
    dist.rebuild(env, target="Page A")
    assert not any((d / name).exists() for name in dist._STAGED_FILES)


def test_rebuild_twice_makes_no_writes_the_second_time(tmp_path, monkeypatch):
    page = _RebuildPage(_distributed_page_blocks(), _rebuild_items()).patch(monkeypatch)
    env = _env(tmp_path)
    dist.rebuild(env, target="Page A")
    after_first = len(page.log)
    counts = dist.rebuild(env, target="Page A")
    assert [e for e in page.log[after_first:] if e[0] in page.WRITES] == []
    assert counts == {
        "items_reset": 0,
        "relations_removed": 0,
        "relations_only": 0,
        "blocks_deleted": 0,
        "heading_cleared": False,
        "page_skipped": False,
    }


def test_rebuild_resets_items_but_skips_a_page_with_no_heading_1(tmp_path, monkeypatch):
    blocks = [
        {"id": "toc", "type": "table_of_contents", "has_children": False},
        _read_block("qa", "heading_2", "🔗 Quick Access"),
        _read_block("qp", "paragraph", "links"),
    ]
    page = _RebuildPage(blocks, _rebuild_items()).patch(monkeypatch)
    counts = dist.rebuild(_env(tmp_path), target="Page A")
    assert page.page_writes() == []
    assert page.ids() == ["toc", "qa", "qp"]
    assert page.items["folded"]["status"] == "Tagged"
    assert counts == {
        "items_reset": 4,
        "relations_removed": 2,
        "relations_only": 0,
        "blocks_deleted": 0,
        "heading_cleared": False,
        "page_skipped": True,
    }


# ---------------------------------------------------------------------------
# rebuild — review fix round 1
# ---------------------------------------------------------------------------


def test_rebuild_refuses_a_quick_access_block_inside_a_section(tmp_path, monkeypatch):
    blocks = _distributed_page_blocks() + [
        _read_block("hz", "heading_1", "Z"),
        _read_block("zq", "heading_2", "🔗 Quick Access"),
    ]
    page = _RebuildPage(blocks, _rebuild_items()).patch(monkeypatch)
    before_items = copy.deepcopy(page.items)
    with pytest.raises(RuntimeError, match=r"section 'Z' holds the Quick Access section") as exc:
        dist.rebuild(_env(tmp_path), target="Page A")
    assert "'X'" not in str(exc.value) and "'Y'" not in str(exc.value)
    assert page.writes() == []
    assert page.items == before_items


def test_rebuild_preview_reports_a_quick_access_refusal(tmp_path, monkeypatch):
    blocks = _distributed_page_blocks() + [
        _read_block("hz", "heading_1", "Z"),
        _read_block("zq", "heading_2", "🔗 Quick Access"),
    ]
    page = _RebuildPage(blocks).patch(monkeypatch)
    result = dist.rebuild_preview(_env(tmp_path), target="Page A")
    assert result.refused == [("Z", ["quick_access"])]
    assert page.writes() == []


# ---------------------------------------------------------------------------
# rebuild preview — review fix round 2 (R5): dirty-anchor visibility
# ---------------------------------------------------------------------------


def test_rebuild_preview_heading_needs_clearing_true_when_anchor_has_text(tmp_path, monkeypatch):
    page = _RebuildPage(_distributed_page_blocks(), _rebuild_items()).patch(monkeypatch)
    result = dist.rebuild_preview(_env(tmp_path), target="Page A")
    assert result.heading_needs_clearing is True


def test_rebuild_preview_heading_needs_clearing_false_when_anchor_already_empty(
    tmp_path, monkeypatch
):
    blocks = [
        {"id": "toc", "type": "table_of_contents", "has_children": False},
        _read_block("qa", "heading_2", "🔗 Quick Access"),
        _read_block("qp", "paragraph", "links"),
        _read_block("anchor", "heading_1"),
        _read_block("dv", "divider"),
        _read_block("ep", "paragraph"),
    ]
    page = _RebuildPage(blocks).patch(monkeypatch)
    result = dist.rebuild_preview(_env(tmp_path), target="Page A")
    assert result.heading_needs_clearing is False


def test_rebuild_preview_heading_needs_clearing_false_when_no_heading_1(tmp_path, monkeypatch):
    blocks = [
        {"id": "toc", "type": "table_of_contents", "has_children": False},
        _read_block("qa", "heading_2", "🔗 Quick Access"),
        _read_block("qp", "paragraph", "links"),
    ]
    page = _RebuildPage(blocks).patch(monkeypatch)
    result = dist.rebuild_preview(_env(tmp_path), target="Page A")
    assert result.heading_needs_clearing is False


def test_rebuild_resets_before_removing_the_relation_so_a_failed_removal_can_resume(
    tmp_path, monkeypatch
):
    page = _RebuildPage(_distributed_page_blocks(), _rebuild_items()).patch(monkeypatch)
    real_remove = page.remove_knowledge_relation

    def _fail_on_folded(env, pid, kp):
        if pid == "folded":
            raise RuntimeError("notion down")
        return real_remove(env, pid, kp)

    monkeypatch.setattr(dist, "remove_knowledge_relation", _fail_on_folded)
    with pytest.raises(RuntimeError, match="notion down"):
        dist.rebuild(_env(tmp_path), target="Page A")
    assert page.page_writes() == []
    # reset already ran before the relation removal that then failed
    assert page.items["folded"]["status"] == "Tagged"
    assert "kp" in page.items["folded"]["knowledge_base"]

    monkeypatch.setattr(dist, "remove_knowledge_relation", real_remove)
    counts = dist.rebuild(_env(tmp_path), target="Page A")
    assert "kp" not in page.items["folded"]["knowledge_base"]
    assert counts["relations_removed"] >= 1
    assert page.page_writes() != []


def test_rebuild_only_removes_the_relation_for_an_item_distribute_does_not_own(
    tmp_path, monkeypatch
):
    stale = _archive_item("stale", "Extracted", knowledge_base=["kp"], route_target=None, title="S")
    page = _RebuildPage(_distributed_page_blocks(), [*_rebuild_items(), stale]).patch(monkeypatch)
    counts = dist.rebuild(_env(tmp_path), target="Page A")
    assert page.items["stale"]["status"] == "Extracted"
    assert page.items["stale"]["route_target"] is None
    assert "kp" not in page.items["stale"]["knowledge_base"]
    assert counts["relations_only"] == 1
    # the owned-status items are unaffected by the addition
    assert page.items["folded"]["status"] == "Tagged"


def test_rebuild_preview_marks_relation_only_items(tmp_path, monkeypatch):
    stale = _archive_item("stale", "Extracted", knowledge_base=["kp"], route_target=None, title="S")
    page = _RebuildPage(_distributed_page_blocks(), [*_rebuild_items(), stale]).patch(monkeypatch)
    result = dist.rebuild_preview(_env(tmp_path), target="Page A")
    assert ("s-stale", "S", "Extracted") in result.relations_only
    assert ("s-stale", "S", "Extracted") in result.items
    assert page.writes() == []


def test_rebuild_refuses_when_the_page_changes_during_the_item_loop(tmp_path, monkeypatch):
    page = _RebuildPage(_distributed_page_blocks(), _rebuild_items()).patch(monkeypatch)
    real_get = page.get_page_blocks
    calls = {"n": 0}

    def _get_page_blocks(env, pid):
        calls["n"] += 1
        if calls["n"] == 2:
            page.blocks.append(_read_block("zc", "bulleted_list_item", "parent", has_children=True))
        return real_get(env, pid)

    monkeypatch.setattr(dist, "get_page_blocks", _get_page_blocks)
    with pytest.raises(RuntimeError, match="changed during rebuild"):
        dist.rebuild(_env(tmp_path), target="Page A")
    assert page.page_writes() == []
    # items were already reset before the fresh check fired
    assert page.items["folded"]["status"] == "Tagged"


def test_rebuild_page_step_failure_leaves_items_reset_and_a_rerun_completes_the_page(
    tmp_path, monkeypatch
):
    page = _RebuildPage(_distributed_page_blocks(), _rebuild_items()).patch(monkeypatch)
    real_replace = page.replace_section_blocks

    def _fail_once(env, pid, **kw):
        monkeypatch.setattr(dist, "replace_section_blocks", real_replace)
        raise RuntimeError("notion down")

    monkeypatch.setattr(dist, "replace_section_blocks", _fail_once)
    with pytest.raises(RuntimeError, match="failed while clearing"):
        dist.rebuild(_env(tmp_path), target="Page A")
    for pid in ("folded", "skipped", "dropped", "moved"):
        assert page.items[pid]["status"] == "Tagged"
    assert page.page_writes() == []

    counts = dist.rebuild(_env(tmp_path), target="Page A")
    assert counts["items_reset"] == 0  # already reset on the failed attempt
    assert page.ids() == _TEMPLATE_ABOVE + ["hx", "dv", "ep"]


# ---------------------------------------------------------------------------
# rebuild — review fix round 2
# ---------------------------------------------------------------------------


def test_rebuild_does_not_refuse_a_bullet_that_merely_mentions_quick_access(tmp_path, monkeypatch):
    blocks = _distributed_page_blocks() + [
        _read_block("hz", "heading_1", "Z"),
        _read_block("zb", "bulleted_list_item", "Pin it to the Quick Access toolbar"),
    ]
    page = _RebuildPage(blocks, _rebuild_items()).patch(monkeypatch)
    dist.rebuild(_env(tmp_path), target="Page A")
    # Z was an ordinary (non-first) section, so it — bullet included — was deleted normally,
    # not refused.
    assert page.ids() == _TEMPLATE_ABOVE + ["hx", "dv", "ep"]


def test_rebuild_preview_does_not_flag_a_bullet_that_merely_mentions_quick_access(
    tmp_path, monkeypatch
):
    blocks = _distributed_page_blocks() + [
        _read_block("hz", "heading_1", "Z"),
        _read_block("zb", "bulleted_list_item", "Pin it to the Quick Access toolbar"),
    ]
    page = _RebuildPage(blocks).patch(monkeypatch)
    result = dist.rebuild_preview(_env(tmp_path), target="Page A")
    assert result.refused == []


def test_rebuild_heading_clear_failure_uses_the_rebuild_wording(tmp_path, monkeypatch):
    page = _RebuildPage(_distributed_page_blocks(), _rebuild_items()).patch(monkeypatch)

    def _fail_heading(env, bid, text):
        raise RuntimeError("notion down")

    monkeypatch.setattr(dist, "set_heading_text", _fail_heading)
    with pytest.raises(RuntimeError, match="failed while clearing") as exc:
        dist.rebuild(_env(tmp_path), target="Page A")
    assert "items were already reset" in str(exc.value)
    for pid in ("folded", "skipped", "dropped", "moved"):
        assert page.items[pid]["status"] == "Tagged"
    # the block delete already landed before the heading-clear call that then failed
    assert page.ids() == _TEMPLATE_ABOVE + ["hx", "dv", "ep"]


def test_rebuild_reraises_fresh_read_template_error_with_rebuild_wording(tmp_path, monkeypatch):
    page = _RebuildPage(_distributed_page_blocks(), _rebuild_items()).patch(monkeypatch)
    real_get = page.get_page_blocks
    calls = {"n": 0}

    def _get_page_blocks(env, pid):
        calls["n"] += 1
        if calls["n"] == 2:
            qa = next(b for b in page.blocks if b["id"] == "qa")
            qa["type"] = "heading_1"
            qa["heading_1"] = qa.pop("heading_2")
        return real_get(env, pid)

    monkeypatch.setattr(dist, "get_page_blocks", _get_page_blocks)
    with pytest.raises(RuntimeError, match="items were already reset") as exc:
        dist.rebuild(_env(tmp_path), target="Page A")
    assert "nothing on the page was deleted" in str(exc.value)
    assert "Quick Access" in str(exc.value)
    assert page.page_writes() == []
    # items were already reset before the fresh re-read that then failed
    assert page.items["folded"]["status"] == "Tagged"


# ---- prepare and fill on the block tree ------------------------------------------------------

from insta_save import kb_tree  # noqa: E402
from insta_save.kb_tree import build_tree, classify, tree_to_json  # noqa: E402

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


def _stage_proposal(tmp_path, *, ops, items, skipped=(), tables=None, page_items=(OLD_ITEM,)):
    env, d = _stage(tmp_path, items=items, page_items=page_items)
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


def test_preview_reports_a_guard_violation(tmp_path):
    bad = _place("a", points=[{"label": "Cost", "text": "99 dollars"}])
    env, _ = _stage_proposal(tmp_path, ops=[bad], items=[_routed("a", REEL_A)])
    assert any("99" in v for v in dist.preview(env, target="Page A").violations)
