import types

import pytest

from cli import isa

from insta_save.adapters.notion import PageBoundary
from insta_save.config.routes import Routes
from insta_save.stages import route_eval


class _Cfg:
    def group_of(self, name):
        return {"coll": "Grp"}.get(name, "uncategorized")


PAGES = [
    PageBoundary("kp-a", "Page A", "b", None, None),
    PageBoundary("kp-b", "Page B", "b", None, None),
]
ROUTES = Routes(by_tag=[("tool", "Page A")])


def _item(pid, *, tags=("tool",), kb=(), target=None, primary=None):
    return {
        "page_id": pid, "source_id": f"s-{pid}", "title": f"t-{pid}", "summary": None,
        "tags": list(tags), "collections": ["coll"], "primary_topic": primary,
        "knowledge_base": list(kb), "route_target": target,
    }


def _build(items, **kw):
    return route_eval.build_answer_key(items, PAGES, ROUTES, _Cfg(), **kw)


def test_expected_is_the_related_page_over_route_target():
    (k,) = _build([_item("i1", kb=["kp-b"], target="Page A")])
    assert k.expected == "Page B" and k.kind == "answer" and k.tag_route == "Page A"


def test_expected_falls_back_to_route_target_and_skips_items_with_neither():
    key = _build([_item("i1", target="Page B"), _item("i2")])
    assert [(k.page_id, k.expected) for k in key] == [("i1", "Page B")]


def test_answer_when_tag_route_differs_control_when_equal():
    key = _build([_item("diff", kb=["kp-b"]), _item("same", kb=["kp-a"])])
    kinds = {k.page_id: k.kind for k in key}
    assert kinds == {"diff": "answer", "same": "control"}


def test_control_sample_is_seeded_and_capped():
    items = [_item(f"c{n:02d}", kb=["kp-a"]) for n in range(30)]
    first = _build(items, control_size=10, seed=1)
    again = _build(items, control_size=10, seed=1)
    other = _build(items, control_size=10, seed=2)
    assert len(first) == 10 and first == again
    assert [k.page_id for k in first] == sorted(k.page_id for k in first)
    assert first != other


def test_idb_and_recipe_targets_are_skipped():
    pages = PAGES + [PageBoundary("kp-i", "Intelligence Database", None, None, None),
                     PageBoundary("kp-r", "My recipes", None, None, None)]
    items = [_item("i1", kb=["kp-i"]), _item("i2", target="My recipes"), _item("i3", kb=["kp-b"])]
    key = route_eval.build_answer_key(items, pages, ROUTES, _Cfg())
    assert [k.page_id for k in key] == ["i3"]


def test_build_key_refuses_to_overwrite(tmp_path):
    path = tmp_path / "key.json"
    route_eval.write_answer_key(path, _build([_item("i1", kb=["kp-b"])]))
    before = path.read_text()
    with pytest.raises(FileExistsError):
        route_eval.write_answer_key(path, [])
    assert path.read_text() == before


def test_key_round_trips(tmp_path):
    key = _build([_item("i1", kb=["kp-b"], primary="p"), _item("i2", kb=["kp-a"])])
    path = tmp_path / "nested" / "key.json"
    route_eval.write_answer_key(path, key)
    assert route_eval.load_answer_key(path) == key


def test_route_build_key_writes_the_key_and_touches_no_schema(monkeypatch, tmp_path, capsys):
    from insta_save.adapters import notion as notion_mod
    from insta_save.adapters.notion import PageBoundary
    from insta_save.config.routes import Routes

    monkeypatch.setattr(isa, "_load_env", lambda: types.SimpleNamespace(data_dir=str(tmp_path)))
    monkeypatch.setattr(isa, "_load_collections",
                        lambda: types.SimpleNamespace(group_of=lambda c: "G"))
    monkeypatch.setattr(isa, "ensure_schema",
                        lambda env: (_ for _ in ()).throw(AssertionError("schema write")))
    monkeypatch.setattr(isa, "load_routes", lambda: Routes())
    item = {"page_id": "aaaa-bbbb", "source_id": "s", "title": "t", "summary": None,
            "tags": [], "collections": [], "primary_topic": None,
            "knowledge_base": ["kp"], "route_target": None}
    monkeypatch.setattr(notion_mod, "query_by_status",
                        lambda env, status: [item] if status == "Routed" else [])
    monkeypatch.setattr(notion_mod, "query_knowledge_boundaries",
                        lambda env: [PageBoundary("kp", "Page A", "b", None, None)])
    isa.main(["run", "--stage", "route", "--build-key"])
    out = capsys.readouterr().out
    assert (tmp_path / "route-answer-key.json").exists()
    assert "answers: 1" in out and "Page A" in out
    with pytest.raises(SystemExit):
        isa.main(["run", "--stage", "route", "--build-key"])


def test_key_report_finds_ai_items_by_page_id_suffix():
    suffix = route_eval.AI_ITEM_SUFFIXES[0]
    hit = _build([_item(f"38455afd-7055-810e-9b86-{suffix}", kb=["kp-b"])])
    lines = route_eval.key_report(hit)
    assert f"  {suffix}  yes" in lines
    assert f"  {route_eval.AI_ITEM_SUFFIXES[1]}  NO" in lines
