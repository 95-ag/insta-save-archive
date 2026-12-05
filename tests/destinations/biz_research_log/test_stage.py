import json
import types
from dataclasses import replace
from pathlib import Path

import pytest

from insta_save.destinations.biz_research_log.match import IdbRow, normalise_domain, normalise_handle
from insta_save.destinations.biz_research_log import stage as intel
from insta_save.destinations.biz_research_log.cells import FieldValue
from insta_save.destinations.biz_research_log.config import IntelConfig

LINK_A = "https://www.instagram.com/reel/AAA/"
LINK_B = "https://www.instagram.com/reel/BBB/"
OPTIONS = {
    "Category": {"Rival", "Inspo", "Lesson", "Vendor"},
    "Region": {"Narnia", "US"},
    "Method": {"Lino Block", "Sewn"},
    "Source": {"Feed", "Pinterest"},
    "Research Status": {"Imported", "Enriched", "Reviewed"},
}


class _Env:
    def __init__(self, root: Path):
        self.tmp_dir = str(root / "tmp")
        self.data_dir = str(root / "data")
        self.intel_version = "v1.0-intel"


@pytest.fixture
def env(tmp_path):
    return _Env(tmp_path)


class FakeIdb:
    """An in-memory research database standing in for the adapter module."""

    def __init__(self):
        self.rows = {}  # page_id -> {"name", "cells", "links", "isa_made", "status"}
        self.items = []
        self.next_id = 0
        self.relations = {}  # item page id -> [row ids]
        self.notes = {}
        self.updates = []
        self.verify_blind = False
        self.appends = []
        self.relation_calls = []
        self.options = OPTIONS

    def add_row(self, name, *, cells=None, links=(), isa_made=False, status=None, page_id=None):
        page_id = page_id or f"row{len(self.rows)}"
        self.rows[page_id] = {
            "name": name,
            "cells": dict(cells or {}),
            "links": set(links),
            "isa_made": isa_made,
            "status": status,
        }
        return page_id

    def _idb_row(self, page_id):
        row = self.rows[page_id]
        cells = row["cells"]
        filled = {c for c, v in cells.items() if v} | {"Name"}
        return IdbRow(
            page_id=page_id,
            name=row["name"],
            handle=normalise_handle(cells.get("Instagram URL")),
            domain=normalise_domain(cells.get("Website")),
            brand_type=tuple(_listed(cells.get("Category") or cells.get("Kind"))),
            research_status=row["status"],
            filled=frozenset(filled),
            isa_made=row["isa_made"],
            body_links=frozenset(set() if self.verify_blind else row["links"]),
        )

    def read_idb(self, env, config=None):
        return [self._idb_row(p) for p in self.rows], self.options

    def read_idb_row(self, env, page_id, config=None):
        return self._idb_row(page_id)

    def query_routed_intel(self, env, config=None):
        return [dict(i, intel=list(self.relations.get(i["page_id"], []))) for i in self.items]

    def property_payload(self, column, value, config=None):
        return {"column": column, "value": value}

    def create_idb_row(self, env, *, properties, children):
        self.next_id += 1
        page_id = f"new{self.next_id}"
        cells = {
            c: p["value"] for c, p in properties.items() if c not in ("Name", "Research Status")
        }
        links = {
            s["text"]["link"]["url"]
            for b in _walk(children)
            for s in b[b["type"]].get("rich_text", [])
            if "link" in s["text"]
        }
        self.rows[page_id] = {
            "name": properties["Name"]["value"],
            "cells": cells,
            "links": links,
            "isa_made": True,
            "status": properties.get("Research Status", {}).get("value"),
        }
        return page_id

    def update_idb_cells(self, env, page_id, properties):
        self.updates.append((page_id, properties))
        row = self.rows[page_id]
        for column, payload in properties.items():
            if column == "Research Status":
                row["status"] = payload["value"]
            else:
                row["cells"][column] = payload["value"]

    def append_idb_body(self, env, page_id, children, *, after):
        self.appends.append(page_id)
        for block in _walk(children):
            for span in block[block["type"]].get("rich_text", []):
                if "link" in span["text"]:
                    self.rows[page_id]["links"].add(span["text"]["link"]["url"])

    def set_intel_relation(self, env, item_page_id, row_ids):
        self.relation_calls.append((item_page_id, list(row_ids)))
        current = self.relations.setdefault(item_page_id, [])
        added = [row_id for row_id in row_ids if row_id not in current]
        current.extend(added)
        return bool(added)

    def write_intel_none(self, env, item_page_id, reason):
        self.notes[item_page_id] = f"intel: none — {reason}"


def _listed(value):
    return [value] if isinstance(value, str) else value or []


def _walk(blocks):
    for block in blocks:
        yield block
        yield from _walk(block[block["type"]].get("children", []))


class FakeNotion:
    def __init__(self):
        self.distributed = []

    def get_page_content(self, env, page_id):
        return {"caption": f"caption of {page_id}", "transcript": None, "ocr_text": None}

    def write_distributed(self, env, page_id, version, *, notes=None):
        self.distributed.append(page_id)

    def get_blocks_deep(self, env, block_id, *, max_depth=4):
        return []


