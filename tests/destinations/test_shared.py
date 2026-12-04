import types

import httpx
import pytest
from notion_client.errors import APIResponseError, RequestTimeoutError

from insta_save.destinations import shared


class _Env:
    notion_token = "t"
    notion_database_id = "db"
    notion_knowledge_database_id = "kdb"


def _patch(monkeypatch, client):
    monkeypatch.setattr(shared, "validate_notion", lambda env: None)
    monkeypatch.setattr(shared, "_get_data_source_id", lambda c, db: f"ds-{db}")
    monkeypatch.setattr(shared, "Client", lambda auth=None: client)


def _routed_page():
    return {
        "id": "pg",
        "properties": {
            "source_id": {"rich_text": [{"plain_text": "ABC"}]},
            "title": {"title": [{"plain_text": "Hip drills"}]},
            "summary": {"rich_text": [{"plain_text": "does a thing"}]},
            "tags": {"multi_select": [{"name": "fitness-workouts"}]},
            "ig_link": {"url": "https://ig/x"},
            "Knowledge Base": {"relation": [{"id": "kp"}]},
        },
    }


class _Blocks:
    def __init__(self, append_error=None):
        self.deleted, self.appends, self.updates = [], [], []
        self.calls = []
        self.append_error = append_error
        self.children = types.SimpleNamespace(append=self._append, list=None)

    def delete(self, block_id):
        self.calls.append(("delete", block_id))
        self.deleted.append(block_id)

    def update(self, block_id, **props):
        self.updates.append((block_id, props))

    def _append(self, block_id, children, after=None):
        self.calls.append(("append", after))
        if self.append_error is not None:
            raise self.append_error
        self.appends.append((after, len(children)))
        return {"results": [{"id": f"new-{len(self.appends)}-{i}"} for i in range(len(children))]}


def _api_error():
    import httpx

    return APIResponseError(
        code="internal_server_error",
        status=500,
        message="boom",
        headers=httpx.Headers(),
        raw_body_text="boom",
    )


def test_query_routed_for_target_maps_the_fields(monkeypatch):
    _patch(
        monkeypatch,
        types.SimpleNamespace(
            data_sources=types.SimpleNamespace(
                query=lambda ds, **kw: {"results": [_routed_page()], "has_more": False}
            )
        ),
    )
    [row] = shared.query_routed_for_target(_Env(), "Page A")
    assert row == {
        "page_id": "pg",
        "source_id": "ABC",
        "title": "Hip drills",
        "summary": "does a thing",
        "tags": ["fitness-workouts"],
        "ig_link": "https://ig/x",
        "knowledge_base": ["kp"],
        "recipes": [],
    }


def test_query_routed_for_target_filters_on_status_and_target(monkeypatch):
    seen = {}

    def _query(ds, **kw):
        seen.update(kw)
        return {"results": [], "has_more": False}

    _patch(monkeypatch, types.SimpleNamespace(data_sources=types.SimpleNamespace(query=_query)))
    shared.query_routed_for_target(_Env(), "Page B")
    assert seen["filter"] == {
        "and": [
            {"property": "status", "select": {"equals": "Routed"}},
            {"property": "route_target", "select": {"equals": "Page B"}},
        ]
    }


def test_query_routed_for_target_returns_none_for_missing_text(monkeypatch):
    page = {"id": "pg", "properties": {}}
    _patch(
        monkeypatch,
        types.SimpleNamespace(
            data_sources=types.SimpleNamespace(
                query=lambda ds, **kw: {"results": [page], "has_more": False}
            )
        ),
    )
    [row] = shared.query_routed_for_target(_Env(), "X")
    assert row["source_id"] is None and row["summary"] is None and row["ig_link"] is None


def test_write_distributed_sets_status_and_version(monkeypatch):
    updates = []
    _patch(
        monkeypatch,
        types.SimpleNamespace(
            pages=types.SimpleNamespace(
                update=lambda page_id, properties: updates.append(properties)
            )
        ),
    )
    shared.write_distributed(_Env(), "pg", "claude-sonnet/v2.0-distribute")
    assert updates[0]["status"] == {"select": {"name": "Distributed"}}
    assert "distribute_notes" not in updates[0]


def test_write_distributed_records_a_skip_note(monkeypatch):
    updates = []
    _patch(
        monkeypatch,
        types.SimpleNamespace(
            pages=types.SimpleNamespace(
                update=lambda page_id, properties: updates.append(properties)
            )
        ),
    )
    shared.write_distributed(_Env(), "pg", "v", notes="already covered")
    assert updates[0]["distribute_notes"]["rich_text"][0]["text"]["content"] == "already covered"


def test_write_distributed_wraps_a_request_timeout(monkeypatch):
    def _update(page_id, properties):
        raise RequestTimeoutError()

    _patch(monkeypatch, types.SimpleNamespace(pages=types.SimpleNamespace(update=_update)))
    with pytest.raises(RuntimeError, match="failed to mark pg Distributed"):
        shared.write_distributed(_Env(), "pg", "v")


def test_write_distributed_wraps_a_transport_error(monkeypatch):
    def _update(page_id, properties):
        raise httpx.ConnectError("boom")

    _patch(monkeypatch, types.SimpleNamespace(pages=types.SimpleNamespace(update=_update)))
    with pytest.raises(RuntimeError, match="failed to mark pg Distributed"):
        shared.write_distributed(_Env(), "pg", "v")


def test_append_children_chunks_and_reanchors(monkeypatch):
    blocks = _Blocks()
    _patch(monkeypatch, types.SimpleNamespace(blocks=blocks))
    ids = shared.append_children(_Env(), "pg", [{"x": i} for i in range(150)])
    assert [a for a, _ in blocks.appends] == [None, "new-1-99"]
    assert [n for _, n in blocks.appends] == [100, 50]
    assert len(ids) == 150 and ids[0] == "new-1-0" and ids[-1] == "new-2-49"


def test_append_children_anchors_the_first_chunk_on_after(monkeypatch):
    blocks = _Blocks()
    _patch(monkeypatch, types.SimpleNamespace(blocks=blocks))
    shared.append_children(_Env(), "pg", [{"x": 1}], after="h1")
    assert blocks.appends == [("h1", 1)]


def test_append_children_wraps_a_failed_write(monkeypatch):
    _patch(monkeypatch, types.SimpleNamespace(blocks=_Blocks(append_error=_api_error())))
    with pytest.raises(RuntimeError, match="failed to append"):
        shared.append_children(_Env(), "pg", [{"x": 1}])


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
    assert shared._distribute_row(page)["recipes"] == ["r1", "r2"]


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
    assert shared._distribute_row(page)["recipes"] == []
