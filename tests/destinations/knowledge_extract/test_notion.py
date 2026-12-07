import types

import httpx
import pytest
from notion_client.errors import APIResponseError, RequestTimeoutError

from insta_save.destinations.knowledge_extract import notion as ke_notion


class _Env:
    notion_token = "t"
    notion_database_id = "db"
    notion_knowledge_database_id = "kdb"


@pytest.fixture(autouse=True)
def _discovered_relations(monkeypatch):
    monkeypatch.setattr(ke_notion, "relation_property", lambda env, target, default: "Topic Pages")
    monkeypatch.setattr(
        ke_notion,
        "archive_relations",
        lambda env: {"knowledge_base": "Topic Pages", "recipes": "Dishes"},
    )


def _patch(monkeypatch, client):
    monkeypatch.setattr(ke_notion, "validate_notion", lambda env: None)
    monkeypatch.setattr(ke_notion, "_get_data_source_id", lambda c, db: f"ds-{db}")
    monkeypatch.setattr(ke_notion, "Client", lambda auth=None: client)


def _titled(pid, name):
    return {"id": pid, "properties": {"Name": {"type": "title", "title": [{"plain_text": name}]}}}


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


def _relation_pages(relation, updates, *, has_more=False):
    return types.SimpleNamespace(
        retrieve=lambda page_id: {
            "properties": {"Topic Pages": {"relation": relation, "has_more": has_more}}
        },
        update=lambda page_id, properties: updates.append((page_id, properties)),
    )


def _action_pages(current, updates):
    props = {"stage+action": {"multi_select": [{"name": n} for n in current]}}
    return types.SimpleNamespace(
        retrieve=lambda page_id: {"properties": props},
        update=lambda page_id, properties: updates.append(properties),
    )


def _item_page(pid, status):
    return {
        "id": pid,
        "properties": {
            "title": {"title": [{"plain_text": pid}]},
            "status": {"select": {"name": status}},
        },
    }


def _rich(text):
    return {"type": "rich_text", "rich_text": [{"plain_text": text}] if text else []}


def _boundary_client(props):
    page = {"id": "p1", "properties": props}
    return types.SimpleNamespace(pages=types.SimpleNamespace(retrieve=lambda page_id: page))


def test_get_knowledge_page_resolves_a_name(monkeypatch):
    pages = [_titled("p1", "Page A"), _titled("p2", "Page B")]
    _patch(
        monkeypatch,
        types.SimpleNamespace(
            data_sources=types.SimpleNamespace(
                query=lambda ds, **kw: {"results": pages, "has_more": False}
            )
        ),
    )
    assert ke_notion.get_knowledge_page(_Env(), "Page B") == "p2"


def test_get_knowledge_page_fails_loud_when_absent(monkeypatch):
    _patch(
        monkeypatch,
        types.SimpleNamespace(
            data_sources=types.SimpleNamespace(
                query=lambda ds, **kw: {"results": [_titled("p1", "Other")], "has_more": False}
            )
        ),
    )
    with pytest.raises(RuntimeError, match="found 0"):
        ke_notion.get_knowledge_page(_Env(), "Page B")


def test_get_knowledge_page_fails_loud_when_ambiguous(monkeypatch):
    dupes = [_titled("p1", "Page B"), _titled("p2", "Page B")]
    _patch(
        monkeypatch,
        types.SimpleNamespace(
            data_sources=types.SimpleNamespace(
                query=lambda ds, **kw: {"results": dupes, "has_more": False}
            )
        ),
    )
    with pytest.raises(RuntimeError, match="found 2"):
        ke_notion.get_knowledge_page(_Env(), "Page B")


def test_set_knowledge_relation_is_idempotent(monkeypatch):
    updates = []
    pages = types.SimpleNamespace(
        retrieve=lambda page_id: {"properties": {"Topic Pages": {"relation": [{"id": "kp"}]}}},
        update=lambda page_id, properties: updates.append(properties),
    )
    _patch(monkeypatch, types.SimpleNamespace(pages=pages))
    assert ke_notion.set_knowledge_relation(_Env(), "pg", "kp") is False
    assert updates == []