@pytest.fixture
def idb(monkeypatch):
    fake = FakeIdb()
    notion = FakeNotion()
    monkeypatch.setattr(intel, "idb", fake)
    monkeypatch.setattr(intel, "notion", notion)
    monkeypatch.setattr(intel, "shared", notion)
    fake.notion = notion
    return fake


def _item(source_id, link, **over):
    return {
        "page_id": f"pg-{source_id}",
        "source_id": source_id,
        "title": f"title {source_id}",
        "summary": f"summary {source_id}",
        "ig_link": link,
        "tags": [],
        "collections": ["Brands"],
        "distribute_notes": None,
        "intel": [],
        **over,
    }


def _brand_reply(source_id, name, handle=None, fields=(), steps=None):
    brand = {"name": name, "instagram_handle": handle, "shop_url": None, "fields": list(fields)}
    if steps:
        brand["process_steps"] = steps
    return {"source_id": source_id, "kind": "brand", "brands": [brand]}


def _field(column, value, trust="stated"):
    return {"column": column, "value": value, "source": "caption", "trust": trust}


def _stage(env, idb, replies, items):
    idb.items = items
    intel.prepare(env)
    d = intel.staging_dir(env)
    (d / "replies.json").write_text(json.dumps(replies), encoding="utf-8")


def _apply(env, **kw):
    return intel.apply(env, version="v1.0-intel", **kw)


# --- prepare ---------------------------------------------------------------
def test_prepare_skips_an_item_already_on_its_row(env, idb):
    row = idb.add_row("Kalinto", links={LINK_A}, isa_made=True)
    idb.relations["pg-A"] = [row]
    idb.items = [_item("A", LINK_A, intel=[row])]
    counts = intel.prepare(env)
    assert counts == {"staged": 0, "done": 1, "skipped_none": 0}
    assert idb.notion.distributed == ["pg-A"]


def test_prepare_stages_a_save_whose_link_sits_on_an_unrelated_row(env, idb):
    """Not done: the row may never have read back, so apply must re-verify it, not prepare."""
    idb.add_row("Kalinto", links={LINK_A}, isa_made=False)
    idb.items = [_item("A", LINK_A)]
    counts = intel.prepare(env)
    assert counts == {"staged": 1, "done": 0, "skipped_none": 0}
    assert idb.relations == {} and idb.notion.distributed == []


def test_prepare_skips_intel_none_notes(env, idb):
    idb.items = [_item("A", LINK_A, distribute_notes="intel: none — a meme"), _item("B", LINK_B)]
    counts = intel.prepare(env)
    assert counts["skipped_none"] == 1 and counts["staged"] == 1
    batch = json.loads((intel.staging_dir(env) / "batch.json").read_text())
    assert [i["source_id"] for i in batch["items"]] == ["B"]


def test_prepare_only_limits_to_given_ids(env, idb):
    idb.items = [_item("A", LINK_A), _item("B", LINK_B)]
    assert intel.prepare(env, only={"B"})["staged"] == 1


# --- fill --------------------------------------------------------------------
def _template():
    return "{options}\n{items}"


def test_fill_keeps_the_failed_reply(env, idb):
    idb.items = [_item("A", LINK_A)]
    intel.prepare(env)
    with pytest.raises(RuntimeError):
        intel.fill(
            env,
            model="m",
            template=_template(),
            call=lambda p, m: "not json at all",
            sleep=lambda s: None,
        )
    assert (intel.staging_dir(env) / "failed-reply.txt").read_text() == "not json at all"


def test_fill_reports_none_share(env, idb):
    idb.items = [_item(f"S{i}", f"https://i/{i}") for i in range(20)]
    intel.prepare(env)

    def call(prompt, model):
        lines = []
        for i in range(20):
            if f"id: S{i}\n" not in prompt:
                continue
            if i < 3:
                lines.append(json.dumps({"source_id": f"S{i}", "kind": "none", "reason": "meme"}))
            else:
                lines.append(json.dumps(_brand_reply(f"S{i}", f"Brand {i}")))
        return "\n".join(lines)

    result = intel.fill(env, model="m", template=_template(), call=call, sleep=lambda s: None)
    assert result["none"] == 3 and result["none_share"] == pytest.approx(0.15)
    assert result["unanswered"] == 0 and result["brand"] == 17


def test_fill_leaves_a_reply_with_no_usable_entity_unanswered(env, idb):
    idb.items = [_item("A", LINK_A), _item("B", LINK_B)]
    intel.prepare(env)
    bad = json.dumps({"source_id": "A", "kind": "brand", "brands": [{"fields": []}]})
    good = json.dumps(_brand_reply("B", "Some Label"))
    result = intel.fill(
        env,
        model="m",
        template=_template(),
        call=lambda p, m: f"{bad}\n{good}",
        sleep=lambda s: None,
    )
    assert result["unanswered"] == 1 and result["brand"] == 1


def test_fill_preview_lists_possible_matches_and_missing_options(env, idb):
    idb.add_row("ZORVEX®", cells={"Category": ["Inspo"]})
    idb.items = [_item("A", LINK_A)]
    intel.prepare(env)
    reply = json.dumps(_brand_reply("A", "Zorvex", fields=[_field("Method", ["Embroidery"])]))
    intel.fill(env, model="m", template=_template(), call=lambda p, m: reply, sleep=lambda s: None)
    preview = json.loads((intel.staging_dir(env) / "preview.json").read_text())
    assert [p["source_id"] for p in preview["possible"]] == ["A"]
    assert ["Method", "Embroidery"] in preview["missing_options"]


