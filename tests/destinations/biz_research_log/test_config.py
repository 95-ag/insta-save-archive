import json

import pytest

from insta_save.destinations.biz_research_log.cells import (
    constant_fields,
    parse_reply_line,
    plan_cells,
    validate_options,
)
from insta_save.destinations.biz_research_log.config import (
    GENERIC_COLUMNS,
    DerivedCell,
    IntelConfig,
    TeachRule,
    load_intel_config,
)
from insta_save.destinations.biz_research_log.handoff import render_handoff
from insta_save.destinations.biz_research_log.match import IdbRow
from insta_save.destinations.biz_research_log.notion import property_payload

MINIMAL = IntelConfig(
    target="Leads",
    columns={
        "Name": "title",
        "Category": "multi_select",
        "Region": "select",
        "Source": "multi_select",
        "Note": "rich_text",
        "Research Status": "select",
    },
    type_column="Category",
    constant_cells={"Source": ["Feed"]},
    derived_cells=(DerivedCell("Category", "Rival", "Region", "Narnia"),),
    teach_rule=TeachRule("Category", "Lesson"),
)


def _write(tmp_path, data):
    path = tmp_path / "research.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def _brand_reply(fields, steps=()):
    return {
        "source_id": "S1",
        "kind": "brand",
        "brands": [{"name": "Acme", "fields": fields, "process_steps": list(steps)}],
    }


def _field(column, value):
    return {"column": column, "value": value, "source": "caption", "trust": "stated"}


def test_defaults_are_generic_and_carry_no_rules():
    config = IntelConfig()
    assert config.target == "Biz Research Log"
    assert config.business is None
    assert config.columns == GENERIC_COLUMNS
    assert config.kind_column == "Kind"
    assert config.website_column == "Website"
    assert config.url_column == "Instagram URL"
    assert config.constant_cells == {} and config.derived_cells == ()
    assert config.teach_rule is None and config.priority_values == ()


def test_the_default_columns_are_not_shared_between_configs():
    first = IntelConfig()
    first.columns["Extra"] = "rich_text"
    assert "Extra" not in IntelConfig().columns


def test_an_absent_file_gives_the_defaults(tmp_path):
    assert load_intel_config(tmp_path / "missing.json") == IntelConfig()


def test_a_file_overrides_what_it_names_and_keeps_the_other_defaults(tmp_path):
    columns = {**GENERIC_COLUMNS, "Category": "multi_select"}
    path = _write(
        tmp_path,
        {
            "target": "Leads",
            "columns": columns,
            "type_column": "Category",
            "derived_cells": [
                {
                    "when_column": "Category",
                    "when_value": "Rival",
                    "then_column": "Sells",
                    "then_value": "x",
                }
            ],
            "teach_rule": {"column": "Category", "value": "Lesson", "content_types": ["howto"]},
            "priority_values": ["Rival"],
        },
    )
    config = load_intel_config(path)
    assert config.target == "Leads"
    assert config.website_column == "Website" and config.kind_column == "Kind"
    assert config.derived_cells == (DerivedCell("Category", "Rival", "Sells", "x"),)
    assert config.teach_rule == TeachRule("Category", "Lesson", content_types=("howto",))
    assert config.priority_values == ("Rival",)


def test_an_unknown_key_is_refused_naming_the_file_and_key(tmp_path):
    path = _write(tmp_path, {"targt": "Leads"})
    with pytest.raises(ValueError) as exc:
        load_intel_config(path)
    assert "research.json" in str(exc.value) and "targt" in str(exc.value)


def test_an_unknown_key_inside_a_rule_is_refused(tmp_path):
    path = _write(tmp_path, {"teach_rule": {"column": "Kind", "value": "L", "min_step": 2}})
    with pytest.raises(ValueError, match="min_step"):
        load_intel_config(path)


def test_a_column_type_outside_the_five_is_refused(tmp_path):
    path = _write(tmp_path, {"columns": {"Name": "title", "Size": "number"}})
    with pytest.raises(ValueError) as exc:
        load_intel_config(path)
    assert "research.json" in str(exc.value) and "Size" in str(exc.value)


