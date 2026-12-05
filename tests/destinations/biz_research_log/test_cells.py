from insta_save.destinations.biz_research_log.cells import (
    FieldValue,
    parse_reply_line,
    plan_cells,
    research_status_write,
    validate_options,
)
from insta_save.destinations.biz_research_log.match import IdbRow

IDS = {"a1", "b2"}


def _field(column, value, source="caption", trust="stated"):
    return {"column": column, "value": value, "source": source, "trust": trust}


def _brand(name="Okhai", fields=(), **extra):
    return {"name": name, "fields": list(fields), **extra}


def _row(filled=(), brand_type=(), research_status=None, isa_made=False):
    return IdbRow(
        "p1",
        "Okhai",
        None,
        None,
        tuple(brand_type),
        research_status,
        frozenset(filled),
        isa_made,
        frozenset(),
    )


def test_parse_salvages_a_save_with_one_bad_field():
    obj = {
        "source_id": "a1",
        "kind": "brand",
        "brands": [_brand(fields=[_field("Category", ["Inspo"]), _field("Region", 5)])],
    }
    reply = parse_reply_line(obj, IDS)
    assert reply.kind == "brand"
    assert [f.column for f in reply.entities[0].fields] == ["Category"]
    assert any("Region" in d for d in reply.dropped)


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


def _brand_type(brand_type, steps, tags):
    obj = {
        "source_id": "a1",
        "kind": "brand",
        "brands": [_brand(fields=[_field("Category", brand_type)], process_steps=steps)],
    }
    entity = parse_reply_line(obj, IDS, {"a1": tags}).entities[0]
    return [f.value for f in entity.fields if f.column == "Category"]


def test_a_brand_tutorial_is_learning_with_no_stated_step():
    assert _brand_type(["Inspo"], [], ["tutorial", "upcycled-fashion"]) == [["Inspo", "Lesson"]]
    assert _brand_type(["Inspo"], [], ["tips-hacks"]) == [["Inspo", "Lesson"]]


def test_a_brand_stating_three_steps_is_learning_unless_a_promo():
    steps = ["Carve the block", "Ink it", "Print"]
    assert _brand_type(["Rival"], steps, ["case-study"]) == [["Rival", "Lesson"]]
    assert _brand_type(["Rival"], steps, ["promo"]) == [["Rival"]]
    assert _brand_type(["Rival"], steps[:2], ["case-study"]) == [["Rival"]]


def test_the_models_learning_on_a_brand_is_ignored():
    assert _brand_type(["Inspo", "Lesson"], ["Carve"], ["case-study"]) == [["Inspo"]]
    assert _brand_type(["Lesson"], [], ["promo"]) == []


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
        f.column == "Category" and f.value == ["Lesson"] for f in reply.entities[0].fields
    )


def test_none_kind_keeps_its_reason():
    reply = parse_reply_line({"source_id": "a1", "kind": "none", "reason": "meme"}, IDS)
    assert reply.kind == "none" and reply.reason == "meme" and reply.entities == ()


def test_unknown_option_is_dropped_and_reported():
    fields = (
        FieldValue("Method", ["Lino Block", "Embroidery"], "caption", "stated"),
        FieldValue("City", "Jaipur", "caption", "stated"),
    )
    kept, missing = validate_options(fields, {"Method": {"Lino Block", "Sewn"}})
    assert [(f.column, f.value) for f in kept] == [
        ("Method", ["Lino Block"]),
        ("City", "Jaipur"),
    ]
    assert missing == [("Method", "Embroidery")]


def test_select_with_no_live_option_is_dropped():
    fields = (FieldValue("Region", "Mars", "caption", "stated"),)
    kept, missing = validate_options(fields, {"Region": {"Narnia"}})
    assert kept == () and missing == [("Region", "Mars")]


def test_plan_cells_writes_only_empty_columns():
    fields = (
        FieldValue("City", "Jaipur", "caption", "stated"),
        FieldValue("Region", "Narnia", "caption", "stated"),
    )
    plan = plan_cells(_row(filled={"Region"}), fields)
    assert list(plan.writes) == ["City"]
    assert [f.column for f in plan.disagreements] == ["Region"]


def test_plan_cells_writes_everything_on_a_new_row():
    fields = (FieldValue("City", "Jaipur", "caption", "stated"),)
    assert list(plan_cells(None, fields).writes) == ["City"]


def test_plan_cells_adds_learning_to_a_filled_brand_type_on_an_isa_row():
    fields = (FieldValue("Category", ["Inspo", "Lesson"], "summary", "inferred"),)
    plan = plan_cells(_row(filled={"Category"}, brand_type=("Inspo",), isa_made=True), fields)
    assert plan.writes["Category"].value == ["Inspo", "Lesson"]
    assert plan.disagreements == []


