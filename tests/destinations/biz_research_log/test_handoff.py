import json
from types import SimpleNamespace

from insta_save.destinations.biz_research_log.handoff import (
    build_handoff,
    live_options,
    live_values_from_pages,
    load_queue,
    load_run_records,
    render_handoff,
    write_handoff,
)

EMPTY_QUEUE = {"missing_options": [], "disagreements": [], "on_reviewed": [], "none": []}


def _record(page_id, name, column, value, written_at="2026-11-26T10:00:00+00:00", trust="stated"):
    return {
        "source_id": "S1",
        "page_id": page_id,
        "row_name": name,
        "column": column,
        "value": value,
        "source": "caption",
        "trust": trust,
        "written_at": written_at,
    }


def test_latest_record_wins(tmp_path):
    older = _record("p1", "Mime", "City", "Delhi", "2026-11-26T10:00:00+00:00")
    newer = _record("p1", "Mime", "City", "Jaipur", "2026-11-27T10:00:00+00:00")
    (tmp_path / "a.jsonl").write_text(json.dumps(newer) + "\n", encoding="utf-8")
    (tmp_path / "b.jsonl").write_text(json.dumps(older) + "\n", encoding="utf-8")
    records = load_run_records(tmp_path)
    assert [r["value"] for r in records] == ["Jaipur"]


def test_load_run_records_missing_dir_is_empty(tmp_path):
    assert load_run_records(tmp_path / "nope") == []


def test_handoff_marks_a_cell_edited_since_isa():
    records = [_record("p1", "Mime", "City", "Delhi"), _record("p1", "Mime", "Country", "India")]
    live = {"p1": {"City": "Jaipur", "Country": "India"}}
    text = render_handoff(records, live, EMPTY_QUEUE, live_options={}, none_ids=set())
    assert "City · changed since ISA" in text
    assert "Country · India · caption · stated" in text
    assert "Delhi" not in text


def test_handoff_omits_cells_isa_never_wrote():
    records = [_record("p1", "Mime", "City", "Delhi")]
    live = {"p1": {"City": "Delhi", "Quick Notes": "my note", "Country": "India"}}
    text = render_handoff(records, live, EMPTY_QUEUE, live_options={}, none_ids=set())
    assert "Quick Notes" not in text and "my note" not in text
    assert "Country" not in text


def test_queue_lists_competitors_before_inspo():
    records = [
        _record("p1", "Aaa Inspo", "Brand Type", ["Inspo"]),
        _record("p2", "Zzz Rival", "Brand Type", ["Competitor"], trust="default"),
    ]
    live = {"p1": {"Brand Type": ["Inspo"]}, "p2": {"Brand Type": ["Competitor"]}}
    text = render_handoff(records, live, EMPTY_QUEUE, live_options={}, none_ids=set())
    shop = text.split("### Rows needing the shop pass")[1].split("###")[0]
    assert shop.index("Zzz Rival") < shop.index("Aaa Inspo")
    defaults = text.split("### Competitor marks set by default")[1].split("###")[0]
    assert "Zzz Rival" in defaults and "Aaa Inspo" not in defaults


def test_handoff_lists_missing_options_disagreements_reviewed_and_none():
    queue = {
        "missing_options": [{"source_id": "S1", "column": "Technique", "value": "Embroidery"}],
        "disagreements": [{"source_id": "S2", "row": "Mime", "column": "Country", "value": "UK"}],
        "on_reviewed": [{"source_id": "S3", "row": "Zorvex"}],
        "none": [{"source_id": "S4", "reason": "a meme"}],
    }
    text = render_handoff([], {}, queue, live_options={}, none_ids={"S4"})
    assert "Technique · Embroidery · S1" in text
    assert "Mime · Country · UK · S2" in text
    assert "Zorvex · S3" in text
    assert "S4 · a meme" in text


def _shop_section(text):
    return text.split("### Rows needing the shop pass")[1].split("###")[0]


