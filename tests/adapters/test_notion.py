import types

import pytest
from insta_save.adapters import notion


def test_notion_truncate_counts_utf16_units():
    # 'a' + emoji (2 units) — limit 2 keeps only 'a'
    assert notion._notion_truncate("a\U0001F600b", limit=2) == "a"


def test_rich_text_chunked_splits_long_text():
    text = "x" * 4500
    chunks = notion._rich_text_chunked(text)["rich_text"]
    assert len(chunks) == 3 and sum(len(c["text"]["content"]) for c in chunks) == 4500


def test_raw_extraction_merge_preserves_other_versions():
    existing = {"v1.0-base": {"transcript": "old"}}
    merged = notion._merge_raw(existing, "v2.0-base-tuned",
                               {"transcript": "new", "ocr_text": None,
                                "carousel_slides": None, "last_processed_at": "t"})
    assert merged["v1.0-base"] == {"transcript": "old"}
    assert merged["v2.0-base-tuned"]["transcript"] == "new"


def test_ocr_text_synth_from_slides():
    slides = [{"slide": 1, "text": "A"}, {"slide": 2, "text": None}, {"slide": 3, "text": "C"}]
    assert notion._synth_ocr_text(slides) == "[Slide 1]\nA\n\n[Slide 3]\nC"


def test_schema_property_additions_only_missing():
    existing = {"tags": {}, "title": {}}  # tags already present
    add = notion._schema_property_additions(existing)
    assert "tags" not in add
    assert add["route_target"] == {"select": {}}
    assert add["extract_version"] == {"rich_text": {}}
    assert add["enrich_version"] == {"rich_text": {}}


def test_status_option_additions_appends_missing_keeping_existing():
    existing = ["Imported", "Queued", "Extracted", "Summarized", "Failed"]
    opts = notion._status_option_additions(existing)
    names = [o["name"] for o in opts]
    assert "Tagged" in names and "Routed" in names
    # existing options preserved (Notion replaces the full option list on update)
    assert {"Imported", "Queued", "Extracted", "Summarized", "Failed"} <= set(names)


def test_status_option_additions_noop_when_all_present():
    existing = ["Imported", "Queued", "Extracted", "Tagged", "Routed", "Distributed", "Misrouted", "Failed"]
    assert notion._status_option_additions(existing) is None


from insta_save.adapters.notion import _build_ingest_properties, _url


def test_ingest_props_title_uses_handle_and_shortcode():
    props = _build_ingest_properties({
        "source_id": "ABC", "author": "natgeo", "ig_link": "https://x/reel/ABC/",
        "type": "Reel", "caption": "hi", "posted_date": "2026-01-01",
        "collections": ["Dev"]})
    assert props["title"]["title"][0]["text"]["content"] == "natgeo — ABC"
    assert props["status"]["select"]["name"] == "Imported"
    assert props["author"]["rich_text"][0]["text"]["content"] == "natgeo"
    assert props["collection"]["multi_select"] == [{"name": "Dev"}]


def test_ingest_props_omit_nulls_and_title_falls_back_to_shortcode():
    props = _build_ingest_properties({"source_id": "ABC", "author": None})
    assert props["title"]["title"][0]["text"]["content"] == "ABC"
    assert "author" not in props and "caption" not in props


def test_url_builder():
    assert _url("https://x/")["url"] == "https://x/"


def test_row_includes_author():
    page = {"id": "p1", "properties": {
        "source_id": {"rich_text": [{"text": {"content": "abc"}}]},
        "author": {"rich_text": [{"text": {"content": "playconveyor"}}]},
        "collection": {"multi_select": [{"name": "Ceramics"}]},
    }}
    row = notion._row(page)
    assert row["author"] == "playconveyor"
    assert row["collections"] == ["Ceramics"]


def test_row_author_none_when_absent():
    page = {"id": "p2", "properties": {}}
    assert notion._row(page)["author"] is None