def test_a_derived_cell_must_read_the_type_column(tmp_path):
    path = _write(
        tmp_path,
        {
            "derived_cells": [
                {
                    "when_column": "Sells",
                    "when_value": "a",
                    "then_column": "Price",
                    "then_value": "b",
                }
            ]
        },
    )
    with pytest.raises(ValueError, match="Sells"):
        load_intel_config(path)


def test_a_constant_cell_is_written_with_its_configured_value_and_never_by_the_model():
    [field] = constant_fields(MINIMAL)
    assert (field.column, field.value, field.trust) == ("Source", ["Feed"], "stated")
    reply = parse_reply_line(
        _brand_reply([_field("Source", ["Other"]), _field("Note", "n")]), {"S1"}, config=MINIMAL
    )
    assert [f.column for f in reply.entities[0].fields] == ["Note"]
    assert "column 'Source' is not writable" in reply.dropped[0]


def test_name_research_status_and_the_kind_column_are_never_model_written():
    config = IntelConfig(
        columns={**MINIMAL.columns, "Kind": "select"}, kind_column="Kind", type_column="Category"
    )
    fields = [_field(c, "x") for c in ("Name", "Research Status", "Kind")]
    reply = parse_reply_line(_brand_reply(fields), {"S1"}, config=config)
    assert reply.entities[0].fields == ()
    assert [d.split(" is not")[0] for d in reply.dropped] == [
        "column 'Name'",
        "column 'Research Status'",
        "column 'Kind'",
    ]


def test_a_derived_cell_fills_an_empty_target_when_the_type_matches():
    reply = parse_reply_line(_brand_reply([_field("Category", ["Rival"])]), {"S1"}, config=MINIMAL)
    derived = [f for f in reply.entities[0].fields if f.column == "Region"]
    assert [(f.value, f.trust, f.derived) for f in derived] == [("Narnia", "inferred", True)]


def test_a_derived_cell_yields_to_a_stated_value():
    fields = [_field("Category", ["Rival"]), _field("Region", "Elsewhere")]
    reply = parse_reply_line(_brand_reply(fields), {"S1"}, config=MINIMAL)
    assert [f.value for f in reply.entities[0].fields if f.column == "Region"] == ["Elsewhere"]


def test_a_derived_cell_is_not_written_for_another_type():
    reply = parse_reply_line(_brand_reply([_field("Category", ["Peer"])]), {"S1"}, config=MINIMAL)
    assert all(f.column != "Region" for f in reply.entities[0].fields)


def test_the_teach_rule_adds_its_value_by_format_or_by_steps_but_not_for_a_promo():
    def category(tags, steps):
        reply = parse_reply_line(
            _brand_reply([_field("Category", ["Peer"])], steps),
            {"S1"},
            {"S1": tags},
            config=MINIMAL,
        )
        return next(f.value for f in reply.entities[0].fields if f.column == "Category")

    assert category(["tutorial"], []) == ["Peer", "Lesson"]
    assert category([], ["a", "b", "c"]) == ["Peer", "Lesson"]
    assert category([], ["a", "b"]) == ["Peer"]
    assert category(["promo"], ["a", "b", "c"]) == ["Peer"]


def test_the_teach_rule_thresholds_come_from_the_config():
    config = IntelConfig(
        type_column="Category",
        columns={**MINIMAL.columns},
        teach_rule=TeachRule("Category", "Lesson", content_types=("howto",), min_steps=2),
    )
    reply = parse_reply_line(
        _brand_reply([_field("Category", ["Peer"])]), {"S1"}, {"S1": ["howto"]}, config=config
    )
    assert reply.entities[0].fields[0].value == ["Peer", "Lesson"]
    reply = parse_reply_line(
        _brand_reply([_field("Category", ["Peer"])], ["a", "b"]), {"S1"}, config=config
    )
    assert reply.entities[0].fields[0].value == ["Peer", "Lesson"]


def test_without_a_teach_rule_the_model_value_is_kept_as_given():
    config = IntelConfig(type_column="Category", columns={**MINIMAL.columns})
    reply = parse_reply_line(
        _brand_reply([_field("Category", ["Lesson"])], ["a", "b", "c"]), {"S1"}, config=config
    )
    assert reply.entities[0].fields[0].value == ["Lesson"]


