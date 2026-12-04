import json
import types

import pytest

from insta_save.adapters import notion
from insta_save.destinations import shared
from insta_save.destinations.biz_research_log import notion as notion_intel
from insta_save.destinations.biz_research_log.config import IntelConfig


class _Env:
    notion_token = "t"
    notion_database_id = "db"
    notion_intel_database_id = "idb"


@pytest.fixture(autouse=True)
def _discovered_relations(monkeypatch):
    monkeypatch.setattr(notion_intel, "relation_property", lambda env, target, default: "Research")
    monkeypatch.setattr(
        notion_intel,
        "archive_relations",
        lambda env: {"knowledge_base": "Topic Pages", "recipes": "Dishes"},
    )


IDB_PROPS = {
    "Brand Name": {"id": "title-id", "type": "title", "title": {}},
    "Category": {
        "id": "bt",
        "type": "multi_select",
        "multi_select": {"options": [{"name": "Rival"}, {"name": "Inspo"}]},
    },
    "Region": {"id": "co", "type": "select", "select": {"options": [{"name": "Narnia"}]}},
}


class _Fake:
    """A recording Notion client holding two data sources, `ds-idb` and `ds-db`."""

    def __init__(self, idb_props=None, archive_props=None):
        self.calls = []
        self.ds = {
            "ds-idb": {"properties": dict(idb_props if idb_props is not None else IDB_PROPS)},
            "ds-db": {"properties": dict(archive_props or {})},
        }
        self.pages_by_id = {}
        self.blocks = {}
        self.query_results = []
        self.data_sources = types.SimpleNamespace(
            retrieve=self._retrieve, update=self._update, query=self._query
        )
        self.pages = types.SimpleNamespace(
            retrieve=self._page, update=self._page_update, create=self._create
        )
        self.blocks_api = types.SimpleNamespace(list=self._list)
        self.users = types.SimpleNamespace(
            me=lambda: {"object": "user", "id": "bot-1", "type": "bot"}
        )
        self.blocks = types.SimpleNamespace(children=self.blocks_api)
        self.block_children = {}

    def _retrieve(self, data_source_id):
        self.calls.append(("retrieve", data_source_id))
        return json.loads(json.dumps(self.ds[data_source_id]))

    def _update(self, data_source_id, properties):
        self.calls.append(("update", data_source_id, properties))
        for key, value in properties.items():
            if key == "title-id":
                old = next(
                    n for n, p in self.ds[data_source_id]["properties"].items() if p["id"] == key
                )
                self.ds[data_source_id]["properties"][value["name"]] = self.ds[data_source_id][
                    "properties"
                ].pop(old)
            else:
                self.ds[data_source_id]["properties"][key] = {
                    "id": key,
                    "type": next(iter(value)),
                    **value,
                }
            if "relation" in value:
                self.ds["ds-idb"]["properties"]["Insta Saves"] = {
                    "id": "rel",
                    "type": "relation",
                    "relation": {"data_source_id": "ds-db"},
                }

    def _query(self, ds, **kw):
        self.calls.append(("query", ds, kw))
        return {"results": self.query_results, "has_more": False}

    def _page(self, page_id):
        return self.pages_by_id[page_id]

    def _page_update(self, page_id, properties):
        self.calls.append(("page_update", page_id, properties))

    def _create(self, parent, properties, children):
        self.calls.append(("create", properties, len(children)))
        return {"id": "new-row"}

    def _list(self, block_id, page_size=100, start_cursor=None):
        return {"results": self.block_children.get(block_id, []), "has_more": False}


def _patch(monkeypatch, client):
    monkeypatch.setattr(notion_intel, "validate_notion", lambda env: None)
    monkeypatch.setattr(notion, "validate_notion", lambda env: None)
    monkeypatch.setattr(notion_intel, "_get_data_source_id", lambda c, db: f"ds-{db}")
    monkeypatch.setattr(notion_intel, "Client", lambda auth=None: client)
    monkeypatch.setattr(notion, "Client", lambda auth=None: client)
    monkeypatch.setattr(shared, "validate_notion", lambda env: None)
    monkeypatch.setattr(shared, "Client", lambda auth=None: client)


def _text(value):
    return [{"plain_text": value}] if value else []


def _idb_page(page_id="r1", **over):
    props = {
        "Name": {"title": _text("Kalinto")},
        "Category": {"multi_select": []},
        "Region": {"select": None},
        "Instagram URL": {"url": None},
        "Website": {"url": None},
        "City": {"rich_text": []},
        "Insta Saves": {"relation": []},
    }
    props.update(over.pop("props", {}))
    return {"id": page_id, "properties": props, **over}


def _read_ready(client):
    client.ds["ds-idb"]["properties"] = {
        "Name": {"id": "title-id", "type": "title", "title": {}},
        "Category": IDB_PROPS["Category"],
        "Region": IDB_PROPS["Region"],
        "Insta Saves": {"id": "rel", "type": "relation", "relation": {"data_source_id": "ds-db"}},
    }