def test_get_data_source_id_wraps_api_error(monkeypatch):
    """A Notion auth/db error surfaces as an actionable RuntimeError, not a raw APIResponseError."""
    from insta_save.adapters import notion

    # Construct a minimal APIResponseError using the real class so the guard's except catches it
    import httpx
    raw_resp = httpx.Response(401, content=b'{"code":"unauthorized","message":"unauthorized"}')
    api_err = notion.APIResponseError(
        code="unauthorized",
        status=401,
        message="unauthorized",
        headers=raw_resp.headers,
        raw_body_text="unauthorized",
    )

    class _DBs:
        @staticmethod
        def retrieve(database_id):
            raise api_err

    class _Client:
        databases = _DBs()

    with pytest.raises(RuntimeError, match="NOTION_TOKEN"):
        notion._get_data_source_id(_Client(), "db-123")


def test_get_data_source_id_wraps_missing_data_sources(monkeypatch):
    """A database with no data_sources entry surfaces as a RuntimeError, not an IndexError."""
    from insta_save.adapters import notion

    class _DBs:
        @staticmethod
        def retrieve(database_id):
            return {"data_sources": []}  # empty list -> IndexError on [0]

    class _Client:
        databases = _DBs()

    with pytest.raises(RuntimeError, match="data_sources"):
        notion._get_data_source_id(_Client(), "db-456")


def test_write_deterministic_builds_minimal_props(monkeypatch):
    captured = {}

    class _Pages:
        def update(self, page_id, properties):
            captured["page_id"] = page_id
            captured["props"] = properties

    class _Client:
        def __init__(self, auth):
            self.pages = _Pages()

    monkeypatch.setattr(notion, "Client", _Client)
    monkeypatch.setattr(notion, "validate_notion", lambda env: None)

    env = type("E", (), {"notion_token": "t"})()
    notion.write_deterministic(env, "pg", "Ceramics — some.creator", ["ceramics"], "deterministic-v2.0")

    props = captured["props"]
    assert captured["page_id"] == "pg"
    assert props["status"]["select"]["name"] == "Tagged"
    assert props["title"]["title"][0]["text"]["content"] == "Ceramics — some.creator"
    assert props["tags"]["multi_select"] == [{"name": "ceramics"}]
    assert props["enrich_version"]["rich_text"][0]["text"]["content"] == "deterministic-v2.0"
    # no summary/externals written
    assert "summary" not in props and "externals" not in props


def test_write_deterministic_omits_empty_tags(monkeypatch):
    captured = {}
    monkeypatch.setattr(notion, "Client",
                        lambda auth: type("C", (), {"pages": type("P", (), {
                            "update": lambda self, page_id, properties: captured.update(properties=properties)})()})())
    monkeypatch.setattr(notion, "validate_notion", lambda env: None)
    notion.write_deterministic(type("E", (), {"notion_token": "t"})(), "pg", "T", [], "v")
    assert "tags" not in captured["properties"]


def test_slide_images_from_raw_resolves_paths():
    import os
    raw = {"v2.0-base-tuned": {"carousel_slides": [
        {"slide": 1, "text": "A", "ocr_confidence": 0.9, "image": "slides/ab/slide1.jpg"},
        {"slide": 2, "text": None, "ocr_confidence": None, "image": "slides/ab/slide2.jpg"},
        {"slide": 3, "text": "C", "ocr_confidence": 0.8, "image": None},
    ]}}
    out = notion._slide_images_from_raw(raw, data_dir="tmp", extract_version="v2.0-base-tuned")
    assert out == [os.path.abspath(os.path.join("tmp", "slides/ab/slide1.jpg")),
                   os.path.abspath(os.path.join("tmp", "slides/ab/slide2.jpg"))]


