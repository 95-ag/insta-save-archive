import json

import pytest

from insta_save.destinations.recipes.config import load_recipes


def _write(tmp_path, data):
    p = tmp_path / "recipes.json"
    p.write_text(json.dumps(data), encoding="utf-8")
    return p


def test_load_recipes_reads_target_families_and_axes(tmp_path):
    p = _write(
        tmp_path,
        {
            "target": "TargetDB",
            "families": {"FamilyOne": "first family"},
            "tag_axes": {"tag-a": {"Taste": ["Savory"]}},
        },
    )
    cfg = load_recipes(p)
    assert cfg.target == "TargetDB"
    assert cfg.families == {"FamilyOne": "first family"}
    assert cfg.tag_axes == {"tag-a": {"Taste": ["Savory"]}}


def test_axes_for_merges_every_matching_tag(tmp_path):
    cfg = load_recipes(
        _write(
            tmp_path,
            {
                "target": "T",
                "families": {},
                "tag_axes": {
                    "tag-a": {"Taste": ["Savory"]},
                    "tag-b": {"Taste": ["Spicy"], "Course": ["Meal"]},
                },
            },
        )
    )
    assert cfg.axes_for(["tag-a", "tag-b", "tag-z"]) == {
        "Taste": ["Savory", "Spicy"],
        "Course": ["Meal"],
    }


def test_axes_for_deduplicates_and_sorts(tmp_path):
    cfg = load_recipes(
        _write(
            tmp_path,
            {
                "target": "T",
                "families": {},
                "tag_axes": {"tag-a": {"Taste": ["Savory"]}, "tag-b": {"Taste": ["Savory"]}},
            },
        )
    )
    assert cfg.axes_for(["tag-a", "tag-b"]) == {"Taste": ["Savory"]}


def test_axes_for_returns_nothing_when_no_tag_matches(tmp_path):
    """No matching tag means no deterministic value - the model fills it or it stays empty."""
    cfg = load_recipes(
        _write(
            tmp_path,
            {
                "target": "T",
                "families": {},
                "tag_axes": {"tag-a": {"Taste": ["Savory"]}},
            },
        )
    )
    assert cfg.axes_for(["tag-z"]) == {}


def test_load_recipes_fails_loud_without_a_target(tmp_path):
    p = _write(tmp_path, {"families": {}, "tag_axes": {}})
    with pytest.raises(ValueError, match="target"):
        load_recipes(p)


def test_load_recipes_fails_loud_on_a_non_object_families_block(tmp_path):
    p = _write(tmp_path, {"target": "T", "families": ["FamilyOne"], "tag_axes": {}})
    with pytest.raises(ValueError, match="objects"):
        load_recipes(p)


def test_load_recipes_fails_loud_when_the_file_is_missing(tmp_path):
    """Unlike routes.json, an absent recipes.json is not 'disabled' - the stage cannot run
    without a target, so it must say so rather than write nowhere."""
    with pytest.raises(FileNotFoundError):
        load_recipes(tmp_path / "nope.json")


def test_the_example_config_loads():
    """Every config template must load through its own loader. config/routes.example.json
    drifted into an unloadable shape precisely because nothing asserted this."""
    cfg = load_recipes("config/recipes.example.json")
    assert cfg.target and cfg.families and cfg.tag_axes


def test_ingredient_aliases_load(tmp_path):
    """Curated by the user: lime juice is what you get from a lime, and Sonamasoori/Ponni are
    the default rice. Neither is inferable, so neither is guessed."""
    cfg = load_recipes(
        _write(
            tmp_path,
            {
                "target": "T",
                "families": {},
                "tag_axes": {},
                "ingredient_aliases": {"lime": "lime juice", "rice": "rice - sonamasoori"},
            },
        )
    )
    assert cfg.ingredient_aliases == {"lime": "lime juice", "rice": "rice - sonamasoori"}


def test_ingredient_aliases_default_to_empty(tmp_path):
    cfg = load_recipes(_write(tmp_path, {"target": "T", "families": {}, "tag_axes": {}}))
    assert cfg.ingredient_aliases == {}


def test_ingredient_ignore_loads(tmp_path):
    """`water` is 22 of 200 unmatched lines and will never be a grocery row — reporting it as
    unmatched is pure noise, so it is excluded rather than aliased."""
    cfg = load_recipes(
        _write(
            tmp_path,
            {"target": "T", "families": {}, "tag_axes": {}, "ingredient_ignore": ["water", "ice"]},
        )
    )
    assert cfg.ingredient_ignore == ["water", "ice"]


def test_ingredient_ignore_defaults_to_empty(tmp_path):
    cfg = load_recipes(_write(tmp_path, {"target": "T", "families": {}, "tag_axes": {}}))
    assert cfg.ingredient_ignore == []


def test_axes_effort_and_link_column_default_to_the_generic_row(tmp_path):
    cfg = load_recipes(_write(tmp_path, {"target": "T"}))
    assert cfg.axes == {"Cuisine": None}
    assert cfg.effort is None
    assert cfg.link_column == "Video Link"


def test_axes_effort_and_link_column_load(tmp_path):
    cfg = load_recipes(
        _write(
            tmp_path,
            {
                "target": "T",
                "axes": {"Mood": ["Calm", "Loud"], "Season": None},
                "effort": ["Fast", "Slow"],
                "link_column": "Source",
            },
        )
    )
    assert cfg.axes == {"Mood": ("Calm", "Loud"), "Season": None}
    assert cfg.effort == ("Fast", "Slow")
    assert cfg.link_column == "Source"


def test_an_empty_axes_object_means_no_axis_is_asked(tmp_path):
    assert load_recipes(_write(tmp_path, {"target": "T", "axes": {}})).axes == {}


@pytest.mark.parametrize(
    "extra, message",
    [
        ({"axes": ["Mood"]}, "'axes' must be an object"),
        ({"axes": {"Mood": []}}, "axes\\['Mood'\\] must be a non-empty list"),
        ({"axes": {"Mood": "Calm"}}, "axes\\['Mood'\\] must be a non-empty list"),
        ({"axes": {"Mood": [1]}}, "axes\\['Mood'\\] must be a non-empty list"),
        ({"axes": {"Effort": None}}, "clashes with a reply field"),
        ({"axes": {"Mood": None, "mood": None}}, "differ only in case"),
        ({"effort": "Quick"}, "'effort' must be a non-empty list"),
        ({"effort": []}, "'effort' must be a non-empty list"),
        ({"link_column": ""}, "'link_column' must be the name"),
        ({"link_column": 3}, "'link_column' must be the name"),
    ],
)
def test_a_malformed_axes_effort_or_link_column_names_the_file_and_key(tmp_path, extra, message):
    path = _write(tmp_path, {"target": "T", **extra})
    with pytest.raises(ValueError, match=message) as err:
        load_recipes(path)
    assert str(path) in str(err.value)


def test_the_example_config_documents_the_new_keys():
    cfg = load_recipes("config/recipes.example.json")
    assert cfg.axes and cfg.effort and cfg.link_column
