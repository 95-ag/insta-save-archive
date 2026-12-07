"""Every config template must load through its own loader.

`config/routes.example.json` drifted into an unloadable shape — its `by_tag` was a dict while
`load_routes` reads an ordered list of pairs — and nothing caught it, because no template was
load-tested. Copying it to `config/routes.json` raised
`ValueError: too many values to unpack (expected 2)`.
"""

import json
import re
from itertools import product
from pathlib import Path

import pytest

from insta_save.config.collections import load_collections
from insta_save.destinations.biz_research_log.config import load_intel_config
from insta_save.destinations.recipes.config import load_recipes
from insta_save.routing.config import load_routes
from insta_save.config.run import load_run_config
from insta_save.config.tags import load_vocab

CASES = [
    ("config/collections.example.json", load_collections),
    ("config/research.example.json", load_intel_config),
    ("config/meals.example.json", load_recipes),
    ("config/routes.example.json", load_routes),
    ("config/run.example.json", load_run_config),
    ("config/tags.example.json", load_vocab),
]


@pytest.mark.parametrize("path,loader", CASES, ids=[c[0].split("/")[-1] for c in CASES])
def test_every_example_config_loads_through_its_own_loader(path, loader):
    assert loader(path) is not None


def test_the_routes_template_exercises_every_rule_type():
    """A template that omits a rule type lets that type drift unnoticed — `by_primary_topic`
    now WINS precedence and was absent from the template entirely."""
    cfg = load_routes("config/routes.example.json")
    assert cfg.by_tag, "by_tag must be a non-empty ordered list of [tag, target] pairs"
    assert cfg.by_primary_topic, "by_primary_topic must be shown — it outranks by_tag"
    assert isinstance(cfg.by_tag[0], tuple) and len(cfg.by_tag[0]) == 2


def test_the_routes_template_routes_a_primary_topic_ahead_of_a_tag():
    """Proves the precedence the template is meant to demonstrate."""
    cfg = load_routes("config/routes.example.json")
    topic, topic_target = next(iter(cfg.by_primary_topic.items()))
    tag, tag_target = cfg.by_tag[0]
    assert cfg.route_for([tag], [], [], primary_topic=topic) == topic_target
    assert cfg.route_for([tag], [], []) == tag_target


def test_the_routes_template_has_one_rule_into_each_destination():
    targets = {target for _tag, target in load_routes("config/routes.example.json").by_tag}
    assert {
        "Tips & How-tos",
        "Ideas & Inspiration",
        "Tools & Resources",
        "Recipes",
        "Biz Research Log",
    } <= targets


def test_routes_example_routes_content_types_to_the_sample_topics():
    by_tag = load_routes("config/routes.example.json").by_tag
    assert ("tutorial", "Tips & How-tos") in by_tag
    assert ("inspo", "Ideas & Inspiration") in by_tag
    assert ("tool", "Tools & Resources") in by_tag


def test_tags_example_has_inspo():
    assert "inspo" in load_vocab("config/tags.example.json").content_types


def test_recipes_example_cuisines_are_real():
    raw = json.loads(Path("config/meals.example.json").read_text())
    assert raw["axes"]["Cuisine"] == ["Indian", "Italian", "Mexican", "East Asian"]
    values = list(raw["axes"].values()) + [
        v for axes in raw["tag_axes"].values() for v in axes.values()
    ]
    assert not [v for group in values for v in group if re.search(r"One|Two", v)]


PARTS = ["run", "use", "config", "errors"]
TIERS = ["archive", "knowledge", "meals", "research"]


@pytest.mark.parametrize("part,tier", list(product(PARTS, TIERS)))
def test_readme_marks_every_help_passage(part, tier):
    text = Path("README.md").read_text()
    assert text.count(f"<!-- help:{part}:{tier} -->") == 1


def test_readme_help_markers_open_and_close_in_strict_alternation():
    text = Path("README.md").read_text()
    markers = re.findall(r"<!-- (help:\w+:\w+|/help) -->", text)
    assert len(markers) == 2 * len(PARTS) * len(TIERS)
    for opened, closed in zip(markers[::2], markers[1::2]):
        assert opened.startswith("help:") and closed == "/help"


def test_readme_help_passages_hold_no_anchor_links():
    text = Path("README.md").read_text()
    for body in re.findall(r"<!-- help:\w+:\w+ -->(.*?)<!-- /help -->", text, re.S):
        assert "](#" not in body


def test_the_destination_examples_name_targets_the_routes_example_routes_to():
    """A stranger copying every example must have each destination read the target route writes."""
    targets = {target for _tag, target in load_routes("config/routes.example.json").by_tag}
    assert load_recipes("config/meals.example.json").target in targets
    assert load_intel_config("config/research.example.json").target in targets
