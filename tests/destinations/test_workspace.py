from insta_save.destinations import workspace


def test_sections_in_order():
    sections = workspace.TIER_TWO_SECTIONS
    assert [(name, s.key) for name, s in sections.items()] == [
        ("knowledge", "knowledge"),
        ("meals", "meals"),
        ("research", "research"),
    ]
    assert [
        (s.key, s.heading, s.tier_label, [(d.env_key, d.title) for d in s.databases])
        for s in sections.values()
    ] == [
        (
            "knowledge",
            "Knowledge Extract",
            "(Tier 2)",
            [("NOTION_KNOWLEDGE_DATABASE_ID", "Knowledge Extract")],
        ),
        (
            "meals",
            "Meal Planning",
            "(Tier 2)",
            [("NOTION_RECIPE_DATABASE_ID", "Recipes"), ("NOTION_GROCERY_DATABASE_ID", "Grocery")],
        ),
        (
            "research",
            "Biz Research Log",
            "(Tier 2)",
            [("NOTION_RESEARCH_DATABASE_ID", "Biz Research Log")],
        ),
    ]


def test_config_examples():
    assert workspace.CONFIG_EXAMPLES == {
        "knowledge": ["routes"],
        "meals": ["routes", "meals"],
        "research": ["routes", "research"],
    }


def test_sample_topics():
    assert workspace.SAMPLE_TOPICS == ("Tips & How-tos", "Ideas & Inspiration", "Tools & Resources")