def test_slide_images_resolve_against_data_dir():
    import os

    raw = {"v": {"carousel_slides": [{"slide": 1, "image": "slides/X/slide1.jpg"}]}}
    out = notion._slide_images_from_raw(raw, data_dir="/d", extract_version="v")
    assert out == [os.path.abspath("/d/slides/X/slide1.jpg")]


def test_slide_images_from_raw_empty_when_no_slides():
    assert notion._slide_images_from_raw({"v": {"transcript": "x"}}, "tmp", "v") == []


def test_write_route_sets_routed_status_and_route_target(monkeypatch):
    captured = {}

    class _Pages:
        def update(self, page_id, properties):
            captured["page_id"] = page_id
            captured["props"] = properties

    class _Client:
        def __init__(self, auth):
            self.pages = _Pages()

    monkeypatch.setattr(notion, "Client", _Client)
    monkeypatch.setattr(notion, "validate_notion", lambda env: None)

    env = type("E", (), {"notion_token": "t"})()
    notion.write_route(env, "pg42", "ToolsDB")

    props = captured["props"]
    assert captured["page_id"] == "pg42"
    assert props["status"]["select"]["name"] == "Routed"
    assert props["route_target"]["select"]["name"] == "ToolsDB"
    # write_route must NOT touch title/summary/externals/tags
    assert "title" not in props and "summary" not in props
    assert "tags" not in props and "externals" not in props


def test_row_includes_tags():
    page = {"id": "p3", "properties": {
        "source_id": {"rich_text": [{"text": {"content": "abc"}}]},
        "tags": {"multi_select": [{"name": "clothing"}, {"name": "inspo"}]},
        "collection": {"multi_select": []},
    }}
    row = notion._row(page)
    assert row["tags"] == ["clothing", "inspo"]


def test_row_tags_defaults_to_empty_list():
    page = {"id": "p4", "properties": {}}
    assert notion._row(page)["tags"] == []


def test_row_includes_route_target():
    page = {"id": "p5", "properties": {
        "route_target": {"select": {"name": "ToolsDB"}},
    }}
    assert notion._row(page)["route_target"] == "ToolsDB"


def test_row_route_target_none_when_absent():
    page = {"id": "p6", "properties": {}}
    assert notion._row(page)["route_target"] is None


def test_requeue_for_retag_sets_extracted_and_clears_route(monkeypatch):
    captured = {}

    class _Pages:
        def update(self, page_id, properties):
            captured["page_id"] = page_id
            captured["props"] = properties

    class _Client:
        def __init__(self, auth):
            self.pages = _Pages()

    monkeypatch.setattr(notion, "Client", _Client)
    monkeypatch.setattr(notion, "validate_notion", lambda env: None)
    notion.requeue_for_retag(type("E", (), {"notion_token": "t"})(), "pg7")
    assert captured == {
        "page_id": "pg7",
        "props": {"status": {"select": {"name": "Extracted"}}, "route_target": {"select": None}},
    }


def test_write_unroute_sets_tagged_status_and_clears_route_target(monkeypatch):
    captured = {}

    class _Pages:
        def update(self, page_id, properties):
            captured["page_id"] = page_id
            captured["props"] = properties

    class _Client:
        def __init__(self, auth):
            self.pages = _Pages()

    monkeypatch.setattr(notion, "Client", _Client)
    monkeypatch.setattr(notion, "validate_notion", lambda env: None)

    env = type("E", (), {"notion_token": "t"})()
    notion.write_unroute(env, "pg42")

    props = captured["props"]
    assert captured["page_id"] == "pg42"
    assert props["status"]["select"]["name"] == "Tagged"
    assert props["route_target"] == {"select": None}
    # write_unroute must NOT touch title/summary/tags/distribute fields
    assert "title" not in props and "tags" not in props
    assert "distribute_notes" not in props and "distribute_version" not in props