def test_fill_preview_puts_two_spellings_of_one_handle_on_one_new_row(env, idb):
    idb.items = [_item("A", LINK_A), _item("B", LINK_B)]
    intel.prepare(env)
    replies = "\n".join(
        json.dumps(reply)
        for reply in (
            _brand_reply("A", "Delo Hart", handle="delohartartwork"),
            _brand_reply("B", "DHA", handle="@DeloHartArtwork"),
        )
    )
    intel.fill(
        env, model="m", template=_template(), call=lambda p, m: replies, sleep=lambda s: None
    )
    preview = json.loads((intel.staging_dir(env) / "preview.json").read_text())
    assert [entry["merged"] for entry in preview["new_brand"]] == [False, True]


# --- apply -------------------------------------------------------------------
def test_apply_never_changes_a_filled_cell_on_a_user_row(env, idb):
    row = idb.add_row(
        "Kalinto",
        cells={
            "Instagram URL": "https://www.instagram.com/kalinto/",
            "Region": "Narnia",
            "Category": ["Inspo"],
        },
        status=None,
    )
    reply = _brand_reply(
        "A",
        "Kalinto",
        handle="@kalinto",
        fields=[
            _field("Region", "US"),
            _field("Category", ["Rival"]),
            _field("Method", ["Lino Block"]),
        ],
    )
    _stage(env, idb, [reply], [_item("A", LINK_A)])
    counts = _apply(env)
    cells = idb.rows[row]["cells"]
    assert cells["Region"] == "Narnia" and cells["Category"] == ["Inspo"]
    assert cells["Method"] == ["Lino Block"]
    assert counts["updated"] == 1 and counts["distributed"] == 1 and counts["created"] == 0
    assert idb.rows[row]["status"] == "Imported"


def test_apply_creates_one_row_for_two_saves_of_a_new_brand(env, idb):
    replies = [_brand_reply("A", "Morané Originals"), _brand_reply("B", "morane originals")]
    _stage(env, idb, replies, [_item("A", LINK_A), _item("B", LINK_B)])
    counts = _apply(env)
    assert counts["created"] == 1 and counts["distributed"] == 2
    [row] = [r for r in idb.rows.values()]
    assert row["links"] == {LINK_A, LINK_B}


def test_apply_marks_distributed_only_after_verify(env, idb):
    idb.verify_blind = True
    _stage(env, idb, [_brand_reply("A", "New Label")], [_item("A", LINK_A)])
    counts = _apply(env)
    assert counts["failed"] == 1 and counts["distributed"] == 0
    assert idb.notion.distributed == []


def test_apply_two_lessons_distributed_only_when_both_written(env, idb, monkeypatch):
    reply = {
        "source_id": "A",
        "kind": "lesson",
        "lessons": [
            {"title": "Lesson one", "steps": ["a"], "fields": []},
            {"title": "Lesson two", "steps": ["b"], "fields": []},
        ],
    }
    real_create = idb.create_idb_row
    state = {"n": 0}

    def flaky(env_, *, properties, children):
        state["n"] += 1
        if state["n"] == 2:
            raise RuntimeError("boom")
        return real_create(env_, properties=properties, children=children)

    monkeypatch.setattr(idb, "create_idb_row", flaky)
    _stage(env, idb, [reply], [_item("A", LINK_A)])
    counts = _apply(env)
    assert counts["created"] == 1 and counts["failed"] == 1 and counts["distributed"] == 0
    assert idb.notion.distributed == []


def test_apply_two_lessons_are_distributed_when_both_land(env, idb):
    reply = {
        "source_id": "A",
        "kind": "lesson",
        "lessons": [
            {"title": "Lesson one", "steps": ["a"], "fields": []},
            {"title": "Lesson two", "steps": ["b"], "fields": []},
        ],
    }
    _stage(env, idb, [reply], [_item("A", LINK_A)])
    counts = _apply(env)
    assert counts["created"] == 2 and counts["distributed"] == 1
    assert all("Lesson" in r["cells"]["Category"] for r in idb.rows.values())


def test_apply_kind_none_stays_routed_with_note(env, idb):
    reply = {"source_id": "A", "kind": "none", "reason": "a meme"}
    _stage(env, idb, [reply], [_item("A", LINK_A)])
    counts = _apply(env)
    assert counts["none"] == 1 and idb.notion.distributed == []
    assert idb.notes["pg-A"] == "intel: none — a meme"


def test_apply_possible_match_creates_new_by_default(env, idb):
    idb.add_row("ZORVEX®", cells={"Category": ["Inspo"]})
    _stage(env, idb, [_brand_reply("A", "Zorvex")], [_item("A", LINK_A)])
    counts = _apply(env)
    assert counts["created"] == 1 and counts["updated"] == 0


def test_apply_possible_match_merges_when_accepted(env, idb):
    pop = idb.add_row("ZORVEX®", cells={"Category": ["Inspo"]})
    _stage(env, idb, [_brand_reply("A", "Zorvex")], [_item("A", LINK_A)])
    counts = _apply(env, accept_possible={"A"})
    assert counts["created"] == 0 and counts["updated"] == 1 and LINK_A in idb.rows[pop]["links"]


