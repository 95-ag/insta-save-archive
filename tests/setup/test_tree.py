from insta_save.destinations.workspace import SAMPLE_TOPICS, TIER_TWO_SECTIONS
from insta_save.setup.tree import SAMPLE_TOPIC_COUNT, next_steps, plan_lines, result_lines
from insta_save.setup.workspace import ARCHIVE_SECTION

KNOWLEDGE = TIER_TWO_SECTIONS["knowledge"]
MEALS = TIER_TWO_SECTIONS["meals"]


def test_plan_tree_matches_the_design_mock():
    lines = plan_lines(
        "ISA Test",
        {
            "intro": True,
            "sections": ["archive", "knowledge"],
            "databases": ["NOTION_DATABASE_ID", "NOTION_KNOWLEDGE_DATABASE_ID"],
        },
        [ARCHIVE_SECTION, KNOWLEDGE],
        ["run", "routes"],
        ["NOTION_DATABASE_ID", "NOTION_KNOWLEDGE_DATABASE_ID"],
        new_topics=True,
        guard_path="data/kb-user-blocks.json",
    )
    text = "\n".join(lines)
    assert 'In Notion — inside "ISA Test":' in text
    assert "├─ ISA Help" in text and "└─ Insta Saves" in text
    assert "Knowledge Extract    (database, 3 sample topics)" in text
    assert "On your computer — in the project folder:" in text
    assert ".env      2 database ids added" in text
    assert "config/   run.json, routes.json" in text
    assert "data/     kb-user-blocks.json   (keeps ISA off your own text" in text
    assert "guard" not in text


def test_plan_tree_columns_line_up():
    lines = plan_lines(
        "ISA Test",
        {"intro": True, "sections": ["archive"], "databases": ["NOTION_DATABASE_ID"]},
        [ARCHIVE_SECTION],
        [],
        [],
        new_topics=False,
    )
    notes = [line.index("(") for line in lines if "(" in line]
    assert len(notes) == 2 and notes[0] == notes[1]


def test_plan_lists_only_what_this_run_adds():
    lines = plan_lines(
        "P",
        {"intro": False, "sections": [], "databases": ["NOTION_RECIPE_DATABASE_ID"]},
        [ARCHIVE_SECTION, MEALS],
        [],
        [],
        new_topics=False,
    )
    text = "\n".join(lines)
    assert "Recipes" in text and "Insta Saves" not in text and "ISA Help" not in text
    assert "Grocery" not in text and "On your computer" not in text


def test_plan_names_the_page_link_when_it_is_written():
    text = "\n".join(
        plan_lines("P", {"intro": False, "databases": []}, [], [], ["NOTION_PARENT_PAGE_ID"], False)
    )
    assert ".env      your page link added" in text


def test_result_marks_each_made_item():
    text = "\n".join(
        result_lines(
            "ISA Test",
            {"NOTION_DATABASE_ID": "a"},
            True,
            [],
            ["NOTION_DATABASE_ID"],
            ["run"],
            [ARCHIVE_SECTION],
        )
    )
    assert "✓ Insta Saves" in text and "✓ ISA Help" in text
    assert "✓ .env" in text and "✓ config/   run.json" in text


def test_result_counts_the_sample_topics_made():
    text = "\n".join(
        result_lines(
            "P",
            {"NOTION_KNOWLEDGE_DATABASE_ID": "a"},
            False,
            ["x", "y"],
            [],
            [],
            [KNOWLEDGE],
        )
    )
    assert "✓ Knowledge Extract" in text and "(database, 2 sample topics)" in text


def test_the_plan_promises_as_many_sample_topics_as_are_made():
    assert SAMPLE_TOPIC_COUNT == len(SAMPLE_TOPICS)


def test_next_steps_say_where_each_happens():
    steps = next_steps(["research"], research_business_empty=True)
    assert (
        steps[0] == "1. In the terminal: isa discover            (find your Instagram collections)"
    )
    assert steps[1] == "2. In the terminal: isa run --mode first-time"
    assert steps[2].startswith(
        '3. In an editor: open config/research.json and write one line about your business in "business"'
    )


def test_next_steps_without_tier_two_are_the_two_commands():
    assert len(next_steps([], research_business_empty=False)) == 2
    assert len(next_steps(["research"], research_business_empty=False)) == 3


def test_no_guard_line_without_a_path():
    text = "\n".join(
        plan_lines("P", {"intro": False, "databases": []}, [], ["run"], [], new_topics=True)
    )
    assert "kb-user-blocks" not in text


def test_env_only_work_has_no_leading_blank_lines():
    lines = plan_lines(
        "P", {"intro": False, "databases": []}, [], [], ["NOTION_DATABASE_ID"], False
    )
    assert lines[0] == "On your computer — in the project folder:"


def test_result_shows_the_guard_file_when_samples_were_made():
    text = "\n".join(result_lines("P", {}, False, ["x"], [], [], [], "keep/mine.json"))
    assert "✓ keep/     mine.json   (keeps ISA off your own text" in text
    assert "mine.json" not in "\n".join(result_lines("P", {}, False, ["x"], [], [], []))
