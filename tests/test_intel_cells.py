from insta_save.intel_cells import (
    FieldValue,
    parse_reply_line,
    plan_cells,
    research_status_write,
    validate_options,
)
from insta_save.intel_match import IdbRow

IDS = {"a1", "b2"}


def _field(column, value, source="caption", trust="stated"):
    return {"column": column, "value": value, "source": source, "trust": trust}


def _brand(name="Okhai", fields=(), **extra):
    return {"name": name, "fields": list(fields), **extra}


def _row(filled=(), brand_type=(), research_status=None):
    return IdbRow(
        "p1",
        "Okhai",
        None,
        None,
        tuple(brand_type),
        research_status,
        frozenset(filled),
        False,
        frozenset(),
    )


def test_parse_salvages_a_save_with_one_bad_field():
    obj = {
        "source_id": "a1",
        "kind": "brand",
        "brands": [_brand(fields=[_field("Brand Type", ["Competitor"]), _field("Country", 5)])],
    }
    reply = parse_reply_line(obj, IDS)
    assert reply.kind == "brand"
    assert [f.column for f in reply.entities[0].fields] == ["Brand Type"]
    assert any("Country" in d for d in reply.dropped)


def test_parse_drops_quick_notes_and_ideas_sparked():
    obj = {
        "source_id": "a1",
        "kind": "brand",
        "brands": [
            _brand(
                fields=[
                    _field("Quick Notes", "nice"),
                    _field("Ideas Sparked", "x"),
                    _field("Research Status", "Enriched"),
                    _field("City", "Jaipur"),
                ]
            )
        ],
    }
    reply = parse_reply_line(obj, IDS)
    assert [f.column for f in reply.entities[0].fields] == ["City"]
    assert len(reply.dropped) == 3


def test_parse_rejects_unknown_trust():
    obj = {
        "source_id": "a1",
        "kind": "brand",
        "brands": [_brand(fields=[_field("City", "Jaipur", trust="certain")])],
    }
    reply = parse_reply_line(obj, IDS)
    assert reply.entities[0].fields == ()
    assert reply.dropped


def test_parse_returns_none_without_a_usable_id_or_kind():
    assert parse_reply_line({"kind": "brand"}, IDS) is None
    assert parse_reply_line({"source_id": "a1"}, IDS) is None
    assert parse_reply_line({"source_id": "a1", "kind": "poem"}, IDS) is None
    assert parse_reply_line({"source_id": "zzz", "kind": "none"}, IDS) is None


def test_process_steps_add_learning_to_brand_type():
    obj = {
        "source_id": "a1",
        "kind": "brand",
        "brands": [
            _brand(
                fields=[_field("Brand Type", ["Competitor"])],
                process_steps=["Carve the block", "Print"],
            )
        ],
    }
    entity = parse_reply_line(obj, IDS).entities[0]
    assert entity.steps == ("Carve the block", "Print")
    brand_type = [f for f in entity.fields if f.column == "Brand Type"]
    assert len(brand_type) == 1 and brand_type[0].value == ["Competitor", "Learning"]


def test_parse_reads_several_lessons():
    obj = {
        "source_id": "b2",
        "kind": "lesson",
        "lessons": [
            {"title": "Lino print a tee", "steps": ["Carve", "Ink"], "fields": []},
            {"title": "Fix a bleed", "steps": ["Wash"], "fields": []},
        ],
    }
    reply = parse_reply_line(obj, IDS)
    assert [e.name for e in reply.entities] == ["Lino print a tee", "Fix a bleed"]
    assert all(e.kind == "lesson" for e in reply.entities)
    assert reply.entities[0].steps == ("Carve", "Ink")
    assert any(
        f.column == "Brand Type" and f.value == ["Learning"] for f in reply.entities[0].fields
    )


def test_none_kind_keeps_its_reason():
    reply = parse_reply_line({"source_id": "a1", "kind": "none", "reason": "meme"}, IDS)
    assert reply.kind == "none" and reply.reason == "meme" and reply.entities == ()


def test_unknown_option_is_dropped_and_reported():
    fields = (
        FieldValue("Technique", ["Lino Block", "Embroidery"], "caption", "stated"),
        FieldValue("City", "Jaipur", "caption", "stated"),
    )
    kept, missing = validate_options(fields, {"Technique": {"Lino Block", "Sewn"}})
    assert [(f.column, f.value) for f in kept] == [
        ("Technique", ["Lino Block"]),
        ("City", "Jaipur"),
    ]
    assert missing == [("Technique", "Embroidery")]


def test_select_with_no_live_option_is_dropped():
    fields = (FieldValue("Country", "Mars", "caption", "stated"),)
    kept, missing = validate_options(fields, {"Country": {"India"}})
    assert kept == () and missing == [("Country", "Mars")]


def test_plan_cells_writes_only_empty_columns():
    fields = (
        FieldValue("City", "Jaipur", "caption", "stated"),
        FieldValue("Country", "India", "caption", "stated"),
    )
    plan = plan_cells(_row(filled={"Country"}), fields)
    assert list(plan.writes) == ["City"]
    assert [f.column for f in plan.disagreements] == ["Country"]


def test_plan_cells_writes_everything_on_a_new_row():
    fields = (FieldValue("City", "Jaipur", "caption", "stated"),)
    assert list(plan_cells(None, fields).writes) == ["City"]


def test_plan_cells_adds_learning_to_a_filled_brand_type():
    fields = (FieldValue("Brand Type", ["Inspo", "Learning"], "summary", "inferred"),)
    plan = plan_cells(_row(filled={"Brand Type"}, brand_type=("Inspo",)), fields)
    assert plan.writes["Brand Type"].value == ["Inspo", "Learning"]
    assert plan.disagreements == []


def test_plan_cells_never_adds_competitor_to_a_filled_brand_type():
    fields = (FieldValue("Brand Type", ["Competitor"], "caption", "default"),)
    plan = plan_cells(_row(filled={"Brand Type"}, brand_type=("Inspo",)), fields)
    assert "Brand Type" not in plan.writes
    assert [f.value for f in plan.disagreements] == [["Competitor"]]


def test_research_status_never_lowers_reviewed():
    assert research_status_write(None) == "Imported"
    assert research_status_write(_row()) == "Imported"
    assert research_status_write(_row(research_status="Reviewed")) is None
    assert research_status_write(_row(research_status="Enriched")) is None