def test_set_knowledge_relation_preserves_existing_links(monkeypatch):
    updates = []
    pages = types.SimpleNamespace(
        retrieve=lambda page_id: {"properties": {"Topic Pages": {"relation": [{"id": "old"}]}}},
        update=lambda page_id, properties: updates.append(properties),
    )
    _patch(monkeypatch, types.SimpleNamespace(pages=pages))
    assert ke_notion.set_knowledge_relation(_Env(), "pg", "kp") is True
    assert updates == [{"Topic Pages": {"relation": [{"id": "old"}, {"id": "kp"}]}}]


def test_remove_knowledge_relation_removes_only_the_target(monkeypatch):
    updates = []
    relation = [{"id": "other"}, {"id": "kp"}, {"id": "third"}]
    _patch(monkeypatch, types.SimpleNamespace(pages=_relation_pages(relation, updates)))
    assert ke_notion.remove_knowledge_relation(_Env(), "pg", "kp") is True
    assert updates == [("pg", {"Topic Pages": {"relation": [{"id": "other"}, {"id": "third"}]}})]


def test_remove_knowledge_relation_writes_nothing_when_absent(monkeypatch):
    updates = []
    _patch(monkeypatch, types.SimpleNamespace(pages=_relation_pages([{"id": "other"}], updates)))
    assert ke_notion.remove_knowledge_relation(_Env(), "pg", "kp") is False
    assert updates == []


def test_remove_knowledge_relation_refuses_a_truncated_relation(monkeypatch):
    updates = []
    _patch(
        monkeypatch,
        types.SimpleNamespace(pages=_relation_pages([{"id": "kp"}], updates, has_more=True)),
    )
    with pytest.raises(RuntimeError, match="more than one page of"):
        ke_notion.remove_knowledge_relation(_Env(), "pg", "kp")
    assert updates == []


def test_remove_knowledge_relation_truncated_message_names_the_item_and_the_manual_fix(
    monkeypatch,
):
    _patch(
        monkeypatch,
        types.SimpleNamespace(pages=_relation_pages([{"id": "kp"}], [], has_more=True)),
    )
    with pytest.raises(RuntimeError, match=r"pg's Topic Pages .* link to kp in Notion manually"):
        ke_notion.remove_knowledge_relation(_Env(), "pg", "kp")


@pytest.mark.parametrize("error", [RequestTimeoutError(), httpx.ConnectError("boom"), _api_error()])
def test_remove_knowledge_relation_wraps_write_errors(monkeypatch, error):
    def _update(page_id, properties):
        raise error

    pages = types.SimpleNamespace(
        retrieve=lambda page_id: {"properties": {"Topic Pages": {"relation": [{"id": "kp"}]}}},
        update=_update,
    )
    _patch(monkeypatch, types.SimpleNamespace(pages=pages))
    with pytest.raises(RuntimeError, match="failed to unlink pg -> kp"):
        ke_notion.remove_knowledge_relation(_Env(), "pg", "kp")


def test_update_rich_text_writes_under_the_block_type(monkeypatch):
    blocks = _Blocks()
    _patch(monkeypatch, types.SimpleNamespace(blocks=blocks))
    ke_notion.update_rich_text(_Env(), "b1", "bulleted_list_item", [{"t": 1}])
    assert blocks.updates == [("b1", {"bulleted_list_item": {"rich_text": [{"t": 1}]}})]


def test_trash_blocks_logs_ids_before_deleting(monkeypatch, caplog):
    import logging

    caplog.set_level(logging.INFO)
    blocks = _Blocks()
    _patch(monkeypatch, types.SimpleNamespace(blocks=blocks))
    ke_notion.trash_blocks(_Env(), ["b1", "b2"])
    assert blocks.deleted == ["b1", "b2"]
    assert "b1" in caplog.text and "b2" in caplog.text