def test_apply_appends_run_record_per_written_value(env, idb):
    reply = _brand_reply(
        "A", "New Label", fields=[_field("Region", "Narnia"), _field("Method", ["Sewn"])]
    )
    _stage(env, idb, [reply], [_item("A", LINK_A)])
    _apply(env)
    [run_file] = list((Path(env.data_dir) / "idb" / "runs").glob("*.jsonl"))
    records = [json.loads(line) for line in run_file.read_text().splitlines()]
    assert {(r["column"], r["source"], r["trust"]) for r in records} == {
        ("Region", "caption", "stated"),
        ("Method", "caption", "stated"),
        ("Source", "title", "stated"),
    }
    assert {r["row_name"] for r in records} == {"New Label"} and all(
        r["written_at"] for r in records
    )


def test_apply_adds_learning_to_a_filled_brand_type_only_on_an_isa_row(env, idb):
    cells = {"Instagram URL": "https://www.instagram.com/tamsu/", "Category": ["Inspo"]}
    made = idb.add_row("tamsu", cells=dict(cells), isa_made=True)
    reply = _brand_reply("A", "Tamsu Weaves", handle="tamsu")
    _stage(env, idb, [reply], [_item("A", LINK_A, tags=["tutorial"])])
    _apply(env)
    assert idb.rows[made]["cells"]["Category"] == ["Inspo", "Lesson"]


def test_apply_sets_discovery_source_only_on_a_row_it_creates(env, idb):
    user = idb.add_row("Tamsu Weaves", cells={"Instagram URL": "https://www.instagram.com/tamsu/"})
    replies = [_brand_reply("A", "Tamsu Weaves", handle="tamsu"), _brand_reply("B", "New Label")]
    _stage(env, idb, replies, [_item("A", LINK_A), _item("B", LINK_B)])
    _apply(env)
    [made] = [row for page_id, row in idb.rows.items() if page_id != user]
    assert made["cells"]["Source"] == ["Feed"]
    assert "Source" not in idb.rows[user]["cells"]


def test_apply_never_adds_learning_to_the_owners_row(env, idb):
    cells = {"Instagram URL": "https://www.instagram.com/tamsu/", "Category": ["Inspo"]}
    user = idb.add_row("Tamsu Weaves", cells=cells, isa_made=False)
    reply = _brand_reply("A", "Tamsu Weaves", handle="tamsu", steps=["Carve.", "Print."])
    _stage(env, idb, [reply], [_item("A", LINK_A, tags=["tutorial"])])
    _apply(env)
    assert idb.rows[user]["cells"]["Category"] == ["Inspo"]


def test_apply_titles_a_new_brand_row_by_its_handle(env, idb):
    replies = [
        _brand_reply("A", "Fenn & Rowe", handle="@FennAndRowe"),
        _brand_reply("B", "Morané Originals"),
    ]
    _stage(env, idb, replies, [_item("A", LINK_A), _item("B", LINK_B)])
    _apply(env)
    assert sorted(row["name"] for row in idb.rows.values()) == [
        "Morané Originals",
        "fennandrowe",
    ]


def test_apply_rerun_reuses_a_handle_titled_row_that_holds_the_link(env, idb):
    orphan = idb.add_row("fennandrowe", links={LINK_A}, isa_made=False)
    reply = _brand_reply("A", "Fenn & Rowe", handle="fennandrowe")
    _stage(env, idb, [reply], [_item("A", LINK_A)])
    counts = _apply(env)
    assert counts["created"] == 0 and idb.relations["pg-A"] == [orphan]


SHIPPED_PROMPT = Path(__file__).parents[3] / "prompts" / "intel_v1.3.txt"
OWNER_WORDS = ("clothing", "India", "Competitor", "Brand Type", "Inspo", "garment", "fabric")


def test_the_shipped_prompt_carries_the_slots_and_rules_and_no_owner_domain_words():
    text = SHIPPED_PROMPT.read_text(encoding="utf-8")
    for phrase in (
        "{business}",
        "{options}",
        "{items}",
        "NAMES AND HANDLES",
        "Item — kind",
        "THE ENTRY",
        'Open with "What"',
        "never invent a step",
        "stated",
        "inferred",
        "default",
        "none",
    ):
        assert phrase in text, phrase
    assert [word for word in OWNER_WORDS if word.lower() in text.lower()] == []


def test_the_shipped_prompt_renders_with_the_business_and_leaves_no_slot():
    template = SHIPPED_PROMPT.read_text(encoding="utf-8")
    out = intel._render_prompt(
        template, {"Saved because": {"Pricing"}}, [], business="a small candle business"
    )
    assert "a small candle business" in out
    assert "- Saved because: Pricing" in out
    for slot in ("{business}", "{options}", "{items}"):
        assert slot not in out


@pytest.mark.parametrize("business", [None, ""])
def test_a_prompt_with_the_business_slot_is_refused_when_business_is_unset(business):
    with pytest.raises(ValueError, match="intel.json: set 'business'"):
        intel._render_prompt("for {business}\n{items}", {}, [], business=business)