def test_validate_options_reads_column_types_from_the_config():
    kept, missing = validate_options(constant_fields(MINIMAL), {"Source": {"Feed"}}, config=MINIMAL)
    assert [f.column for f in kept] == ["Source"] and missing == []
    kept, missing = validate_options(constant_fields(MINIMAL), {}, config=MINIMAL)
    assert kept == () and missing == [("Source", "Feed")]


def test_a_derived_cell_is_planned_only_on_a_row_of_the_matching_type():
    fields = (
        parse_reply_line(_brand_reply([_field("Category", ["Rival"])]), {"S1"}, config=MINIMAL)
        .entities[0]
        .fields
    )

    def row(category):
        return IdbRow(
            "r",
            "Acme",
            None,
            None,
            category,
            None,
            frozenset({"Name", "Category"}),
            True,
            frozenset(),
        )

    assert "Region" in plan_cells(row(("Rival",)), fields, MINIMAL).writes
    assert "Region" not in plan_cells(row(("Peer",)), fields, MINIMAL).writes


BAD_REFERENCES = [
    ("constant_cells", {"constant_cells": {"Source": ["Feed"]}}, "constant_cells.Source"),
    (
        "derived then_column",
        {
            "derived_cells": [
                {
                    "when_column": "Kind",
                    "when_value": "a",
                    "then_column": "Missing",
                    "then_value": "b",
                }
            ]
        },
        "derived_cells[0].then_column",
    ),
    ("type_column", {"type_column": "Missing"}, "type_column"),
    ("website_column", {"website_column": "Missing"}, "website_column"),
    ("url_column", {"url_column": "Missing"}, "url_column"),
    ("kind_column", {"kind_column": "Missing"}, "kind_column"),
]


@pytest.mark.parametrize(
    "raw,key", [c[1:] for c in BAD_REFERENCES], ids=[c[0] for c in BAD_REFERENCES]
)
def test_a_column_the_file_names_but_does_not_declare_is_refused_at_load(tmp_path, raw, key):
    with pytest.raises(ValueError) as exc:
        load_intel_config(_write(tmp_path, raw))
    assert "research.json" in str(exc.value) and key in str(exc.value)


def test_a_teach_rule_on_a_column_that_is_not_declared_is_refused(tmp_path):
    path = _write(tmp_path, {"teach_rule": {"column": "Missing", "value": "x"}})
    with pytest.raises(ValueError, match="teach_rule.column"):
        load_intel_config(path)


def test_a_teach_rule_must_use_the_type_column(tmp_path):
    columns = {**GENERIC_COLUMNS, "Category": "multi_select"}
    path = _write(
        tmp_path,
        {
            "columns": columns,
            "type_column": "Category",
            "teach_rule": {"column": "Sells", "value": "x"},
        },
    )
    with pytest.raises(ValueError, match="teach_rule.column"):
        load_intel_config(path)


def test_rules_on_a_type_column_that_is_not_a_multi_select_are_refused(tmp_path):
    path = _write(tmp_path, {"teach_rule": {"column": "Kind", "value": "Lesson"}})
    with pytest.raises(ValueError, match="multi_select"):
        load_intel_config(path)


def test_a_file_that_is_not_json_is_refused_naming_the_file(tmp_path):
    path = tmp_path / "research.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError, match="research.json: not valid JSON"):
        load_intel_config(path)


def test_columns_that_are_not_an_object_are_refused_naming_the_file(tmp_path):
    with pytest.raises(ValueError, match="research.json: columns must be an object"):
        load_intel_config(_write(tmp_path, {"columns": ["Name"]}))


def test_the_teach_rule_value_is_written_as_a_multi_select_payload():
    reply = parse_reply_line(
        _brand_reply([_field("Category", ["Peer"])]), {"S1"}, {"S1": ["tutorial"]}, config=MINIMAL
    )
    [field] = reply.entities[0].fields
    assert property_payload(field.column, field.value, MINIMAL) == {
        "multi_select": [{"name": "Peer"}, {"name": "Lesson"}]
    }


