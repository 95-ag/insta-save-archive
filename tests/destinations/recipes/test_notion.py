import types

import pytest

from insta_save.destinations.recipes import notion as recipe_notion


class _Env:
    notion_token = "t"
    notion_database_id = "db"
    notion_knowledge_database_id = "kdb"


def _patch(monkeypatch, client):
    monkeypatch.setattr(recipe_notion, "validate_notion", lambda env: None)
    monkeypatch.setattr(recipe_notion, "_get_data_source_id", lambda c, db: f"ds-{db}")
    monkeypatch.setattr(recipe_notion, "Client", lambda auth=None: client)


def _grocery_client(monkeypatch, names):
    def _page(i, name):
        return {"id": f"g{i}", "properties": {"Name": {"title": [{"plain_text": name}]}}}

    class _DataSources:
        def query(self, ds, **kw):
            return {"results": [_page(i, n) for i, n in enumerate(names)], "has_more": False}

    class _Client:
        def __init__(self, auth=None):
            self.data_sources = _DataSources()

    monkeypatch.setattr(recipe_notion, "validate_notion", lambda env: None)
    monkeypatch.setattr(recipe_notion, "_get_data_source_id", lambda c, db: "ds")
    monkeypatch.setattr(recipe_notion, "Client", _Client)
    return types.SimpleNamespace(notion_token="t", notion_grocery_database_id="g")


def test_write_misrouted_sets_status_and_reason(monkeypatch):
    updates = []
    _patch(
        monkeypatch,
        types.SimpleNamespace(
            pages=types.SimpleNamespace(
                update=lambda page_id, properties: updates.append(properties)
            )
        ),
    )
    recipe_notion.write_misrouted(_Env(), "pg", "meal prep, not movement", "v")
    assert updates[0]["status"] == {"select": {"name": "Misrouted"}}
    assert (
        updates[0]["distribute_notes"]["rich_text"][0]["text"]["content"]
        == "meal prep, not movement"
    )


@pytest.mark.parametrize("reason", [None, ""])
def test_write_misrouted_omits_notes_without_a_reason(monkeypatch, reason):
    updates = []
    _patch(
        monkeypatch,
        types.SimpleNamespace(
            pages=types.SimpleNamespace(
                update=lambda page_id, properties: updates.append(properties)
            )
        ),
    )
    recipe_notion.write_misrouted(_Env(), "pg", reason, "v")
    assert "distribute_notes" not in updates[0]
    assert updates[0]["status"] == {"select": {"name": "Misrouted"}}
    assert updates[0]["distribute_version"]["rich_text"][0]["text"]["content"] == "v"


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("Spices - Rasam Powder", "rasam powder"),
        ("Canned - Black Beans", "black beans"),
        ("Flaxseed ", "flaxseed"),
        ("Heavy cream", "heavy cream"),
        ("Rice - Sushi", "sushi"),
    ],
)
def test_normalise_grocery_name_strips_the_family_prefix_and_case(raw, expected):
    assert recipe_notion.normalise_grocery_name(raw) == expected


def test_query_grocery_rows_keys_on_both_the_full_and_the_bare_name(monkeypatch):
    env = _grocery_client(monkeypatch, ["Spices - Rasam Powder"])
    out = recipe_notion.query_grocery_rows(env)
    assert out["spices - rasam powder"] == "g0"
    assert out["rasam powder"] == "g0"


def test_grocery_keys_strips_a_buy_extra_qualifier():
    """23 live rows are named `X + Extra` (the user's "buy extra" note). The bare name must
    still be a lookup key, or `2 tsp salt` never matches `Spice - Salt + Extra`."""
    keys = recipe_notion.grocery_keys("Spice - Salt + Extra")
    assert "salt" in keys
    assert "spice - salt + extra" in keys, "the full name stays addressable too"
    assert "spice - salt" in keys, "and so does the prefixed name without the note"