def test_an_owner_prompt_without_the_slot_renders_as_before_with_or_without_a_business():
    template = "Rules.\n{options}\n{items}"
    plain = intel._render_prompt(template, {"Region": {"US"}}, [])
    assert plain == intel._render_prompt(template, {"Region": {"US"}}, [], business="a shop")
    assert "{" not in plain and "Rules." in plain


def test_fill_refuses_a_business_slot_template_before_any_model_call(env, idb, leads):
    idb.items = [_item("A", LINK_A)]
    intel.prepare(env)
    calls = []
    with pytest.raises(ValueError, match="set 'business'"):
        intel.fill(
            env,
            model="m",
            template="{business}{options}{items}",
            call=lambda *a, **k: calls.append(1),
            sleep=lambda s: None,
            config=leads,
        )
    assert calls == []


def test_fill_puts_the_configured_business_into_the_prompt(env, idb, leads):
    idb.items = [_item("A", LINK_A)]
    intel.prepare(env)
    prompts = []

    def call(prompt, model):
        prompts.append(prompt)
        return json.dumps(_brand_reply("A", "New Label"))

    intel.fill(
        env,
        model="m",
        template="{business}|{options}|{items}",
        call=call,
        sleep=lambda s: None,
        config=replace(leads, business="a candle shop"),
    )
    assert prompts[0].startswith("a candle shop|")


KINDED = IntelConfig(
    columns={
        "Name": "title",
        "Kind": "select",
        "Sells": "rich_text",
        "Instagram URL": "url",
        "Website": "url",
        "Research Status": "select",
    }
)
KINDED_OPTIONS = {
    "Kind": {"Brand", "Lesson"},
    "Research Status": {"Imported", "Enriched", "Reviewed"},
}


def _lesson_reply(source_id, title):
    return {
        "source_id": source_id,
        "kind": "lesson",
        "lessons": [{"title": title, "steps": ["one"], "fields": []}],
    }


def test_apply_writes_the_kind_from_the_entity_kind(env, idb):
    idb.options = KINDED_OPTIONS
    replies = [_brand_reply("A", "New Label"), _lesson_reply("B", "Wick trimming — tutorial")]
    _stage(env, idb, replies, [_item("A", LINK_A), _item("B", LINK_B)])
    counts = _apply(env, config=KINDED)
    assert counts["created"] == 2
    kinds = {row["name"]: row["cells"].get("Kind") for row in idb.rows.values()}
    assert kinds == {"New Label": "Brand", "Wick trimming — tutorial": "Lesson"}


def test_apply_never_takes_the_kind_from_the_model(env, idb):
    idb.options = KINDED_OPTIONS
    reply = _brand_reply("A", "New Label", fields=[_field("Kind", "Lesson")])
    _stage(env, idb, [reply], [_item("A", LINK_A)])
    _apply(env, config=KINDED)
    [row] = idb.rows.values()
    assert row["cells"]["Kind"] == "Brand"


def test_apply_fills_an_empty_kind_on_a_row_but_never_changes_a_filled_one(env, idb):
    idb.options = KINDED_OPTIONS
    empty = idb.add_row("Kalinto", cells={"Instagram URL": "https://www.instagram.com/kalinto/"})
    filled = idb.add_row(
        "Fenn", cells={"Instagram URL": "https://www.instagram.com/fenn/", "Kind": "Lesson"}
    )
    replies = [
        _brand_reply("A", "Kalinto", handle="@kalinto"),
        _brand_reply("B", "Fenn", handle="@fenn"),
    ]
    _stage(env, idb, replies, [_item("A", LINK_A), _item("B", LINK_B)])
    _apply(env, config=KINDED)
    assert idb.rows[empty]["cells"]["Kind"] == "Brand"
    assert idb.rows[filled]["cells"]["Kind"] == "Lesson"
    [queue_file] = (Path(env.data_dir) / "idb" / "queue").glob("*.json")
    queue = json.loads(queue_file.read_text(encoding="utf-8"))
    assert queue["disagreements"] == []


def test_apply_skips_a_kind_or_status_the_live_column_lacks_and_reports_it(env, idb):
    idb.options = {"Kind": {"Brand"}, "Research Status": {"Reviewed"}}
    _stage(env, idb, [_lesson_reply("A", "Wick trimming — tutorial")], [_item("A", LINK_A)])
    counts = _apply(env, config=KINDED)
    assert counts["created"] == 1 and counts["distributed"] == 1
    [row] = idb.rows.values()
    assert "Kind" not in row["cells"] and row["status"] is None
    [queue_file] = (Path(env.data_dir) / "idb" / "queue").glob("*.json")
    missing = json.loads(queue_file.read_text(encoding="utf-8"))["missing_options"]
    assert {"source_id": "A", "column": "Kind", "value": "Lesson"} in missing
    assert {"source_id": "A", "column": "Research Status", "value": "Imported"} in missing


def test_fill_preview_reports_a_missing_kind_and_status_option_for_a_new_row(env, idb):
    idb.options = {"Kind": {"Lesson"}, "Research Status": {"Reviewed"}}
    idb.items = [_item("A", LINK_A)]
    intel.prepare(env)
    reply = json.dumps(_brand_reply("A", "New Label"))
    intel.fill(
        env,
        model="m",
        template="{options}{items}",
        call=lambda *a, **k: reply,
        sleep=lambda s: None,
        config=KINDED,
    )
    preview = json.loads((intel.staging_dir(env) / "preview.json").read_text(encoding="utf-8"))
    assert ["Kind", "Brand"] in preview["missing_options"]
    assert ["Research Status", "Imported"] in preview["missing_options"]


