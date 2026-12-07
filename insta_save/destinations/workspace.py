"""Tier 2 sections, config examples and sample topics for `isa build-notion`."""

from insta_save.setup.workspace import DatabaseSpec, Section

TIER_TWO_SECTIONS: dict[str, Section] = {
    "knowledge": Section(
        key="knowledge",
        heading="Knowledge Extract",
        tier_label="(Tier 2)",
        line="One page per topic; each save is filed onto the page it belongs to.",
        databases=(DatabaseSpec("NOTION_KNOWLEDGE_DATABASE_ID", "Knowledge Extract"),),
    ),
    "meals": Section(
        key="meals",
        heading="Meal Planning",
        tier_label="(Tier 2)",
        line="Saved recipes become recipe rows, and their ingredients link to your grocery list.",
        databases=(
            DatabaseSpec("NOTION_RECIPE_DATABASE_ID", "Recipes"),
            DatabaseSpec("NOTION_GROCERY_DATABASE_ID", "Grocery"),
        ),
    ),
    "research": Section(
        key="research",
        heading="Biz Research Log",
        tier_label="(Tier 2)",
        line="One row per brand or lesson found in your saves, for market research.",
        databases=(DatabaseSpec("NOTION_RESEARCH_DATABASE_ID", "Biz Research Log"),),
    ),
}

CONFIG_EXAMPLES = {
    "knowledge": ["routes"],
    "meals": ["routes", "meals"],
    "research": ["routes", "research"],
}

SAMPLE_TOPICS = ("Tips & How-tos", "Ideas & Inspiration", "Tools & Resources")