def test_grocery_keys_adds_a_singular_or_plural_variant():
    assert "onion" in recipe_notion.grocery_keys("Onions")
    assert "potato" in recipe_notion.grocery_keys("Potatoes")
    assert "strawberries" in recipe_notion.grocery_keys("Strawberry")


def test_grocery_keys_adds_an_ies_plural_for_a_name_ending_in_i():
    """A name ending in `i` pluralises both ways in the wild — `chilli` becomes `chillies` as
    often as `chillis` — and the recipe lines use the `-ies` spelling. Emitting only `+s` left 4
    correct `Green chilli` links looking like the matcher had never produced them."""
    keys = recipe_notion.grocery_keys("Green chilli")
    assert "green chillies" in keys
    assert "green chillis" in keys, "the other reading stays, since neither is predictable"


def test_grocery_keys_does_not_vary_a_very_short_name():
    """A 3-character stem would over-match: `oat` inside `oatmeal`, `ice` inside `ice cream`."""
    keys = recipe_notion.grocery_keys("Oat")
    assert keys == {"oat"}
    assert recipe_notion.grocery_keys("Ahi") == {"ahi"}, "the guard applies to an -i name too"


def test_grocery_keys_keeps_the_prefixed_and_bare_forms_distinct():
    keys = recipe_notion.grocery_keys("Rice - Sonamasoori")
    assert "rice - sonamasoori" in keys and "sonamasoori" in keys
    assert "rice" not in keys, "the family prefix alone is not this row's name"


def test_grocery_keys_fold_accents():
    """Recipe lines spell the same item `jalapeno`, `jalapenos`, `jalapeño`, `jalapeños`.
    Enumerating spellings in the alias list is how one gets missed — fold instead."""
    assert "jalapeno" in recipe_notion.grocery_keys("Jalapeños")
    assert "jalapenos" in recipe_notion.grocery_keys("Jalapeños")


def test_normalise_grocery_name_folds_accents():
    assert recipe_notion.normalise_grocery_name("3 Tbsp Chopped jalapeños") == "3 tbsp chopped jalapenos"
    assert recipe_notion.normalise_grocery_name("Crème Fraîche") == "creme fraiche"


def test_an_unprefixed_row_wins_a_contested_bare_name(monkeypatch):
    """'Pickle - Garlic' is a garlic pickle, not garlic. The row literally named 'Garlic' owns
    the bare key; linking an ingredient line to the pickle would be a wrong link, and a wrong
    link is worse than none."""
    env = _grocery_client(monkeypatch, ["Pickle - Garlic", "Garlic"])
    out = recipe_notion.query_grocery_rows(env)
    assert out["garlic"] == "g1"
    assert out["pickle - garlic"] == "g0"


def test_a_contested_bare_name_with_no_unprefixed_row_is_dropped(monkeypatch):
    """Neither claimant is 'the' item, so nothing matches and the ingredient is reported."""
    env = _grocery_client(monkeypatch, ["Spices - Basil", "Fresh - Basil"])
    out = recipe_notion.query_grocery_rows(env)
    assert "basil" not in out
    assert out["spices - basil"] == "g0" and out["fresh - basil"] == "g1"


def test_set_recipe_relation_writes_the_relation_found_by_target(monkeypatch):
    seen, updates = [], []
    monkeypatch.setattr(
        recipe_notion,
        "relation_property",
        lambda env, target, default: seen.append((target, default)) or "Dishes",
    )
    pages = types.SimpleNamespace(
        retrieve=lambda page_id: {"properties": {"Dishes": {"relation": [{"id": "old"}]}}},
        update=lambda page_id, properties: updates.append(properties),
    )
    env = types.SimpleNamespace(notion_token="t", notion_recipe_database_id="rdb")
    _patch(monkeypatch, types.SimpleNamespace(pages=pages))
    assert recipe_notion.set_recipe_relation(env, "pg", "r1") is True
    assert updates == [{"Dishes": {"relation": [{"id": "old"}, {"id": "r1"}]}}]
    assert seen == [("rdb", "Recipes")]