def test_get_item_status_reads_live_status(monkeypatch):
    class _Pages:
        def retrieve(self, page_id):
            return {"properties": {"status": {"select": {"name": "Distributed"}}}}

    class _Client:
        def __init__(self, auth):
            self.pages = _Pages()

    monkeypatch.setattr(notion, "Client", _Client)
    monkeypatch.setattr(notion, "validate_notion", lambda env: None)

    env = type("E", (), {"notion_token": "t"})()
    assert notion.get_item_status(env, "pg42") == "Distributed"


def test_get_item_status_none_when_status_missing(monkeypatch):
    class _Pages:
        def retrieve(self, page_id):
            return {"properties": {}}

    class _Client:
        def __init__(self, auth):
            self.pages = _Pages()

    monkeypatch.setattr(notion, "Client", _Client)
    monkeypatch.setattr(notion, "validate_notion", lambda env: None)

    env = type("E", (), {"notion_token": "t"})()
    assert notion.get_item_status(env, "pg42") is None


def test_requeue_sets_status_and_clears_failure_notes(monkeypatch):
    captured = {}

    class _Pages:
        def update(self, page_id, properties):
            captured["page_id"] = page_id
            captured["props"] = properties

    class _Client:
        def __init__(self, auth):
            self.pages = _Pages()

    monkeypatch.setattr(notion, "Client", _Client)
    monkeypatch.setattr(notion, "validate_notion", lambda env: None)

    env = type("E", (), {"notion_token": "t"})()
    notion.requeue(env, "pg-fail-1", "Queued")

    props = captured["props"]
    assert captured["page_id"] == "pg-fail-1"
    assert props["status"]["select"]["name"] == "Queued"
    # failure_notes must be cleared: empty rich_text array (not a block with empty content)
    assert props["failure_notes"] == {"rich_text": []}


def test_requeue_to_extracted(monkeypatch):
    captured = {}
    monkeypatch.setattr(notion, "Client",
                        lambda auth: type("C", (), {"pages": type("P", (), {
                            "update": lambda self, page_id, properties: captured.update(
                                page_id=page_id, props=properties)})()})())
    monkeypatch.setattr(notion, "validate_notion", lambda env: None)

    notion.requeue(type("E", (), {"notion_token": "t"})(), "pg-2", "Extracted")
    assert captured["props"]["status"]["select"]["name"] == "Extracted"
    assert captured["props"]["failure_notes"] == {"rich_text": []}


def test_query_all_pages_paginates_and_returns_all(monkeypatch):
    """query_all_pages follows the cursor across two pages and returns every page dict."""
    page_a = {"id": "p1", "properties": {"source_id": {"rich_text": [{"text": {"content": "abc"}}]}}}
    page_b = {"id": "p2", "properties": {"source_id": {"rich_text": [{"text": {"content": "def"}}]}}}

    call_log = []

    class _DataSources:
        def query(self, data_source_id, **kwargs):
            call_log.append(kwargs.get("start_cursor"))
            if not kwargs.get("start_cursor"):
                return {"results": [page_a], "has_more": True, "next_cursor": "cursor-1"}
            return {"results": [page_b], "has_more": False, "next_cursor": None}

    class _Databases:
        def retrieve(self, database_id):
            return {"data_sources": [{"id": "ds-test"}]}

    class _Client:
        def __init__(self, auth):
            self.data_sources = _DataSources()
            self.databases = _Databases()

    monkeypatch.setattr(notion, "Client", _Client)
    monkeypatch.setattr(notion, "validate_notion", lambda env: None)

    env = type("E", (), {"notion_token": "t", "notion_database_id": "db-1"})()
    result = notion.query_all_pages(env)

    # followed the cursor
    assert call_log == [None, "cursor-1"]
    # returned both pages with expected shape
    assert len(result) == 2
    assert result[0]["page_id"] == "p1"
    assert result[1]["page_id"] == "p2"
    # raw properties preserved
    assert "properties" in result[0]
    assert "properties" in result[1]


