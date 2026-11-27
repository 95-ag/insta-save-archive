import json
from types import SimpleNamespace

from insta_save.intel_handoff import (
    build_handoff,
    live_values_from_pages,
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
    text = render_handoff(records, live, EMPTY_QUEUE)
    assert "City · changed since ISA" in text
    assert "Country · India · caption · stated" in text
    assert "Delhi" not in text


def test_handoff_omits_cells_isa_never_wrote():
    records = [_record("p1", "Mime", "City", "Delhi")]
    live = {"p1": {"City": "Delhi", "Quick Notes": "my note", "Country": "India"}}
    text = render_handoff(records, live, EMPTY_QUEUE)
    assert "Quick Notes" not in text and "my note" not in text
    assert "Country" not in text


def test_queue_lists_competitors_before_inspo():
    records = [
        _record("p1", "Aaa Inspo", "Brand Type", ["Inspo"]),
        _record("p2", "Zzz Rival", "Brand Type", ["Competitor"], trust="default"),
    ]
    live = {"p1": {"Brand Type": ["Inspo"]}, "p2": {"Brand Type": ["Competitor"]}}
    text = render_handoff(records, live, EMPTY_QUEUE)
    shop = text.split("### Rows needing the shop pass")[1].split("###")[0]
    assert shop.index("Zzz Rival") < shop.index("Aaa Inspo")
    defaults = text.split("### Competitor marks set by default")[1].split("###")[0]
    assert "Zzz Rival" in defaults and "Aaa Inspo" not in defaults


def test_handoff_lists_missing_options_disagreements_reviewed_and_none():
    queue = {
        "missing_options": [{"source_id": "S1", "column": "Technique", "value": "Embroidery"}],
        "disagreements": [{"source_id": "S2", "row": "Mime", "column": "Country", "value": "UK"}],
        "on_reviewed": [{"source_id": "S3", "row": "Popflex"}],
        "none": [{"source_id": "S4", "reason": "a meme"}],
    }
    text = render_handoff([], {}, queue)
    assert "Technique · Embroidery · S1" in text
    assert "Mime · Country · UK · S2" in text
    assert "Popflex · S3" in text
    assert "S4 · a meme" in text


def test_empty_sections_say_none():
    text = render_handoff([], {}, EMPTY_QUEUE)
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
    monkeypatch.setattr(
        "insta_save.intel_handoff.read_live_values", lambda e: {"p1": {"City": "Delhi"}}
    )
    path = build_handoff(env)
    assert "City · Delhi · caption · stated" in path.read_text(encoding="utf-8")


def test_load_queue_merges_every_run_without_repeats(tmp_path):
    from insta_save.intel_handoff import load_queue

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
    from insta_save.intel_handoff import load_queue

    assert load_queue(tmp_path / "nope") == EMPTY_QUEUE