def test_shop_pass_skips_lesson_rows_and_rows_with_a_shop():
    records = [
        _record("p1", "Rival", "Brand Type", ["Competitor"]),
        _record("p2", "Paracord holder — tutorial", "Brand Type", ["Learning"]),
        _record("p3", "Has Shop", "Brand Type", ["Inspo"]),
        _record("p4", "Teaching Brand", "Brand Type", ["Inspo", "Learning"]),
    ]
    live = {
        "p1": {"Brand Type": ["Competitor"]},
        "p2": {"Brand Type": ["Learning"]},
        "p3": {"Brand Type": ["Inspo"], "Shop/Website": "hasshop.com"},
        "p4": {"Brand Type": ["Inspo", "Learning"]},
    }
    shop = _shop_section(
        render_handoff(records, live, EMPTY_QUEUE, live_options={}, none_ids=set())
    )
    assert "Rival" in shop and "Teaching Brand" in shop
    assert "Paracord" not in shop and "Has Shop" not in shop


def test_disagreements_the_live_cell_already_holds_are_dropped():
    records = [_record("p1", "Mime", "City", "Delhi")]
    live = {
        "p1": {
            "Name": "Mime",
            "Saved Coz": ["Design Inspo", "Marketing"],
            "Instagram URL": "https://www.instagram.com/mime/?g=5",
            "Shop/Website": "https://mime.com/?utm_source=ig",
            "Country": "EU",
            "Brand Type": ["Inspo"],
        }
    }
    queue = {
        **EMPTY_QUEUE,
        "disagreements": [
            {"source_id": "S1", "row": "Mime", "column": "Saved Coz", "value": ["Marketing"]},
            {
                "source_id": "S2",
                "row": "Mime",
                "column": "Instagram URL",
                "value": "https://www.instagram.com/mime",
            },
            {"source_id": "S3", "row": "Mime", "column": "Shop/Website", "value": "www.mime.com"},
            {"source_id": "S4", "row": "Mime", "column": "Country", "value": "India"},
            {"source_id": "S5", "row": "Mime", "column": "Brand Type", "value": ["Competitor"]},
        ],
    }
    text = render_handoff(records, live, queue, live_options={}, none_ids=set())
    section = text.split("### Values that disagree")[1].split("###")[0]
    assert "S1" not in section and "S2" not in section and "S3" not in section
    assert "Mime · Country · India · S4" in section
    assert "Mime · Brand Type · Competitor · S5" in section


def test_empty_sections_say_none():
    text = render_handoff([], {}, EMPTY_QUEUE, live_options={}, none_ids=set())
    assert text.count("none") >= 5


def test_live_values_from_pages_reads_each_type():
    page = {
        "id": "p1",
        "properties": {
            "Name": {"type": "title", "title": [{"plain_text": "Mime"}]},
            "City": {"type": "rich_text", "rich_text": [{"plain_text": "Delhi"}]},
            "Country": {"type": "select", "select": {"name": "India"}},
            "Brand Type": {"type": "multi_select", "multi_select": [{"name": "Inspo"}]},
            "Instagram URL": {"type": "url", "url": "https://instagram.com/mime"},
            "Shop/Website": {"type": "url", "url": None},
        },
    }
    values = live_values_from_pages([page], "Name")
    assert values["p1"] == {
        "Name": "Mime",
        "City": "Delhi",
        "Country": "India",
        "Brand Type": ["Inspo"],
        "Instagram URL": "https://instagram.com/mime",
    }


def test_write_handoff_overwrites_in_the_data_dir(tmp_path):
    env = SimpleNamespace(data_dir=str(tmp_path))
    write_handoff(env, "one")
    path = write_handoff(env, "two")
    assert path == tmp_path / "idb" / "cowork-handoff.md"
    assert path.read_text(encoding="utf-8") == "two"