def test_schema_property_additions_includes_primary_topic():
    add = notion._schema_property_additions({"tags": {}})
    assert add["primary_topic"] == {"select": {}}


def test_schema_additions_include_distribute_properties():
    add = notion._schema_property_additions({"tags": {}})
    assert add["distribute_notes"] == {"rich_text": {}}
    assert add["distribute_version"] == {"rich_text": {}}


def test_status_additions_include_distributed_and_misrouted():
    existing = ["Imported", "Queued", "Extracted", "Tagged", "Routed", "Failed"]
    names = [o["name"] for o in notion._status_option_additions(existing)]
    assert "Distributed" in names and "Misrouted" in names
    assert set(existing) <= set(names)


def test_row_includes_primary_topic():
    page = {"id": "p7", "properties": {
        "primary_topic": {"select": {"name": "ui-ux"}},
    }}
    assert notion._row(page)["primary_topic"] == "ui-ux"


def test_row_primary_topic_none_when_absent():
    page = {"id": "p8", "properties": {}}
    assert notion._row(page)["primary_topic"] is None


class _SchemaEnv:
    notion_token = "t"
    notion_database_id = "db"

    def __init__(self, recipe_db=""):
        self.notion_recipe_database_id = recipe_db


def _schema_client(monkeypatch, *, properties, status_options, sent):
    class _DataSources:
        def retrieve(self, data_source_id=None, **kw):
            props = dict(properties)
            props["status"] = {"select": {"options": [{"name": n} for n in status_options]}}
            return {"properties": props}

        def update(self, data_source_id=None, properties=None, **kw):
            sent["properties"] = properties

    class _Client:
        def __init__(self, auth=None):
            self.data_sources = _DataSources()

    monkeypatch.setattr(notion, "validate_notion", lambda env: None)
    monkeypatch.setattr(notion, "_get_data_source_id", lambda c, db: f"ds-{db}")
    monkeypatch.setattr(notion, "Client", _Client)


def test_recipe_relation_spec_is_a_dual_property_to_the_recipe_data_source():
    spec = notion._recipe_relation_spec("ds-1")
    assert spec["relation"]["data_source_id"] == "ds-1"
    assert spec["relation"]["type"] == "dual_property"
    assert spec["relation"]["dual_property"] == {}


def test_ensure_schema_adds_the_recipes_relation_when_the_db_is_configured(monkeypatch):
    """Adding a property to the code is not enough - it must be created on the live DB.
    enrich shipped without this once and every batch failed (lessons.md)."""
    sent = {}
    _schema_client(monkeypatch, properties={}, status_options=[], sent=sent)
    notion.ensure_schema(_SchemaEnv(recipe_db="rdb"))
    assert sent["properties"]["Recipes"]["relation"]["data_source_id"] == "ds-rdb"


def test_ensure_schema_skips_the_relation_when_no_recipe_db_is_set(monkeypatch):
    sent = {}
    _schema_client(monkeypatch, properties={}, status_options=[], sent=sent)
    notion.ensure_schema(_SchemaEnv(recipe_db=""))
    assert "Recipes" not in sent["properties"]


def test_ensure_schema_does_not_re_add_an_existing_relation(monkeypatch):
    sent = {}
    current = {k: {} for k in notion._V2_PROPERTIES}
    current["Recipes"] = {"type": "relation", "relation": {}}
    _schema_client(
        monkeypatch,
        properties=current,
        status_options=list(notion._V2_STATUS_OPTIONS),
        sent=sent,
    )
    notion.ensure_schema(_SchemaEnv(recipe_db="rdb"))
    assert sent == {}, "schema was already current; nothing should be sent"


def test_distribute_row_exposes_the_recipes_relation():
    page = {
        "id": "p1",
        "properties": {
            "title": {"title": []},
            "source_id": {"rich_text": []},
            "summary": {"rich_text": []},
            "tags": {"multi_select": []},
            "ig_link": {"url": None},
            "Knowledge Base": {"relation": []},
            "Recipes": {"relation": [{"id": "r1"}, {"id": "r2"}]},
        },
    }
    assert notion._distribute_row(page)["recipes"] == ["r1", "r2"]