def _handoff(config):
    records = [
        {
            "page_id": "p1",
            "row_name": "Acme",
            "column": "Category",
            "value": ["Rival"],
            "source": "title",
            "trust": "default",
            "written_at": "t",
        }
    ]
    queue = {"missing_options": [], "disagreements": [], "on_reviewed": [], "none": []}
    return render_handoff(
        records,
        {"p1": {"Category": ["Rival"]}},
        queue,
        live_options={},
        none_ids=set(),
        config=config,
    )


def test_a_generic_handoff_has_no_priority_note_and_no_marks_section():
    text = _handoff(IntelConfig())
    assert "## Queue for Cowork" in text
    assert "### Rows needing the shop pass\n" in text
    assert "first)" not in text and "marks set by default" not in text
    assert text.startswith("# Biz Research Log — Cowork handoff")


def test_two_derived_cells_on_one_value_name_it_once_in_the_marks_heading():
    config = IntelConfig(
        columns={**MINIMAL.columns},
        type_column="Category",
        derived_cells=(
            DerivedCell("Category", "Rival", "Region", "Narnia"),
            DerivedCell("Category", "Rival", "Note", "n"),
        ),
    )
    text = _handoff(config)
    assert "### Rival marks set by default" in text
    assert "Rival and Rival" not in text


BAD_SHAPES = [
    ("constant_cells list", {"constant_cells": ["Source"]}, "constant_cells"),
    ("constant_cells value", {"constant_cells": {"Website": 5}}, "constant_cells"),
    ("derived_cells number", {"derived_cells": 5}, "derived_cells"),
    ("derived_cells item", {"derived_cells": ["Rival"]}, "derived_cells"),
    ("priority_values text", {"priority_values": "Rival"}, "priority_values"),
    ("priority_values item", {"priority_values": [1]}, "priority_values"),
    (
        "content_types text",
        {"teach_rule": {"column": "Kind", "value": "x", "content_types": "ab"}},
        "content_types",
    ),
    ("column type", {"columns": {"Name": ["title"]}}, "columns"),
    ("teach_rule list", {"teach_rule": ["Kind"]}, "teach_rule"),
]


@pytest.mark.parametrize("raw,key", [c[1:] for c in BAD_SHAPES], ids=[c[0] for c in BAD_SHAPES])
def test_a_wrong_shaped_section_is_refused_naming_the_file_and_key(tmp_path, raw, key):
    with pytest.raises(ValueError) as exc:
        load_intel_config(_write(tmp_path, raw))
    assert "research.json" in str(exc.value) and key in str(exc.value)


@pytest.mark.parametrize(
    "columns",
    [
        {"Category": "multi_select"},
        {"Title": "title", "Category": "multi_select"},
        {"Name": "title", "Alt": "title", "Category": "multi_select"},
        {"Name": "rich_text", "Category": "multi_select"},
    ],
)
def test_columns_without_exactly_one_title_named_name_are_refused(tmp_path, columns):
    with pytest.raises(ValueError, match="exactly one title column, named 'Name'"):
        load_intel_config(_write(tmp_path, {"columns": columns}))


def test_a_type_column_that_is_neither_select_nor_multi_select_is_refused(tmp_path):
    path = _write(tmp_path, {"kind_column": None, "type_column": "Sells"})
    with pytest.raises(ValueError) as exc:
        load_intel_config(path)
    assert "research.json" in str(exc.value) and "type_column" in str(exc.value)


def test_a_priority_value_matches_a_select_type_whole_not_as_a_substring():
    config = IntelConfig(priority_values=("Rival",))

    def order(types):
        records = [
            {
                "page_id": f"p{i}",
                "row_name": f"Row{i}",
                "column": "Kind",
                "value": value,
                "source": "title",
                "trust": "stated",
                "written_at": "t",
            }
            for i, value in enumerate(types)
        ]
        queue = {"missing_options": [], "disagreements": [], "on_reviewed": [], "none": []}
        text = render_handoff(records, {}, queue, live_options={}, none_ids=set(), config=config)
        return [line for line in text.splitlines() if line.startswith("- Row")]

    listed = order(["Rivalry watch", "Rival"])
    assert listed[0].startswith("- Row1")