def test_build_handoff_reads_records_queue_and_live_values(tmp_path, monkeypatch):
    env = SimpleNamespace(data_dir=str(tmp_path / "data"), tmp_dir=str(tmp_path / "tmp"))
    runs = tmp_path / "data" / "idb" / "runs"
    runs.mkdir(parents=True)
    (runs / "r.jsonl").write_text(
        json.dumps(_record("p1", "Mime", "City", "Delhi")) + "\n", encoding="utf-8"
    )
    queues = tmp_path / "data" / "idb" / "queue"
    queues.mkdir(parents=True)
    (queues / "r.json").write_text(json.dumps(EMPTY_QUEUE), encoding="utf-8")
    (queues / "r.json").write_text(
        json.dumps(
            {
                **EMPTY_QUEUE,
                "none": [{"source_id": "S1", "reason": "a"}, {"source_id": "S2", "reason": "b"}],
                "missing_options": [
                    {"source_id": "S1", "column": "Technique", "value": "Embroidery"}
                ],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "insta_save.destinations.biz_research_log.handoff.read_live_values",
        lambda e: ({"p1": {"City": "Delhi"}}, {"Technique": {"Embroidery"}}),
    )
    monkeypatch.setattr(
        "insta_save.destinations.biz_research_log.handoff.idb.query_routed_intel",
        lambda e: [
            {"source_id": "S2", "distribute_notes": "intel: none — b"},
            {"source_id": "S9", "distribute_notes": None},
        ],
    )
    text = build_handoff(env).read_text(encoding="utf-8")
    assert "City · Delhi · caption · stated" in text
    assert "S2 · b" in text and "S1 · a" not in text
    assert "Embroidery" not in text


def test_load_queue_merges_every_run_without_repeats(tmp_path):
    first = {**EMPTY_QUEUE, "none": [{"source_id": "S1", "reason": "a meme"}]}
    second = {
        **EMPTY_QUEUE,
        "none": [{"source_id": "S1", "reason": "a meme"}],
        "missing_options": [{"source_id": "S2", "column": "Technique", "value": "Embroidery"}],
    }
    (tmp_path / "a.json").write_text(json.dumps(first), encoding="utf-8")
    (tmp_path / "b.json").write_text(json.dumps(second), encoding="utf-8")
    merged = load_queue(tmp_path)
    assert merged["none"] == [{"source_id": "S1", "reason": "a meme"}]
    assert len(merged["missing_options"]) == 1


def test_load_queue_with_no_runs_is_empty(tmp_path):
    assert load_queue(tmp_path / "nope") == EMPTY_QUEUE


def _between(text, heading):
    return text.split(heading)[1].split("###")[0]


def test_a_missing_option_now_live_is_dropped():
    queue = {
        **EMPTY_QUEUE,
        "missing_options": [
            {"source_id": "S1", "column": "Technique", "value": "Embroidery"},
            {"source_id": "S2", "column": "Technique", "value": "Quilting"},
        ],
    }
    text = render_handoff([], {}, queue, live_options={"Technique": {"Embroidery"}}, none_ids=set())
    section = _between(text, "### Options the IDB lacks")
    assert "Quilting · S2" in section and "Embroidery" not in section


def test_a_default_competitor_mark_the_user_changed_is_dropped():
    records = [
        _record("p1", "Still Rival", "Brand Type", ["Competitor"], trust="default"),
        _record("p2", "Now Inspo", "Brand Type", ["Competitor"], trust="default"),
    ]
    live = {"p1": {"Brand Type": ["Competitor"]}, "p2": {"Brand Type": ["Inspo"]}}
    text = render_handoff(records, live, EMPTY_QUEUE, live_options={}, none_ids=set())
    section = _between(text, "### Competitor marks set by default")
    assert "Still Rival" in section and "Now Inspo" not in section


def test_a_none_save_no_longer_noted_none_is_dropped():
    queue = {
        **EMPTY_QUEUE,
        "none": [{"source_id": "S1", "reason": "a meme"}, {"source_id": "S2", "reason": "a joke"}],
    }
    text = render_handoff([], {}, queue, live_options={}, none_ids={"S2"})
    section = _between(text, "### Saves that are neither brand nor lesson")
    assert "S2 · a joke" in section and "S1" not in section


def test_on_reviewed_shows_only_the_latest_apply(tmp_path):
    older = {**EMPTY_QUEUE, "on_reviewed": [{"source_id": "S1", "row": "Old"}]}
    newer = {**EMPTY_QUEUE, "on_reviewed": [{"source_id": "S2", "row": "New"}]}
    (tmp_path / "20261201T000000Z.json").write_text(json.dumps(older), encoding="utf-8")
    (tmp_path / "20261202T000000Z.json").write_text(json.dumps(newer), encoding="utf-8")
    assert load_queue(tmp_path)["on_reviewed"] == [{"source_id": "S2", "row": "New"}]


def test_live_options_reads_select_and_multi_select_option_sets():
    props = {
        "Country": {"type": "select", "select": {"options": [{"name": "India"}]}},
        "Technique": {"type": "multi_select", "multi_select": {"options": [{"name": "Lino"}]}},
        "City": {"type": "rich_text", "rich_text": {}},
    }
    assert live_options(props) == {"Country": {"India"}, "Technique": {"Lino"}}