def test_distribute_row_recipes_is_empty_when_the_property_is_absent():
    """Items predate the relation; a missing property must read as no links, not crash."""
    page = {
        "id": "p1",
        "properties": {
            "title": {"title": []},
            "source_id": {"rich_text": []},
            "summary": {"rich_text": []},
            "tags": {"multi_select": []},
            "ig_link": {"url": None},
            "Knowledge Base": {"relation": []},
        },
    }
    assert notion._distribute_row(page)["recipes"] == []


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
    assert notion.normalise_grocery_name(raw) == expected


def _grocery_client(monkeypatch, names):
    def _page(i, name):
        return {"id": f"g{i}", "properties": {"Name": {"title": [{"plain_text": name}]}}}

    class _DataSources:
        def query(self, ds, **kw):
            return {"results": [_page(i, n) for i, n in enumerate(names)], "has_more": False}

    class _Client:
        def __init__(self, auth=None):
            self.data_sources = _DataSources()

    monkeypatch.setattr(notion, "validate_notion", lambda env: None)
    monkeypatch.setattr(notion, "_get_data_source_id", lambda c, db: "ds")
    monkeypatch.setattr(notion, "Client", _Client)
    return types.SimpleNamespace(notion_token="t", notion_grocery_database_id="g")


def test_query_grocery_rows_keys_on_both_the_full_and_the_bare_name(monkeypatch):
    env = _grocery_client(monkeypatch, ["Spices - Rasam Powder"])
    out = notion.query_grocery_rows(env)
    assert out["spices - rasam powder"] == "g0"
    assert out["rasam powder"] == "g0"


def test_an_unprefixed_row_wins_a_contested_bare_name(monkeypatch):
    """'Pickle - Garlic' is a garlic pickle, not garlic. The row literally named 'Garlic' owns
    the bare key; linking an ingredient line to the pickle would be a wrong link, and a wrong
    link is worse than none."""
    env = _grocery_client(monkeypatch, ["Pickle - Garlic", "Garlic"])
    out = notion.query_grocery_rows(env)
    assert out["garlic"] == "g1"
    assert out["pickle - garlic"] == "g0"


def test_a_contested_bare_name_with_no_unprefixed_row_is_dropped(monkeypatch):
    """Neither claimant is 'the' item, so nothing matches and the ingredient is reported."""
    env = _grocery_client(monkeypatch, ["Spices - Basil", "Fresh - Basil"])
    out = notion.query_grocery_rows(env)
    assert "basil" not in out
    assert out["spices - basil"] == "g0" and out["fresh - basil"] == "g1"


def test_grocery_keys_strips_a_buy_extra_qualifier():
    """23 live rows are named `X + Extra` (the user's "buy extra" note). The bare name must
    still be a lookup key, or `2 tsp salt` never matches `Spice - Salt + Extra`."""
    keys = notion.grocery_keys("Spice - Salt + Extra")
    assert "salt" in keys
    assert "spice - salt + extra" in keys, "the full name stays addressable too"
    assert "spice - salt" in keys, "and so does the prefixed name without the note"


def test_grocery_keys_adds_a_singular_or_plural_variant():
    assert "onion" in notion.grocery_keys("Onions")
    assert "potato" in notion.grocery_keys("Potatoes")
    assert "strawberries" in notion.grocery_keys("Strawberry")


def test_grocery_keys_adds_an_ies_plural_for_a_name_ending_in_i():
    """A name ending in `i` pluralises both ways in the wild — `chilli` becomes `chillies` as
    often as `chillis` — and the recipe lines use the `-ies` spelling. Emitting only `+s` left 4
    correct `Green chilli` links looking like the matcher had never produced them."""
    keys = notion.grocery_keys("Green chilli")
    assert "green chillies" in keys
    assert "green chillis" in keys, "the other reading stays, since neither is predictable"


