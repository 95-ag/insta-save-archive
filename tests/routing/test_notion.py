import types

from insta_save.routing import notion as route_notion


def _knowledge_page(pid, name, **props):
    page = {"id": pid, "properties": {"Name": {"type": "title", "title": [{"plain_text": name}]}}}
    for key, text in props.items():
        page["properties"][key] = {"rich_text": [{"plain_text": text[:2]}, {"plain_text": text[2:]}]}
    return page


def test_write_route_sets_routed_status_and_route_target(monkeypatch):
    captured = {}

    class _Pages:
        def update(self, page_id, properties):
            captured["page_id"] = page_id
            captured["props"] = properties

    class _Client:
        def __init__(self, auth):
            self.pages = _Pages()

    monkeypatch.setattr(route_notion, "Client", _Client)
    monkeypatch.setattr(route_notion, "validate_notion", lambda env: None)

    env = type("E", (), {"notion_token": "t"})()
    route_notion.write_route(env, "pg42", "ToolsDB")

    props = captured["props"]
    assert captured["page_id"] == "pg42"
    assert props["status"]["select"]["name"] == "Routed"
    assert props["route_target"]["select"]["name"] == "ToolsDB"
    # write_route must NOT touch title/summary/externals/tags
    assert "title" not in props and "summary" not in props
    assert "tags" not in props and "externals" not in props


def test_write_unroute_sets_tagged_status_and_clears_route_target(monkeypatch):
    captured = {}

    class _Pages:
        def update(self, page_id, properties):
            captured["page_id"] = page_id
            captured["props"] = properties

    class _Client:
        def __init__(self, auth):
            self.pages = _Pages()

    monkeypatch.setattr(route_notion, "Client", _Client)
    monkeypatch.setattr(route_notion, "validate_notion", lambda env: None)

    env = type("E", (), {"notion_token": "t"})()
    route_notion.write_unroute(env, "pg42")

    props = captured["props"]
    assert captured["page_id"] == "pg42"
    assert props["status"]["select"]["name"] == "Tagged"
    assert props["route_target"] == {"select": None}
    # write_unroute must NOT touch title/summary/tags/distribute fields
    assert "title" not in props and "tags" not in props
    assert "distribute_notes" not in props and "distribute_version" not in props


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
    monkeypatch.setattr(route_notion, "validate_notion", lambda e: None)
    monkeypatch.setattr(route_notion, "_get_data_source_id", lambda c, db: f"ds-{db}")
    client = types.SimpleNamespace(data_sources=types.SimpleNamespace(query=query))
    monkeypatch.setattr(route_notion, "Client", lambda auth=None: client)
    pages = route_notion.query_knowledge_boundaries(env)
    assert cursors == [None, "c1"]
    assert pages[0] == route_notion.PageBoundary("p1", "Page A", "test", "owns", "to B")
    assert pages[1] == route_notion.PageBoundary("p2", "Page B", None, None, None)
