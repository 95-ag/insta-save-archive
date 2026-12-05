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
    assert "rich_text" in add["extract_version"]
    assert "rich_text" in add["enrich_version"]


def test_status_option_additions_appends_missing_keeping_existing():
    existing = ["Imported", "Queued", "Extracted", "Summarized", "Failed"]
    opts = notion._status_option_additions(existing)
    names = [o["name"] for o in opts]
    assert "Tagged" in names and "Routed" not in names
    # existing options preserved (Notion replaces the full option list on update)
    assert {"Imported", "Queued", "Extracted", "Summarized", "Failed"} <= set(names)


def test_status_option_additions_noop_when_all_present():
    existing = ["Imported", "Queued", "Extracted", "Tagged", "Routed", "Failed"]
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


@pytest.fixture(autouse=True)
def _fresh_schema_cache():
    notion._archive_has_property.cache_clear()


def _requeue(monkeypatch, schema_properties):
    captured = {}

    class _Pages:
        def update(self, page_id, properties):
            captured["page_id"] = page_id
            captured["props"] = properties

    class _DataSources:
        def retrieve(self, data_source_id=None, **kw):
            return {"properties": schema_properties}

    class _Client:
        def __init__(self, auth):
            self.pages = _Pages()
            self.data_sources = _DataSources()

    monkeypatch.setattr(notion, "Client", _Client)
    monkeypatch.setattr(notion, "validate_notion", lambda env: None)
    monkeypatch.setattr(notion, "_get_data_source_id", lambda c, db: "ds")
    env = type("E", (), {"notion_token": "t", "notion_database_id": "db"})()
    notion.requeue_for_retag(env, "pg7")
    return captured


def test_requeue_for_retag_sets_extracted_and_clears_route(monkeypatch):
    captured = _requeue(monkeypatch, {"route_target": {}})
    assert captured == {
        "page_id": "pg7",
        "props": {"status": {"select": {"name": "Extracted"}}, "route_target": {"select": None}},
    }


def test_requeue_for_retag_leaves_route_target_alone_on_a_tier_one_archive(monkeypatch):
    captured = _requeue(monkeypatch, {"tags": {}})
    assert captured["props"] == {"status": {"select": {"name": "Extracted"}}}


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
    assert "select" in add["primary_topic"]


def test_schema_additions_hold_tier_one_properties_only():
    add = notion._schema_property_additions({})
    assert set(add) == {
        "source_id", "collection", "ig_link", "author", "type", "caption", "posted_date",
        "summary", "externals", "tags", "primary_topic", "extract_version", "enrich_version",
        "raw_extraction", "last_processed_at", "transcript", "ocr_text", "failure_notes",
    }
    assert not {"route_target", "title", "status"} & set(add)


def test_status_additions_hold_tier_one_options_only():
    names = [o["name"] for o in notion._status_option_additions(["Imported", "Weird"])]
    assert names == ["Imported", "Weird", "Queued", "Extracted", "Tagged", "Failed"]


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


def test_ensure_schema_on_an_empty_archive_adds_no_routing_or_relation_properties(monkeypatch):
    sent = {}
    _schema_client(monkeypatch, properties={}, status_options=[], sent=sent)
    notion.ensure_schema(_SchemaEnv())
    added = sent["properties"]
    assert set(added) == set(notion._V2_PROPERTIES) | {"status"}
    assert "date" in added["posted_date"] and "url" in added["ig_link"]
    options = added["status"]["select"]["options"]
    assert options == [{"name": n} for n in ("Imported", "Queued", "Extracted", "Tagged", "Failed")]


def test_ensure_schema_sends_nothing_when_the_schema_is_complete(monkeypatch):
    sent = {}
    _schema_client(
        monkeypatch,
        properties={k: {} for k in notion._V2_PROPERTIES},
        status_options=list(notion._V2_STATUS_OPTIONS),
        sent=sent,
    )
    notion.ensure_schema(_SchemaEnv())
    assert sent == {}, "schema was already current; nothing should be sent"


def test_ensure_schema_leaves_an_existing_property_alone_whatever_its_type(monkeypatch):
    sent = {}
    existing = {k: {} for k in notion._V2_PROPERTIES if k != "caption"}
    existing["author"] = {"select": {}}
    _schema_client(monkeypatch, properties=existing, status_options=list(notion._V2_STATUS_OPTIONS),
                   sent=sent)
    notion.ensure_schema(_SchemaEnv())
    assert list(sent["properties"]) == ["caption"]
    assert "rich_text" in sent["properties"]["caption"]


def test_every_created_column_carries_a_description_within_the_notion_limit(monkeypatch):
    sent = {}
    _schema_client(monkeypatch, properties={}, status_options=[], sent=sent)

    class _NoStatus:
        def retrieve(self, data_source_id=None, **kw):
            return {"properties": {}}

        def update(self, data_source_id=None, properties=None, **kw):
            sent["properties"] = properties

    monkeypatch.setattr(
        notion, "Client", lambda auth=None: types.SimpleNamespace(data_sources=_NoStatus())
    )
    notion.ensure_schema(_SchemaEnv())
    assert "status" in sent["properties"]
    for name, spec in sent["properties"].items():
        assert 0 < len(spec["description"]) <= 280, name
    assert all(0 < len(text) <= 280 for text in notion._V2_DESCRIPTIONS.values())
    assert set(notion._V2_DESCRIPTIONS) == set(notion._V2_PROPERTIES) | {"status"}


def test_adding_a_status_option_to_an_existing_status_column_sends_no_description(monkeypatch):
    sent = {}
    _schema_client(
        monkeypatch,
        properties={k: {} for k in notion._V2_PROPERTIES},
        status_options=["Imported", "Queued"],
        sent=sent,
    )
    notion.ensure_schema(_SchemaEnv())
    assert list(sent["properties"]) == ["status"]
    assert "description" not in sent["properties"]["status"]


def test_row_carries_title_summary_and_relations_by_property_name():
    page = {"id": "p1", "properties": {
        "title": {"type": "title", "title": [{"plain_text": "A title"}]},
        "summary": {"rich_text": [{"plain_text": "a"}, {"plain_text": "b"}]},
        "Topic Pages": {"relation": [{"id": "k1"}, {"id": "k2"}]},
        "Dishes": {"relation": []},
        "tags": {"multi_select": []},
    }}
    row = notion._row(page)
    assert (row["title"], row["summary"]) == ("A title", "ab")
    assert row["relations"] == {"Topic Pages": ["k1", "k2"], "Dishes": []}


def test_row_title_summary_none_and_relations_empty_when_absent():
    row = notion._row({"id": "p2", "properties": {"summary": {"rich_text": []}}})
    assert (row["title"], row["summary"], row["relations"]) == (None, None, {})