def test_apply_name_only_save_after_a_handle_match_does_not_merge_into_a_user_row(env, idb):
    user = idb.add_row(
        "Kalinto", cells={"Instagram URL": "https://www.instagram.com/kalinto/"}, status=None
    )
    replies = [_brand_reply("A", "Kalinto", handle="@kalinto"), _brand_reply("B", "Kalinto")]
    _stage(env, idb, replies, [_item("A", LINK_A), _item("B", LINK_B)])
    counts = _apply(env)
    assert counts["updated"] == 1 and counts["created"] == 1
    assert idb.rows[user]["links"] == {LINK_A}


def test_apply_rerun_reuses_a_row_that_already_holds_the_link(env, idb):
    orphan = idb.add_row("New Label", links={LINK_A}, isa_made=False)
    _stage(env, idb, [_brand_reply("A", "New Label")], [_item("A", LINK_A)])
    counts = _apply(env)
    assert counts["created"] == 0 and len(idb.rows) == 1
    assert idb.appends == [] and idb.relations["pg-A"] == [orphan]
    assert idb.notion.distributed == ["pg-A"]


def test_apply_rerun_reuses_an_orphan_lesson_row(env, idb):
    orphan = idb.add_row("Block printing basics", links={LINK_A}, isa_made=False)
    reply = {
        "source_id": "A",
        "kind": "lesson",
        "lessons": [{"title": "Block printing basics", "process_steps": ["carve"], "fields": []}],
    }
    _stage(env, idb, [reply], [_item("A", LINK_A)])
    counts = _apply(env)
    assert counts["created"] == 0 and len(idb.rows) == 1
    assert idb.relations["pg-A"] == [orphan]


def test_apply_relates_only_after_verify(env, idb):
    idb.verify_blind = True
    _stage(env, idb, [_brand_reply("A", "New Label")], [_item("A", LINK_A)])
    assert _apply(env)["failed"] == 1
    assert idb.relations == {}
    idb.verify_blind = False
    counts = intel.prepare(env)
    assert counts["done"] == 0 and idb.notion.distributed == []


def test_apply_keeps_each_runs_queue_under_data(env, idb):
    _stage(env, idb, [_brand_reply("A", "One")], [_item("A", LINK_A)])
    _apply(env)
    _stage(env, idb, [_brand_reply("B", "Two")], [_item("B", LINK_B)])
    _apply(env)
    assert len(list((Path(env.data_dir) / "idb" / "queue").glob("*.json"))) == 2


def _two_brand_reply(source_id):
    return {
        "source_id": source_id,
        "kind": "brand",
        "brands": [
            {"name": "First Label", "instagram_handle": "firstlabel", "fields": []},
            {"name": "Second Label", "instagram_handle": "secondlabel", "fields": []},
        ],
    }


def _fail_second_create(monkeypatch, idb):
    real_create = idb.create_idb_row
    state = {"n": 0}

    def flaky(env_, *, properties, children):
        state["n"] += 1
        if state["n"] == 2:
            raise RuntimeError("boom")
        return real_create(env_, properties=properties, children=children)

    monkeypatch.setattr(idb, "create_idb_row", flaky)
    return real_create


def test_apply_leaves_a_partly_written_save_unrelated_and_routed(env, idb, monkeypatch):
    _fail_second_create(monkeypatch, idb)
    _stage(env, idb, [_two_brand_reply("A")], [_item("A", LINK_A)])
    counts = _apply(env)
    assert counts["created"] == 1 and counts["failed"] == 1 and counts["distributed"] == 0
    assert idb.relations.get("pg-A", []) == [] and idb.notion.distributed == []
    assert intel.prepare(env)["staged"] == 1


def test_apply_rerun_finishes_a_partly_written_save_without_a_second_first_row(
    env, idb, monkeypatch
):
    real_create = _fail_second_create(monkeypatch, idb)
    _stage(env, idb, [_two_brand_reply("A")], [_item("A", LINK_A)])
    _apply(env)
    [first] = list(idb.rows)
    idb.rows[first]["isa_made"] = False  # unrelated, so the live read says not ISA's
    monkeypatch.setattr(idb, "create_idb_row", real_create)
    counts = _apply(env)
    assert counts["created"] == 1 and counts["distributed"] == 1 and len(idb.rows) == 2
    assert idb.appends == []
    assert sorted(idb.relations["pg-A"]) == sorted(idb.rows)


def test_apply_relates_every_row_of_a_save_in_one_write(env, idb):
    _stage(env, idb, [_two_brand_reply("A")], [_item("A", LINK_A)])
    _apply(env)
    [(page, row_ids)] = idb.relation_calls
    assert page == "pg-A" and sorted(row_ids) == sorted(idb.rows)


