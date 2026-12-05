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
    assert plan == {
        "rename_title": True,
        "add_columns": {
            "Reason": "multi_select",
            "Instagram URL": "url",
            "Website": "url",
            "City": "rich_text",
            "Method": "multi_select",
            "Products": "multi_select",
            "Research Status": "select",
            "Source": "multi_select",
        },
        "add_options": {},
        "add_relation": True,
    }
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
        _Env(), {"rename_title": True, "add_relation": False}, tmp_path
    )
    [update] = [c for c in client.calls if c[0] == "update"]
    assert update[2] == {"title-id": {"name": "Name"}}
    assert result["title"] == "Name"


def test_status_options_are_exactly_three(monkeypatch, tmp_path):
    client = _Fake()
    _patch(monkeypatch, client)
    result = notion_intel.apply_intel_schema(
        _Env(), {"add_columns": {"Research Status": "select"}}, tmp_path
    )
    [update] = [c for c in client.calls if c[0] == "update"]
    options = update[2]["Research Status"]["select"]["options"]
    assert [o["name"] for o in options] == ["Imported", "Enriched", "Reviewed"]
    assert result["status_options"] == ["Imported", "Enriched", "Reviewed"]


def test_apply_intel_schema_reports_both_relation_names_from_the_live_schema(monkeypatch, tmp_path):
    client = _Fake()
    _patch(monkeypatch, client)
    result = notion_intel.apply_intel_schema(_Env(), {"add_relation": True}, tmp_path)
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


GENERIC = notion_intel.IntelConfig()
GENERIC_COLUMN_TYPES = dict(GENERIC.columns)


def _generic_idb(**over):
    props = {"Name": {"id": "title-id", "type": "title", "title": {}}}
    for name, column_type in GENERIC_COLUMN_TYPES.items():
        if column_type == "title":
            continue
        body = {"options": [{"id": f"id-{name}", "name": "x", "color": "red"}]}
        props[name] = {
            "id": f"id-{name}",
            "type": column_type,
            column_type: body if "select" in column_type else {},
        }
    props["Kind"][props["Kind"]["type"]]["options"] = [
        {"id": "k1", "name": "Brand", "color": "blue"},
        {"id": "k2", "name": "Lesson", "color": "green"},
    ]
    props["Research Status"]["select"]["options"] = [
        {"id": "s1", "name": n, "color": "gray"} for n in notion_intel.STATUS_OPTIONS
    ]
    props.update(over)
    return props


def _linked_archive():
    return {
        "Biz Research Log": {
            "id": "rel",
            "type": "relation",
            "relation": {"data_source_id": "ds-idb"},
        }
    }


def test_generic_setup_on_an_empty_log_adds_every_column_option_and_the_relation(
    monkeypatch, tmp_path
):
    client = _Fake(idb_props={"Name": {"id": "title-id", "type": "title", "title": {}}})
    _patch(monkeypatch, client)
    plan = notion_intel.plan_intel_schema(_Env(), GENERIC)
    assert plan["rename_title"] is False and plan["add_relation"] is True
    assert plan["add_columns"] == {
        name: column_type
        for name, column_type in GENERIC_COLUMN_TYPES.items()
        if column_type != "title"
    }
    notion_intel.apply_intel_schema(_Env(), plan, tmp_path, GENERIC)
    live = client.ds["ds-idb"]["properties"]
    assert set(live) == set(GENERIC_COLUMN_TYPES) | {"Insta Saves"}
    assert [o["name"] for o in live["Kind"]["select"]["options"]] == ["Brand", "Lesson"]
    assert [o["name"] for o in live["Research Status"]["select"]["options"]] == list(
        notion_intel.STATUS_OPTIONS
    )
    assert live["Saved because"]["multi_select"]["options"] == []
    assert live["Instagram URL"]["url"] == {}
    assert "Biz Research Log" in client.ds["ds-db"]["properties"]
    sent = {n: spec for c in client.calls if c[0] == "update" for n, spec in c[2].items()}
    assert set(sent) == set(plan["add_columns"]) | {"Biz Research Log"}
    for name, spec in sent.items():
        assert 0 < len(spec["description"]) <= 280, name


def test_describe_intel_column_falls_back_to_a_text_built_from_the_name():
    assert notion_intel.describe_intel_column("Kind") == notion_intel.INTEL_DESCRIPTIONS["Kind"]
    text = notion_intel.describe_intel_column("Margin")
    assert "Margin" in text and 0 < len(text) <= 280
    assert all(0 < len(t) <= 280 for t in notion_intel.INTEL_DESCRIPTIONS.values())
    assert set(GENERIC_COLUMN_TYPES) - {"Name"} <= set(notion_intel.INTEL_DESCRIPTIONS)


def test_a_complete_generic_schema_has_nothing_to_add_and_sends_no_write(monkeypatch, tmp_path):
    client = _Fake(idb_props=_generic_idb(), archive_props=_linked_archive())
    _patch(monkeypatch, client)
    plan = notion_intel.plan_intel_schema(_Env(), GENERIC)
    assert plan == {
        "rename_title": False,
        "add_columns": {},
        "add_options": {},
        "add_relation": False,
    }
    notion_intel.apply_intel_schema(_Env(), plan, tmp_path, GENERIC)
    assert not [c for c in client.calls if c[0] == "update"]


def test_a_missing_option_is_added_by_resending_the_existing_options_as_read(monkeypatch, tmp_path):
    props = _generic_idb()
    props["Kind"]["select"]["options"] = [{"id": "k1", "name": "Brand", "color": "blue"}]
    client = _Fake(idb_props=props, archive_props=_linked_archive())
    _patch(monkeypatch, client)
    plan = notion_intel.plan_intel_schema(_Env(), GENERIC)
    assert plan["add_options"] == {"Kind": ["Lesson"]}
    notion_intel.apply_intel_schema(_Env(), plan, tmp_path, GENERIC)
    [update] = [c for c in client.calls if c[0] == "update"]
    assert update[2] == {
        "Kind": {
            "select": {
                "options": [{"id": "k1", "name": "Brand", "color": "blue"}, {"name": "Lesson"}]
            }
        }
    }


def test_a_kind_column_of_another_type_is_refused_not_converted(monkeypatch):
    props = _generic_idb()
    props["Kind"] = {"id": "k", "type": "rich_text", "rich_text": {}}
    client = _Fake(idb_props=props, archive_props=_linked_archive())
    _patch(monkeypatch, client)
    with pytest.raises(RuntimeError, match="'Kind' is a rich_text property, not a select"):
        notion_intel.plan_intel_schema(_Env(), GENERIC)


def test_an_unrelated_archive_property_named_like_the_relation_is_refused(monkeypatch):
    archive = {"Biz Research Log": {"id": "x", "type": "rich_text", "rich_text": {}}}
    client = _Fake(idb_props=_generic_idb(), archive_props=archive)
    _patch(monkeypatch, client)
    with pytest.raises(RuntimeError, match="rich_text property named 'Biz Research Log'"):
        notion_intel.plan_intel_schema(_Env(), GENERIC)


def test_a_config_without_a_kind_column_creates_no_kind_options(monkeypatch):
    config = IntelConfig(
        columns={"Name": "title", "Type": "multi_select", "Research Status": "select"},
        kind_column=None,
        type_column="Type",
        website_column="Type",
        url_column="Type",
    )
    client = _Fake(idb_props={"Name": {"id": "title-id", "type": "title", "title": {}}})
    _patch(monkeypatch, client)
    plan = notion_intel.plan_intel_schema(_Env(), config)
    assert plan["add_columns"] == {"Type": "multi_select", "Research Status": "select"}