def test_plan_intel_schema_is_read_only(monkeypatch):
    client = _Fake()
    _patch(monkeypatch, client)
    plan = notion_intel.plan_intel_schema(_Env())
    assert plan == {"rename_title": True, "add_status": True, "add_relation": True}
    assert all(call[0] == "retrieve" for call in client.calls)


def test_apply_intel_schema_snapshots_before_the_first_write(monkeypatch, tmp_path):
    client = _Fake()
    _patch(monkeypatch, client)
    plan = notion_intel.plan_intel_schema(_Env())
    client.calls.clear()
    notion_intel.apply_intel_schema(_Env(), plan, tmp_path)
    [snapshot] = list(tmp_path.glob("idb-schema-*.json"))
    assert "Brand Name" in json.loads(snapshot.read_text())["properties"]
    kinds = [c[0] for c in client.calls]
    assert kinds[0] == "retrieve" and kinds.index("retrieve") < kinds.index("update")


def test_title_rename_is_keyed_on_property_id(monkeypatch, tmp_path):
    client = _Fake()
    _patch(monkeypatch, client)
    result = notion_intel.apply_intel_schema(
        _Env(), {"rename_title": True, "add_status": False, "add_relation": False}, tmp_path
    )
    [update] = [c for c in client.calls if c[0] == "update"]
    assert update[2] == {"title-id": {"name": "Name"}}
    assert result["title"] == "Name"


def test_status_options_are_exactly_three(monkeypatch, tmp_path):
    client = _Fake()
    _patch(monkeypatch, client)
    result = notion_intel.apply_intel_schema(
        _Env(), {"rename_title": False, "add_status": True, "add_relation": False}, tmp_path
    )
    [update] = [c for c in client.calls if c[0] == "update"]
    options = update[2]["Research Status"]["select"]["options"]
    assert [o["name"] for o in options] == ["Imported", "Enriched", "Reviewed"]
    assert result["status_options"] == ["Imported", "Enriched", "Reviewed"]


def test_apply_intel_schema_reports_both_relation_names_from_the_live_schema(monkeypatch, tmp_path):
    client = _Fake()
    _patch(monkeypatch, client)
    result = notion_intel.apply_intel_schema(
        _Env(), {"rename_title": False, "add_status": False, "add_relation": True}, tmp_path
    )
    assert result["archive_relation"] == "Biz Research Log"
    assert result["idb_relation"] == "Insta Saves"


def test_read_idb_marks_filled_cells(monkeypatch):
    client = _Fake()
    _read_ready(client)
    client.query_results = [
        _idb_page(
            "r1",
            props={
                "Category": {"multi_select": [{"name": "Inspo"}]},
                "Instagram URL": {"url": "https://www.instagram.com/kalinto/?x=1"},
            },
        ),
        _idb_page("r2"),
    ]
    _patch(monkeypatch, client)
    rows, options = notion_intel.read_idb(_Env())
    filled = rows[0]
    assert filled.filled == {"Name", "Category", "Instagram URL"}
    assert filled.handle == "kalinto" and filled.brand_type == ("Inspo",)
    assert rows[1].filled == {"Name"}
    assert options["Category"] == {"Rival", "Inspo"} and options["Region"] == {"Narnia"}


def test_read_idb_reads_a_select_type_column_as_a_one_value_type(monkeypatch):
    client = _Fake()
    _read_ready(client)
    client.query_results = [_idb_page("r1", props={"Kind": {"select": {"name": "Rival"}}})]
    _patch(monkeypatch, client)
    rows, _ = notion_intel.read_idb(_Env(), IntelConfig(kind_column=None))
    assert rows[0].brand_type == ("Rival",) and "Kind" in rows[0].filled


def test_read_idb_collects_body_instagram_links(monkeypatch):
    client = _Fake()
    _read_ready(client)
    client.query_results = [_idb_page("r1")]
    para = {
        "id": "b1",
        "type": "paragraph",
        "has_children": False,
        "paragraph": {
            "rich_text": [
                {"plain_text": "t", "href": "https://www.instagram.com/reel/AAA/"},
                {"plain_text": "s", "href": "https://shop.example/x"},
            ]
        },
    }
    client.block_children["r1"] = [para]
    _patch(monkeypatch, client)
    [row], _ = notion_intel.read_idb(_Env())
    assert row.body_links == {"https://www.instagram.com/reel/AAA/"}


def test_read_idb_marks_a_row_isa_made_only_when_related_and_created_by_this_integration(
    monkeypatch,
):
    """A queried page's `created_by` is {object, id} only — the shape the live API returns."""
    client = _Fake()
    _read_ready(client)
    related = {"Insta Saves": {"relation": [{"id": "item"}]}}
    client.query_results = [
        _idb_page("ours", props=related, created_by={"object": "user", "id": "bot-1"}),
        _idb_page("person", props=related, created_by={"object": "user", "id": "person-9"}),
        _idb_page("unrelated", created_by={"object": "user", "id": "bot-1"}),
    ]
    _patch(monkeypatch, client)
    rows, _ = notion_intel.read_idb(_Env())
    assert [r.isa_made for r in rows] == [True, False, False]