def test_grocery_keys_does_not_vary_a_very_short_name():
    """A 3-character stem would over-match: `oat` inside `oatmeal`, `ice` inside `ice cream`."""
    keys = notion.grocery_keys("Oat")
    assert keys == {"oat"}
    assert notion.grocery_keys("Ahi") == {"ahi"}, "the guard applies to an -i name too"


def test_grocery_keys_keeps_the_prefixed_and_bare_forms_distinct():
    keys = notion.grocery_keys("Rice - Sonamasoori")
    assert "rice - sonamasoori" in keys and "sonamasoori" in keys
    assert "rice" not in keys, "the family prefix alone is not this row's name"


def test_grocery_keys_fold_accents():
    """Recipe lines spell the same item `jalapeno`, `jalapenos`, `jalapeño`, `jalapeños`.
    Enumerating spellings in the alias list is how one gets missed — fold instead."""
    assert "jalapeno" in notion.grocery_keys("Jalapeños")
    assert "jalapenos" in notion.grocery_keys("Jalapeños")


def test_normalise_grocery_name_folds_accents():
    assert notion.normalise_grocery_name("3 Tbsp Chopped jalapeños") == "3 tbsp chopped jalapenos"
    assert notion.normalise_grocery_name("Crème Fraîche") == "creme fraiche"


def test_row_carries_title_summary_and_knowledge_base():
    page = {"id": "p1", "properties": {
        "title": {"type": "title", "title": [{"plain_text": "A title"}]},
        "summary": {"rich_text": [{"plain_text": "a"}, {"plain_text": "b"}]},
        "Knowledge Base": {"relation": [{"id": "k1"}, {"id": "k2"}]},
    }}
    row = notion._row(page)
    assert (row["title"], row["summary"], row["knowledge_base"]) == ("A title", "ab", ["k1", "k2"])


def test_row_title_summary_none_and_knowledge_base_empty_when_absent():
    row = notion._row({"id": "p2", "properties": {"summary": {"rich_text": []}}})
    assert (row["title"], row["summary"], row["knowledge_base"]) == (None, None, [])


def _knowledge_page(pid, name, **props):
    page = {"id": pid, "properties": {"Name": {"type": "title", "title": [{"plain_text": name}]}}}
    for key, text in props.items():
        page["properties"][key] = {"rich_text": [{"plain_text": text[:2]}, {"plain_text": text[2:]}]}
    return page


def test_query_knowledge_boundaries_reads_all_three_properties_across_pages(monkeypatch):
    first = [_knowledge_page(
        "p1", "Page A", **{"Boundary": "test", "Boundary owns": "owns", "Boundary redirects": "to B"})]
    responses = iter([
        {"results": first, "has_more": True, "next_cursor": "c1"},
        {"results": [_knowledge_page("p2", "Page B")], "has_more": False},
    ])
    cursors = []

    def query(ds, **kw):
        cursors.append(kw.get("start_cursor"))
        return next(responses)

    env = types.SimpleNamespace(
        notion_token="t", notion_database_id="db", notion_knowledge_database_id="kdb")
    monkeypatch.setattr(notion, "validate_notion", lambda e: None)
    monkeypatch.setattr(notion, "_get_data_source_id", lambda c, db: f"ds-{db}")
    client = types.SimpleNamespace(data_sources=types.SimpleNamespace(query=query))
    monkeypatch.setattr(notion, "Client", lambda auth=None: client)
    pages = notion.query_knowledge_boundaries(env)
    assert cursors == [None, "c1"]
    assert pages[0] == notion.PageBoundary("p1", "Page A", "test", "owns", "to B")
    assert pages[1] == notion.PageBoundary("p2", "Page B", None, None, None)