def test_add_page_action_unions(monkeypatch):
    updates = []
    _patch(monkeypatch, types.SimpleNamespace(pages=_action_pages(["active", "refine"], updates)))
    assert ke_notion.add_page_action(_Env(), "pg", "inbox") is True
    assert updates == [
        {
            "stage+action": {
                "multi_select": [{"name": "active"}, {"name": "refine"}, {"name": "inbox"}]
            }
        }
    ]


def test_add_page_action_noop_when_present(monkeypatch):
    updates = []
    _patch(monkeypatch, types.SimpleNamespace(pages=_action_pages(["inbox"], updates)))
    assert ke_notion.add_page_action(_Env(), "pg", "inbox") is False
    assert updates == []


def test_reset_item_to_routed_keeps_route_target(monkeypatch):
    updates = []
    pages = types.SimpleNamespace(update=lambda page_id, properties: updates.append(properties))
    _patch(monkeypatch, types.SimpleNamespace(pages=pages))
    ke_notion.reset_item_to_routed(_Env(), "pg")
    (payload,) = updates
    assert "route_target" not in payload
    assert payload["status"] == {"select": {"name": "Routed"}}
    assert payload["distribute_notes"] == {"rich_text": []}
    assert payload["distribute_version"] == {"rich_text": []}


def test_query_items_on_page_dedupes(monkeypatch):
    calls = []

    def _query(ds, **kw):
        calls.append(kw)
        if "start_cursor" not in kw:
            return {
                "results": [_item_page("a", "Routed"), _item_page("b", "Distributed")],
                "has_more": True,
                "next_cursor": "c2",
            }
        return {"results": [_item_page("a", "Routed")], "has_more": False}

    _patch(monkeypatch, types.SimpleNamespace(data_sources=types.SimpleNamespace(query=_query)))
    rows = ke_notion.query_items_on_page(_Env(), "Woodwork", "kp")
    assert [(r["page_id"], r["status"]) for r in rows] == [("a", "Routed"), ("b", "Distributed")]
    flt = calls[0]["filter"]
    assert {"property": "Topic Pages", "relation": {"contains": "kp"}} in flt["or"]
    branches = [b for b in flt["or"] if "and" in b]
    assert sorted(b["and"][1]["select"]["equals"] for b in branches) == ["Distributed", "Routed"]
    assert all(b["and"][0]["select"]["equals"] == "Woodwork" for b in branches)


def test_get_page_boundary_joins_the_test_and_what_the_page_owns(monkeypatch):
    props = {"Boundary": _rich("Is it about oil paint?"), "Boundary owns": _rich("oils, glazing")}
    _patch(monkeypatch, _boundary_client(props))
    assert ke_notion.get_page_boundary(_Env(), "p1") == (
        "Is it about oil paint?\nOwns: oils, glazing"
    )


def test_get_page_boundary_is_none_when_the_page_has_none(monkeypatch):
    _patch(monkeypatch, _boundary_client({"Boundary": _rich(""), "Boundary owns": _rich("")}))
    assert ke_notion.get_page_boundary(_Env(), "p1") is None


def test_set_knowledge_relation_writes_the_relation_found_by_target(monkeypatch):
    seen, updates = [], []
    monkeypatch.setattr(
        ke_notion,
        "relation_property",
        lambda env, target, default: seen.append((target, default)) or "Topic Pages",
    )
    pages = types.SimpleNamespace(
        retrieve=lambda page_id: {"properties": {"Topic Pages": {"relation": []}}},
        update=lambda page_id, properties: updates.append(properties),
    )
    _patch(monkeypatch, types.SimpleNamespace(pages=pages))
    assert ke_notion.set_knowledge_relation(_Env(), "pg", "kp") is True
    assert updates == [{"Topic Pages": {"relation": [{"id": "kp"}]}}]
    assert seen == [("kdb", "Knowledge Extract")]


def _schema_client(archive_props, topics_props, sent):
    schemas = {"ds-db": archive_props, "ds-kdb": topics_props}

    def retrieve(data_source_id):
        return {"properties": schemas[data_source_id]}

    def update(data_source_id, properties):
        sent.append((data_source_id, properties))
        kind = "relation" if data_source_id == "ds-db" else "multi_select"
        for name, body in properties.items():
            schemas[data_source_id][name] = {"type": kind, **body}

    return types.SimpleNamespace(
        data_sources=types.SimpleNamespace(retrieve=retrieve, update=update)
    )