def test_plan_cells_never_adds_learning_to_the_owners_row():
    fields = (FieldValue("Category", ["Inspo", "Lesson"], "summary", "inferred"),)
    plan = plan_cells(_row(filled={"Category"}, brand_type=("Inspo",)), fields)
    assert "Category" not in plan.writes
    assert [f.value for f in plan.disagreements] == [["Lesson"]]


def test_plan_cells_never_adds_competitor_to_a_filled_brand_type():
    fields = (FieldValue("Category", ["Rival"], "caption", "default"),)
    plan = plan_cells(_row(filled={"Category"}, brand_type=("Inspo",)), fields)
    assert "Category" not in plan.writes
    assert [f.value for f in plan.disagreements] == [["Rival"]]


def test_research_status_never_lowers_reviewed():
    assert research_status_write(None) == "Imported"
    assert research_status_write(_row()) == "Imported"
    assert research_status_write(_row(research_status="Reviewed")) is None
    assert research_status_write(_row(research_status="Enriched")) is None


def test_parse_reads_the_entry_lead_points_and_watch():
    obj = {
        "source_id": "b2",
        "kind": "lesson",
        "lessons": [
            {
                "title": "Puff coaster — sewing tutorial",
                "lead": "Puff coaster",
                "watch": True,
                "points": [
                    {"label": "What", "text": "A padded coaster"},
                    {"label": "Steps", "text": "not a point"},
                    {"label": "Tip"},
                    "junk",
                ],
                "steps": ["Cut"],
                "fields": [],
            }
        ],
    }
    entity = parse_reply_line(obj, IDS).entities[0]
    assert entity.lead == "Puff coaster" and entity.watch is True
    assert entity.points == (("What", "A padded coaster"),)
    assert entity.steps == ("Cut",)


def test_parse_entry_defaults_when_the_reply_has_none():
    entity = parse_reply_line({"source_id": "a1", "kind": "brand", "brands": [_brand()]}, IDS)
    entity = entity.entities[0]
    assert entity.lead is None and entity.points == () and entity.watch is False


def _country(brand_type, country=None):
    fields = [_field("Category", brand_type, source="summary", trust="default")]
    if country:
        fields.append(_field("Region", country))
    obj = {"source_id": "a1", "kind": "brand", "brands": [_brand(fields=fields)]}
    entity = parse_reply_line(obj, IDS).entities[0]
    return [(f.value, f.source, f.trust) for f in entity.fields if f.column == "Region"]


def test_a_competitor_without_a_country_takes_the_derived_value_inferred():
    assert _country(["Rival"]) == [("Narnia", "summary", "inferred")]
    assert _country(["Rival"], "US") == [("US", "caption", "stated")]
    assert _country(["Inspo"]) == []


def test_the_model_cannot_write_discovery_source():
    obj = {
        "source_id": "a1",
        "kind": "brand",
        "brands": [_brand(fields=[_field("Source", ["Google"])])],
    }
    reply = parse_reply_line(obj, IDS)
    assert reply.entities[0].fields == ()


def _competitor_fields():
    obj = {
        "source_id": "a1",
        "kind": "brand",
        "brands": [_brand(fields=[_field("Category", ["Rival"], trust="default")])],
    }
    fields = parse_reply_line(obj, IDS).entities[0].fields
    kept, _ = validate_options(fields, {"Category": {"Rival"}, "Region": {"Narnia"}})
    return kept


def test_a_derived_country_lands_on_a_new_row_or_a_competitor_row():
    assert plan_cells(None, _competitor_fields()).writes["Region"].value == "Narnia"
    row = _row(filled={"Category"}, brand_type=["Rival", "Inspo"])
    assert plan_cells(row, _competitor_fields()).writes["Region"].value == "Narnia"
    empty = _row()
    assert plan_cells(empty, _competitor_fields()).writes["Region"].value == "Narnia"


def test_a_derived_country_never_lands_on_a_user_row_that_is_not_a_competitor():
    row = _row(filled={"Category"}, brand_type=["Inspo"])
    plan = plan_cells(row, _competitor_fields())
    assert "Region" not in plan.writes
    assert [f.column for f in plan.disagreements] == ["Category"]


def test_a_stated_country_still_lands_on_a_non_competitor_row():
    row = _row(filled={"Category"}, brand_type=["Inspo"])
    fields = (FieldValue("Region", "Narnia", "caption", "stated"),)
    assert plan_cells(row, fields).writes["Region"].value == "Narnia"
