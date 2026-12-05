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
    """A grocery row named `X + Extra` carries the user's "buy extra" note. The bare name must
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


# --- select_options / setup ---------------------------------------------------


def _opt(name, color="default"):
    return {"id": f"id-{name}", "name": name, "color": color}


def _multi(*names):
    return {"type": "multi_select", "multi_select": {"options": [_opt(n, "blue") for n in names]}}


def _select(*names):
    return {"type": "select", "select": {"options": [_opt(n, "red") for n in names]}}


def _relation(ds):
    return {"type": "relation", "relation": {"data_source_id": ds}}


class _Cfg:
    axes = {"Mood": ("Calm", "Loud")}
    effort = ("Quick", "Slow")
    link_column = "Source"


class _SetupEnv:
    notion_token = "t"
    notion_database_id = "archive"
    notion_recipe_database_id = "recipes"
    notion_grocery_database_id = "grocery"


class _SchemaClient:
    def __init__(self, schemas):
        self.schemas = schemas
        self.updates = []
        self.data_sources = types.SimpleNamespace(
            retrieve=lambda data_source_id: {"properties": self.schemas[data_source_id]},
            update=lambda data_source_id, properties: self.updates.append(
                (data_source_id, properties)
            ),
        )


def _setup_client(monkeypatch, *, recipes=None, archive=None):
    client = _SchemaClient(
        {
            "ds-archive": archive if archive is not None else {"title": {"type": "title"}},
            "ds-recipes": recipes if recipes is not None else {"Name": {"type": "title"}},
            "ds-grocery": {"Name": {"type": "title"}},
        }
    )
    _patch(monkeypatch, client)
    return client


def _complete_recipes():
    return {
        "Name": {"type": "title"},
        "Mood": _multi("Calm", "Loud"),
        "Effort": _select("Quick", "Slow"),
        "Source": {"type": "url"},
        "Ingredients": _relation("ds-grocery"),
    }


def test_select_options_reads_select_and_multi_select_in_column_order(monkeypatch):
    _setup_client(
        monkeypatch,
        recipes={"Mood": _multi("Calm", "Loud"), "Effort": _select("Slow", "Quick")},
    )
    assert recipe_notion.select_options(_SetupEnv(), ["Effort", "Mood"]) == {
        "Effort": ("Slow", "Quick"),
        "Mood": ("Calm", "Loud"),
    }


@pytest.mark.parametrize(
    "schema, message",
    [
        ({}, "no 'Mood' column"),
        ({"Mood": {"type": "url"}}, "'Mood' is a url property"),
        ({"Mood": _multi()}, "no options"),
    ],
)
def test_select_options_refuses_a_column_it_cannot_read_a_vocabulary_from(
    monkeypatch, schema, message
):
    _setup_client(monkeypatch, recipes=schema)
    with pytest.raises(RuntimeError, match=message):
        recipe_notion.select_options(_SetupEnv(), ["Mood"])


def test_a_complete_schema_plans_nothing_and_sends_no_write(monkeypatch):
    client = _setup_client(
        monkeypatch,
        recipes=_complete_recipes(),
        archive={"title": {"type": "title"}, "Recipes": _relation("ds-recipes")},
    )
    plan = recipe_notion.plan_setup(_SetupEnv(), _Cfg())
    assert plan == {
        "add_columns": {},
        "add_options": {},
        "add_recipes_relation": False,
        "add_ingredients": False,
    }
    recipe_notion.setup(_SetupEnv(), _Cfg())
    assert client.updates == []


def test_setup_on_an_empty_database_creates_columns_and_both_relations(monkeypatch):
    client = _setup_client(monkeypatch)
    recipe_notion.setup(_SetupEnv(), _Cfg())
    recipes_update = dict(client.updates)["ds-recipes"]
    assert recipes_update["Mood"]["multi_select"] == {
        "options": [{"name": "Calm"}, {"name": "Loud"}]
    }
    assert recipes_update["Effort"]["select"] == {
        "options": [{"name": "Quick"}, {"name": "Slow"}]
    }
    assert recipes_update["Source"]["url"] == {}
    assert recipes_update["Ingredients"]["relation"]["data_source_id"] == "ds-grocery"
    archive_update = dict(client.updates)["ds-archive"]
    assert archive_update["Recipes"]["relation"]["data_source_id"] == "ds-recipes"
    assert archive_update["Recipes"]["relation"]["type"] == "dual_property"
    for update in (recipes_update, archive_update):
        for name, spec in update.items():
            assert 0 < len(spec["description"]) <= 280, name
    assert recipes_update["Effort"]["description"] == recipe_notion.RECIPE_DESCRIPTIONS["Effort"]
    assert "Mood" in recipes_update["Mood"]["description"]


def test_describe_recipe_column_falls_back_to_a_text_built_from_the_name():
    assert recipe_notion.describe_recipe_column("Effort") == (
        recipe_notion.RECIPE_DESCRIPTIONS["Effort"]
    )
    text = recipe_notion.describe_recipe_column("Spice level")
    assert "Spice level" in text and 0 < len(text) <= 280
    assert all(0 < len(t) <= 280 for t in recipe_notion.RECIPE_DESCRIPTIONS.values())


def test_adding_options_to_an_existing_column_sends_no_description(monkeypatch):
    recipes = _complete_recipes()
    recipes["Mood"] = _multi("Calm")
    client = _setup_client(
        monkeypatch,
        recipes=recipes,
        archive={"title": {"type": "title"}, "Recipes": _relation("ds-recipes")},
    )
    recipe_notion.setup(_SetupEnv(), _Cfg())
    [(_, update)] = client.updates
    assert list(update) == ["Mood"] and "description" not in update["Mood"]


def test_setup_creates_no_ingredients_relation_without_a_grocery_database(monkeypatch):
    client = _setup_client(monkeypatch)

    class _NoGrocery(_SetupEnv):
        notion_grocery_database_id = ""

    recipe_notion.setup(_NoGrocery(), _Cfg())
    assert "Ingredients" not in dict(client.updates)["ds-recipes"]


def test_a_null_axis_is_created_with_no_options(monkeypatch):
    client = _setup_client(monkeypatch)

    class _Live(_Cfg):
        axes = {"Mood": None}
        effort = None

    recipe_notion.setup(_SetupEnv(), _Live())
    assert dict(client.updates)["ds-recipes"]["Mood"]["multi_select"] == {"options": []}
    assert "Effort" not in dict(client.updates)["ds-recipes"]


def test_adding_options_resends_the_existing_ones_exactly_as_read(monkeypatch):
    recipes = _complete_recipes()
    recipes["Mood"] = _multi("Calm")
    client = _setup_client(
        monkeypatch,
        recipes=recipes,
        archive={"title": {"type": "title"}, "Recipes": _relation("ds-recipes")},
    )
    recipe_notion.setup(_SetupEnv(), _Cfg())
    assert client.updates == [
        (
            "ds-recipes",
            {
                "Mood": {
                    "multi_select": {
                        "options": [
                            {"id": "id-Calm", "name": "Calm", "color": "blue"},
                            {"name": "Loud"},
                        ]
                    }
                }
            },
        )
    ]


@pytest.mark.parametrize(
    "column, bad",
    [("Mood", _select("Calm")), ("Effort", _multi("Quick")), ("Source", {"type": "rich_text"})],
)
def test_setup_refuses_a_same_named_property_of_another_type(monkeypatch, column, bad):
    recipes = _complete_recipes()
    recipes[column] = bad
    client = _setup_client(monkeypatch, recipes=recipes)
    with pytest.raises(RuntimeError, match=f"'{column}' is a {bad['type']} property"):
        recipe_notion.setup(_SetupEnv(), _Cfg())
    assert client.updates == []


def test_setup_refuses_an_archive_property_named_recipes_that_points_elsewhere(monkeypatch):
    client = _setup_client(
        monkeypatch,
        recipes=_complete_recipes(),
        archive={"title": {"type": "title"}, "Recipes": _relation("ds-other")},
    )
    with pytest.raises(RuntimeError, match="'Recipes' that does not point at the recipe database"):
        recipe_notion.setup(_SetupEnv(), _Cfg())
    assert client.updates == []


def test_setup_refuses_an_ingredients_property_that_points_elsewhere(monkeypatch):
    recipes = _complete_recipes()
    recipes["Ingredients"] = _relation("ds-other")
    client = _setup_client(
        monkeypatch,
        recipes=recipes,
        archive={"title": {"type": "title"}, "Recipes": _relation("ds-recipes")},
    )
    with pytest.raises(RuntimeError, match="'Ingredients' that does not point at the grocery"):
        recipe_notion.setup(_SetupEnv(), _Cfg())
    assert client.updates == []


def test_an_existing_recipes_relation_under_another_name_is_not_added_again(monkeypatch):
    client = _setup_client(
        monkeypatch,
        recipes=_complete_recipes(),
        archive={"title": {"type": "title"}, "Dishes": _relation("ds-recipes")},
    )
    recipe_notion.setup(_SetupEnv(), _Cfg())
    assert client.updates == []


def test_query_recipe_rows_reads_the_configured_link_column(monkeypatch):
    page = {
        "id": "p",
        "properties": {
            "Name": {"title": [{"plain_text": "Dish"}]},
            "Source": {"url": "https://ig/x"},
        },
    }
    client = types.SimpleNamespace(
        data_sources=types.SimpleNamespace(
            query=lambda ds, **kw: {"results": [page], "has_more": False}
        )
    )
    _patch(monkeypatch, client)
    env = types.SimpleNamespace(notion_token="t", notion_recipe_database_id="recipes")
    assert recipe_notion.query_recipe_rows(env, "Source")[0]["video_link"] == "https://ig/x"