COLOURS = {"todo": "blue", "later": "gray"}


def _action(*names):
    options = [
        {"id": f"id-{n}", "name": n, "color": COLOURS.get(n, "default"), "description": None}
        for n in names
    ]
    return {"id": "propid", "type": "multi_select", "multi_select": {"options": options}}


def _related(name="Topic Pages"):
    return {name: {"type": "relation", "relation": {"data_source_id": "ds-kdb"}}}


def test_setup_creates_the_relation_and_the_action_property_once(monkeypatch):
    sent = []
    _patch(monkeypatch, _schema_client({}, {}, sent))
    first = ke_notion.setup(_Env())
    description = ke_notion.TOPIC_DESCRIPTIONS
    assert sent[:2] == [
        (
            "ds-db",
            {
                "Knowledge Extract": {
                    "relation": {
                        "data_source_id": "ds-kdb",
                        "type": "dual_property",
                        "dual_property": {},
                    },
                    "description": description["Knowledge Extract"],
                }
            },
        ),
        (
            "ds-kdb",
            {
                "stage+action": {
                    "multi_select": {"options": [{"name": "inbox"}]},
                    "description": description["stage+action"],
                }
            },
        ),
    ]
    assert first == {"relation": "Knowledge Extract", "action_property": "stage+action"}
    sent.clear()
    ke_notion.setup(_Env())
    assert sent == []


def _boundary_columns(kind):
    return {name: {"type": kind, kind: {}} for name in ke_notion.BOUNDARY_PROPERTIES}


def test_setup_creates_the_boundary_columns_as_described_rich_text(monkeypatch):
    sent = []
    _patch(monkeypatch, _schema_client(_related(), {"stage+action": _action("inbox")}, sent))
    assert ke_notion.plan_setup(_Env())["add_boundary"] == list(ke_notion.BOUNDARY_PROPERTIES)
    ke_notion.setup(_Env())
    [(ds, props)] = sent
    assert ds == "ds-kdb" and list(props) == ["Boundary", "Boundary owns", "Boundary redirects"]
    for name, spec in props.items():
        assert spec["rich_text"] == {} and 0 < len(spec["description"]) <= 280, name


def test_every_topic_column_setup_creates_has_a_description_within_the_limit():
    assert set(ke_notion.TOPIC_DESCRIPTIONS) == {
        "Knowledge Extract",
        "stage+action",
        *ke_notion.BOUNDARY_PROPERTIES,
    }
    assert all(0 < len(text) <= 280 for text in ke_notion.TOPIC_DESCRIPTIONS.values())


def test_a_boundary_column_of_any_type_is_left_alone(monkeypatch):
    sent = []
    topics = {
        "stage+action": _action("inbox"),
        "Boundary": {"type": "select", "select": {"options": []}},
        "Boundary owns": {"type": "rich_text", "rich_text": {}},
    }
    _patch(monkeypatch, _schema_client(_related(), topics, sent))
    assert ke_notion.plan_setup(_Env())["add_boundary"] == ["Boundary redirects"]
    ke_notion.setup(_Env())
    assert [list(props) for _, props in sent] == [["Boundary redirects"]]


def test_a_boundary_select_alone_plans_no_change_for_it(monkeypatch):
    sent = []
    topics = {"stage+action": _action("inbox")}
    topics.update(_boundary_columns("select"))
    _patch(monkeypatch, _schema_client(_related(), topics, sent))
    assert ke_notion.plan_setup(_Env())["add_boundary"] == []
    ke_notion.setup(_Env())
    assert sent == []


def test_setup_sends_nothing_when_everything_exists(monkeypatch):
    sent = []
    topics = {"stage+action": _action("inbox", "todo")}
    topics.update(_boundary_columns("rich_text"))
    client = _schema_client(_related(), topics, sent)
    _patch(monkeypatch, client)
    assert ke_notion.setup(_Env())["relation"] == "Topic Pages"
    assert sent == []