def test_apply_reuses_a_holder_the_model_now_names_differently(env, idb):
    holder = idb.add_row(
        "firstlabel",
        cells={"Instagram URL": "https://www.instagram.com/firstlabel/"},
        links={LINK_A},
    )
    reply = _brand_reply("A", "First Label Studio", handle="@firstlabel")
    _stage(env, idb, [reply], [_item("A", LINK_A)])
    counts = _apply(env)
    assert counts["created"] == 0 and idb.relations["pg-A"] == [holder]


def test_apply_reuses_the_one_learning_holder_for_a_renamed_lesson(env, idb):
    holder = idb.add_row("Block printing — basics", cells={"Category": ["Lesson"]}, links={LINK_A})
    reply = {
        "source_id": "A",
        "kind": "lesson",
        "lessons": [{"title": "Carving a lino block", "process_steps": ["carve"], "fields": []}],
    }
    _stage(env, idb, [reply], [_item("A", LINK_A)])
    counts = _apply(env)
    assert counts["created"] == 0 and idb.relations["pg-A"] == [holder]


def test_apply_a_relation_failure_leaves_that_save_routed_and_goes_on(env, idb, monkeypatch):
    real_relate = idb.set_intel_relation

    def relate(env_, item_page_id, row_ids):
        if item_page_id == "pg-A":
            raise RuntimeError("notion: failed to relate")
        return real_relate(env_, item_page_id, row_ids)

    monkeypatch.setattr(idb, "set_intel_relation", relate)
    _stage(
        env,
        idb,
        [_brand_reply("A", "One"), _brand_reply("B", "Two")],
        [_item("A", LINK_A), _item("B", LINK_B)],
    )
    counts = _apply(env)
    assert counts["failed"] == 1 and counts["distributed"] == 1
    assert idb.notion.distributed == ["pg-B"]
    assert len(list((Path(env.data_dir) / "idb" / "queue").glob("*.json"))) == 1


def test_apply_writes_the_queue_even_when_a_save_raises(env, idb, monkeypatch):
    def broken(env_, *, properties, children):
        raise KeyError("unexpected")

    monkeypatch.setattr(idb, "create_idb_row", broken)
    _stage(env, idb, [_brand_reply("A", "One")], [_item("A", LINK_A)])
    with pytest.raises(KeyError):
        _apply(env)
    assert len(list((Path(env.data_dir) / "idb" / "queue").glob("*.json"))) == 1


@pytest.mark.parametrize("live", [None, {"Pinterest"}], ids=["column absent", "option absent"])
def test_apply_drops_discovery_source_when_the_idb_lacks_it(env, idb, monkeypatch, live):
    options = {c: v for c, v in OPTIONS.items() if c != "Source"}
    if live is not None:
        options["Source"] = live
    monkeypatch.setattr(
        idb, "read_idb", lambda env_, config=None: ([idb._idb_row(p) for p in idb.rows], options)
    )
    _stage(env, idb, [_brand_reply("A", "New Label")], [_item("A", LINK_A)])
    counts = _apply(env)
    assert counts["created"] == 1 and counts["distributed"] == 1
    [row] = idb.rows.values()
    assert "Source" not in row["cells"]
    [queue_file] = (Path(env.data_dir) / "idb" / "queue").glob("*.json")
    missing = json.loads(queue_file.read_text(encoding="utf-8"))["missing_options"]
    assert {"source_id": "A", "column": "Source", "value": "Feed"} in missing


def test_fill_preview_reports_a_missing_discovery_option_for_a_new_row(env, idb, monkeypatch):
    options = {c: v for c, v in OPTIONS.items() if c != "Source"}
    monkeypatch.setattr(
        idb, "read_idb", lambda env_, config=None: ([idb._idb_row(p) for p in idb.rows], options)
    )
    idb.items = [_item("A", LINK_A)]
    intel.prepare(env)
    reply = json.dumps(_brand_reply("A", "New Label"))
    intel.fill(
        env,
        model="m",
        template="{options}{items}",
        call=lambda *a, **k: reply,
        sleep=lambda s: None,
    )
    preview = json.loads((intel.staging_dir(env) / "preview.json").read_text(encoding="utf-8"))
    assert ["Source", "Feed"] in preview["missing_options"]


@pytest.mark.parametrize("items", [[_item("A", LINK_A)], []], ids=["staged", "nothing staged"])
def test_prepare_clears_the_previous_runs_staging(env, idb, items):
    d = intel.staging_dir(env)
    for name in ("replies.json", "preview.json", "failed-reply.txt"):
        (d / name).write_text("stale", encoding="utf-8")
    idb.items = items
    intel.prepare(env)
    assert not any(
        (d / name).exists() for name in ("replies.json", "preview.json", "failed-reply.txt")
    )


def test_apply_with_nothing_staged_says_so(env, idb):
    with pytest.raises(RuntimeError, match="nothing staged"):
        _apply(env)


def test_apply_a_failed_reread_after_the_relation_still_counts_the_save(env, idb, monkeypatch):
    real_relate, real_read = idb.set_intel_relation, idb.read_idb_row
    armed = []

    def relate(env_, item_page_id, row_ids):
        if item_page_id == "pg-A":
            armed.append(True)
        return real_relate(env_, item_page_id, row_ids)

    def read(env_, page_id, config=None):
        if armed:
            armed.clear()
            raise RuntimeError("notion: failed to read")
        return real_read(env_, page_id)

    monkeypatch.setattr(idb, "set_intel_relation", relate)
    monkeypatch.setattr(idb, "read_idb_row", read)
    _stage(
        env,
        idb,
        [_brand_reply("A", "One"), _brand_reply("B", "Two")],
        [_item("A", LINK_A), _item("B", LINK_B)],
    )
    counts = _apply(env)
    assert counts["distributed"] == 2 and counts["failed"] == 0
    assert idb.notion.distributed == ["pg-A", "pg-B"]
    assert len(list((Path(env.data_dir) / "idb" / "queue").glob("*.json"))) == 1