def test_write_intel_none_keeps_status(monkeypatch):
    client = _Fake()
    _patch(monkeypatch, client)
    notion_intel.write_intel_none(_Env(), "item", "a joke reel")
    [(_, page_id, props)] = [c for c in client.calls if c[0] == "page_update"]
    assert page_id == "item" and set(props) == {"distribute_notes"}
    assert (
        props["distribute_notes"]["rich_text"][0]["text"]["content"] == "intel: none — a joke reel"
    )


def test_set_intel_relation_is_idempotent(monkeypatch):
    client = _Fake()
    client.pages_by_id["item"] = {"properties": {"Research": {"relation": [{"id": "r1"}]}}}
    _patch(monkeypatch, client)
    assert notion_intel.set_intel_relation(_Env(), "item", ["r1"]) is False
    assert notion_intel.set_intel_relation(_Env(), "item", ["r1", "r2", "r3"]) is True
    [(_, _, props)] = [c for c in client.calls if c[0] == "page_update"]
    assert props == {"Research": {"relation": [{"id": "r1"}, {"id": "r2"}, {"id": "r3"}]}}


def test_query_routed_intel_carries_notes_and_relation(monkeypatch):
    client = _Fake()
    client.query_results = [
        {
            "id": "pg",
            "properties": {
                "source_id": {"rich_text": [{"plain_text": "ABC"}]},
                "distribute_notes": {"rich_text": _text("intel: none — x")},
                "collection": {"multi_select": [{"name": "Brands"}]},
                "Research": {"relation": [{"id": "r1"}]},
            },
        }
    ]
    _patch(monkeypatch, client)
    [row] = notion_intel.query_routed_intel(_Env())
    assert row["source_id"] == "ABC" and row["distribute_notes"] == "intel: none — x"
    assert row["collections"] == ["Brands"] and row["intel"] == ["r1"]
    flt = [c for c in client.calls if c[0] == "query"][0][2]["filter"]
    assert {"property": "route_target", "select": {"equals": "Leads"}} in flt["and"]


def test_property_payload_shapes():
    assert notion_intel.property_payload("Name", "X")["title"][0]["text"]["content"] == "X"
    assert notion_intel.property_payload("Region", "Narnia") == {"select": {"name": "Narnia"}}
    assert notion_intel.property_payload("Method", ["Sewn"]) == {"multi_select": [{"name": "Sewn"}]}
    assert notion_intel.property_payload("Instagram URL", "https://i") == {"url": "https://i"}
    assert (
        notion_intel.property_payload("City", "Pune")["rich_text"][0]["text"]["content"] == "Pune"
    )


def test_missing_intel_database_id_names_the_variable(monkeypatch):
    class NoId(_Env):
        notion_intel_database_id = ""

    _patch(monkeypatch, _Fake())
    with pytest.raises(RuntimeError, match="NOTION_RESEARCH_DATABASE_ID"):
        notion_intel.read_idb(NoId())


def test_create_idb_row_sends_children_with_the_page(monkeypatch):
    client = _Fake()
    _patch(monkeypatch, client)
    assert (
        notion_intel.create_idb_row(_Env(), properties={"Name": {}}, children=[{}, {}]) == "new-row"
    )
    assert [c for c in client.calls if c[0] == "create"] == [("create", {"Name": {}}, 2)]


def test_create_idb_row_with_no_children_creates_a_bare_page(monkeypatch):
    client = _Fake()
    _patch(monkeypatch, client)
    assert notion_intel.create_idb_row(_Env(), properties={"Name": {}}, children=[]) == "new-row"
    assert [c for c in client.calls if c[0] == "create"] == [("create", {"Name": {}}, 0)]


def test_read_idb_row_turns_a_notion_error_into_a_runtime_error(monkeypatch):
    import httpx

    client = _Fake()
    _read_ready(client)

    def broken(page_id):
        raise httpx.ConnectError("down")

    client.pages.retrieve = broken
    _patch(monkeypatch, client)
    with pytest.raises(RuntimeError, match="r1"):
        notion_intel.read_idb_row(_Env(), "r1")


def test_set_intel_relation_writes_the_relation_found_by_target(monkeypatch):
    seen = []
    monkeypatch.setattr(
        notion_intel,
        "relation_property",
        lambda env, target, default: seen.append((target, default)) or "Research",
    )
    client = _Fake()
    client.pages_by_id["item"] = {"properties": {"Research": {"relation": []}}}
    _patch(monkeypatch, client)
    assert notion_intel.set_intel_relation(_Env(), "item", ["r1"]) is True
    [(_, _, props)] = [c for c in client.calls if c[0] == "page_update"]
    assert props == {"Research": {"relation": [{"id": "r1"}]}}
    assert seen == [("idb", "Biz Research Log")]