def test_setup_adds_inbox_by_resending_the_existing_options(monkeypatch):
    sent = []
    topics = {"stage+action": _action("todo", "later")}
    topics.update(_boundary_columns("rich_text"))
    client = _schema_client(_related(), topics, sent)
    _patch(monkeypatch, client)
    ke_notion.setup(_Env())
    assert sent == [
        (
            "ds-kdb",
            {
                "stage+action": {
                    "multi_select": {
                        "options": [
                            {"id": "id-todo", "name": "todo", "color": "blue", "description": None},
                            {"id": "id-later", "name": "later", "color": "gray", "description": None},
                            {"name": "inbox"},
                        ]
                    }
                }
            },
        )
    ]


def test_setup_refuses_an_action_property_of_another_type(monkeypatch):
    sent = []
    _patch(monkeypatch, _schema_client(_related(), {"stage+action": {"type": "select"}}, sent))
    with pytest.raises(RuntimeError, match="not a multi-select"):
        ke_notion.setup(_Env())
    assert sent == []


def test_setup_requires_the_topics_database(monkeypatch):
    env = _Env()
    env.notion_knowledge_database_id = None
    monkeypatch.setattr(ke_notion, "validate_notion", lambda e: None)
    with pytest.raises(RuntimeError, match="NOTION_KNOWLEDGE_DATABASE_ID"):
        ke_notion.plan_setup(env)


def test_setup_refuses_a_non_relation_property_of_the_relations_name(monkeypatch):
    sent = []
    archive = {"Knowledge Extract": {"type": "rich_text", "rich_text": {}}}
    _patch(monkeypatch, _schema_client(archive, {}, sent))
    with pytest.raises(RuntimeError, match="'Knowledge Extract'"):
        ke_notion.plan_setup(_Env())
    with pytest.raises(RuntimeError, match="rich_text property"):
        ke_notion.setup(_Env())
    assert sent == []


def test_setup_refuses_a_relation_to_another_database_under_the_relations_name(monkeypatch):
    sent = []
    archive = {
        "Knowledge Extract": {"type": "relation", "relation": {"data_source_id": "ds-other"}}
    }
    _patch(monkeypatch, _schema_client(archive, {}, sent))
    with pytest.raises(RuntimeError, match="does not point at the topic pages"):
        ke_notion.setup(_Env())
    assert sent == []


def _sample_client(created, retrieved, pages):
    def query(ds, **kw):
        index = int(kw.get("start_cursor", "0"))
        results = [
            {
                "properties": {
                    "Note": {"type": "rich_text"},
                    "Topic": {"type": "title", "title": [{"plain_text": t}]},
                }
            }
            for t in pages[index]
        ]
        more = index + 1 < len(pages)
        return {"results": results, "has_more": more, "next_cursor": str(index + 1)}

    def retrieve(data_source_id):
        retrieved.append(data_source_id)
        return {"properties": {"Note": {"type": "rich_text"}, "Topic": {"type": "title"}}}

    return types.SimpleNamespace(
        data_sources=types.SimpleNamespace(query=query, retrieve=retrieve),
        pages=types.SimpleNamespace(create=lambda **kw: created.append(kw)),
    )


def test_create_sample_topics_creates_only_absent_titles(monkeypatch):
    created, retrieved = [], []
    _patch(monkeypatch, _sample_client(created, retrieved, [["A"], ["B"]]))
    assert ke_notion.create_sample_topics(_Env(), ("A", "B", "C")) == ["C"]
    (call,) = created
    assert call["parent"] == {"type": "data_source_id", "data_source_id": "ds-kdb"}
    assert list(call["properties"]) == ["Topic"]
    assert call["properties"]["Topic"]["title"][0]["text"]["content"] == "C"
    assert "children" not in call


def test_create_sample_topics_all_present_writes_nothing(monkeypatch):
    created, retrieved = [], []
    _patch(monkeypatch, _sample_client(created, retrieved, [["A"], ["B"]]))
    assert ke_notion.create_sample_topics(_Env(), ("A", "B")) == []
    assert created == [] and retrieved == []