def test_apply_a_failed_reread_after_a_row_write_fails_only_that_save(env, idb, monkeypatch):
    real_read = idb.read_idb_row
    calls = []

    def read(env_, page_id, config=None):
        calls.append(page_id)
        if len(calls) == 2:  # the first is _write_entity's verify, the second apply's re-read
            raise RuntimeError("notion: failed to read")
        return real_read(env_, page_id)

    monkeypatch.setattr(idb, "read_idb_row", read)
    _stage(
        env,
        idb,
        [_brand_reply("A", "One"), _brand_reply("B", "Two")],
        [_item("A", LINK_A), _item("B", LINK_B)],
    )
    counts = _apply(env)
    assert counts["failed"] == 1 and counts["distributed"] == 1
    assert idb.notion.distributed == ["pg-B"]


@pytest.mark.parametrize("failing_call", [1, 2], ids=["verify read", "re-read after the write"])
def test_apply_a_failed_read_never_creates_a_second_row_for_the_same_brand(
    env, idb, monkeypatch, failing_call
):
    real_read = idb.read_idb_row
    calls = []

    def read(env_, page_id, config=None):
        calls.append(page_id)
        if len(calls) == failing_call:
            raise RuntimeError("notion: failed to read")
        return real_read(env_, page_id)

    monkeypatch.setattr(idb, "read_idb_row", read)
    _stage(
        env,
        idb,
        [_brand_reply("A", "One"), _brand_reply("B", "One")],
        [_item("A", LINK_A), _item("B", LINK_B)],
    )
    counts = _apply(env)
    assert len(idb.rows) == 1
    assert counts["created"] == 1 and counts["updated"] == 1
    assert counts["failed"] == 1 and idb.notion.distributed == ["pg-B"]


def _live(brand_type):
    return IdbRow(
        "r", "Acme", None, None, brand_type, None, frozenset({"Name"}), True, frozenset({"l"})
    )


def test_a_select_type_column_written_as_text_verifies_against_the_live_value():
    config = IntelConfig(kind_column=None)
    writes = {"Kind": FieldValue("Kind", "Rival", "caption", "stated")}
    assert intel._verified(_live(("Rival",)), "l", writes, config)
    assert not intel._verified(_live(()), "l", writes, config)
    assert not intel._verified(_live(("Peer",)), "l", writes, config)


def test_fill_does_not_offer_the_model_the_code_written_kind_options(env, idb):
    idb.options = {**KINDED_OPTIONS, "Saved because": {"Pricing"}}
    idb.items = [_item("A", LINK_A)]
    intel.prepare(env)
    prompts = []

    def call(prompt, model):
        prompts.append(prompt)
        return json.dumps(_brand_reply("A", "New Label"))

    config = replace(
        KINDED,
        columns={**KINDED.columns, "Saved because": "multi_select"},
    )
    intel.fill(
        env,
        model="m",
        template="{options}{items}",
        call=call,
        sleep=lambda s: None,
        config=config,
    )
    assert "Saved because: Pricing" in prompts[0]
    assert "- Kind:" not in prompts[0]


def test_fill_preview_needs_no_research_status_column(env, idb):
    config = IntelConfig(
        columns={"Name": "title", "Kind": "select", "Instagram URL": "url", "Website": "url"}
    )
    idb.options = {"Kind": {"Brand", "Lesson"}}
    idb.items = [_item("A", LINK_A)]
    intel.prepare(env)
    reply = json.dumps(_brand_reply("A", "New Label"))
    intel.fill(
        env,
        model="m",
        template="{options}{items}",
        call=lambda *a, **k: reply,
        sleep=lambda s: None,
        config=config,
    )
    preview = json.loads((intel.staging_dir(env) / "preview.json").read_text(encoding="utf-8"))
    assert preview["missing_options"] == []


def test_fill_preview_does_not_report_a_missing_kind_on_a_matched_row_with_kind_filled(env, idb):
    idb.options = {"Kind": {"Lesson"}, "Research Status": {"Imported"}}
    idb.add_row(
        "Kalinto",
        cells={"Instagram URL": "https://www.instagram.com/kalinto/", "Kind": "Lesson"},
    )
    idb.items = [_item("A", LINK_A)]
    intel.prepare(env)
    reply = json.dumps(_brand_reply("A", "Kalinto", handle="@kalinto"))
    intel.fill(
        env,
        model="m",
        template="{options}{items}",
        call=lambda *a, **k: reply,
        sleep=lambda s: None,
        config=KINDED,
    )
    preview = json.loads((intel.staging_dir(env) / "preview.json").read_text(encoding="utf-8"))
    assert [p["name"] for p in preview["matched"]] == ["Kalinto"]
    assert ["Kind", "Brand"] not in preview["missing_options"]
