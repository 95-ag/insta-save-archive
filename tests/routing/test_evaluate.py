import types

import pytest

from cli import destinations as dest, isa

from insta_save.routing.notion import PageBoundary
from insta_save.routing.config import Routes
from insta_save.routing import evaluate as route_eval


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
        "relations": {"Topic Pages": list(kb), "Dishes": ["d1"]}, "route_target": target,
    }


def _build(items, **kw):
    kw.setdefault("knowledge_relation", "Topic Pages")
    kw.setdefault("not_boundary_targets", frozenset())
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
    key = route_eval.build_answer_key(
        items,
        pages,
        ROUTES,
        _Cfg(),
        knowledge_relation="Topic Pages",
        not_boundary_targets=frozenset({"Intelligence Database", "My recipes"}),
    )
    assert [k.page_id for k in key] == ["i3"]


def test_without_not_boundary_targets_every_page_is_judged():
    pages = PAGES + [PageBoundary("kp-i", "Intelligence Database", None, None, None)]
    key = route_eval.build_answer_key(
        [_item("i1", kb=["kp-i"])],
        pages,
        ROUTES,
        _Cfg(),
        knowledge_relation="Topic Pages",
        not_boundary_targets=frozenset(),
    )
    assert [k.page_id for k in key] == ["i1"]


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
    from insta_save.routing import notion as route_notion_mod
    from insta_save.routing.notion import PageBoundary
    from insta_save.routing.config import Routes

    monkeypatch.setattr(dest, "_load_env", lambda: types.SimpleNamespace(
        data_dir=str(tmp_path), notion_knowledge_database_id="kdb"))
    monkeypatch.setattr(
        "insta_save.destinations.shared.relation_property",
        lambda env, target, default: "Topic Pages" if target == "kdb" else default,
    )
    monkeypatch.setattr(dest, "_load_collections",
                        lambda: types.SimpleNamespace(group_of=lambda c: "G"))
    monkeypatch.setattr(dest, "ensure_schema",
                        lambda env: (_ for _ in ()).throw(AssertionError("schema write")))
    monkeypatch.setattr(dest, "load_routes", lambda: Routes())
    item = {"page_id": "aaaa-bbbb", "source_id": "s", "title": "t", "summary": None,
            "tags": [], "collections": [], "primary_topic": None,
            "relations": {"Topic Pages": ["kp"]}, "route_target": None}
    monkeypatch.setattr(notion_mod, "query_by_status",
                        lambda env, status: [item] if status == "Routed" else [])
    monkeypatch.setattr(route_notion_mod, "query_knowledge_boundaries",
                        lambda env: [PageBoundary("kp", "Page A", "b", None, None)])
    seen = {}
    real_build = route_eval.build_answer_key

    def spy(*args, **kwargs):
        seen.update(kwargs)
        return real_build(*args, **kwargs)

    monkeypatch.setattr(route_eval, "build_answer_key", spy)
    from insta_save.destinations.biz_research_log.config import IntelConfig
    from insta_save.destinations.recipes.config import RecipeConfig

    monkeypatch.setattr(
        "insta_save.destinations.biz_research_log.config.load_intel_config",
        lambda: IntelConfig(target="I"),
    )
    monkeypatch.setattr(dest, "load_recipes", lambda: RecipeConfig(target="R"))
    isa.main(["run", "--stage", "route", "--build-key"])
    assert seen["not_boundary_targets"] == frozenset({"R", "I"})
    assert seen["knowledge_relation"] == "Topic Pages"
    out = capsys.readouterr().out
    assert (tmp_path / "route-answer-key.json").exists()
    assert "answers: 1" in out and "Page A" in out
    with pytest.raises(SystemExit):
        isa.main(["run", "--stage", "route", "--build-key"])


# ---- scoring ---------------------------------------------------------------------------------

from insta_save.routing.boundary import Decision


def _ki(pid, expected, tag_route, kind):
    return route_eval.KeyItem(pid, f"s-{pid}", f"t-{pid}", None, [], [], None, expected,
                              tag_route, kind)


def _dec(pid, target, reason="why"):
    return Decision(pid, target, False, reason)


def test_score_counts_tag_and_new_hits_per_page():
    key = [_ki("a1", "A", "B", "answer"), _ki("a2", "A", "B", "answer"),
           _ki("c1", "B", "B", "control")]
    report = route_eval.score(key, {"a1": _dec("a1", "A"), "a2": _dec("a2", "B"),
                                    "c1": _dec("c1", "B")})
    assert (report.answer_tag, report.answer_new, report.answer_total) == (0, 1, 2)
    assert (report.control_tag, report.control_new, report.control_total) == (1, 1, 1)
    assert report.per_page["A"] == route_eval.PageScore(0, 1, 2)
    assert report.per_page["B"] == route_eval.PageScore(1, 1, 1)


def _report(answer_tag, answer_new, control_tag, control_new):
    return route_eval.EvalReport(answer_tag, answer_new, control_tag, control_new, 10, 10, {}, [])


def test_ships_requires_answer_gain_and_no_control_loss():
    assert route_eval.ships(_report(0, 5, 10, 10)) is True
    assert route_eval.ships(_report(0, 5, 10, 9)) is False
    assert route_eval.ships(_report(5, 5, 10, 10)) is False


def test_every_wrong_new_route_is_a_miss():
    key = [_ki("a1", "A", "B", "answer"), _ki("c1", "B", "B", "control"),
           _ki("c2", "B", "B", "control")]
    report = route_eval.score(key, {"a1": _dec("a1", "C", "wrong page"),
                                    "c1": _dec("c1", None, "none owns it"),
                                    "c2": _dec("c2", "B")})
    assert [(m.page_id, m.expected, m.new_route, m.reason, m.kind) for m in report.misses] == [
        ("a1", "A", "C", "wrong page", "answer"), ("c1", "B", None, "none owns it", "control")]


def test_evaluate_scores_the_key_and_writes_only_a_report(monkeypatch, tmp_path, capsys):
    from insta_save.routing import notion as route_notion_mod
    from insta_save.routing.notion import PageBoundary
    from insta_save.routing import boundary as route_boundary

    key = [_ki("a1", "A", "B", "answer"), _ki("c1", "B", "B", "control")]
    route_eval.write_answer_key(tmp_path / "route-answer-key.json", key)
    seen = {}

    def fake_check(items, proposals, pages, **kw):
        seen.update(proposals=proposals, model=kw["model"], refuse=kw["refuse"],
                    batch_size=kw.get("batch_size"), keep=kw.get("keep"))
        return {"a1": _dec("a1", "A"), "c1": _dec("c1", "B")}

    monkeypatch.setattr(dest, "_load_env", lambda: types.SimpleNamespace(data_dir=str(tmp_path)))
    run_cfg = types.SimpleNamespace(
        distribute=types.SimpleNamespace(refuse_pages=("Mine",)),
        route=types.SimpleNamespace(model="mdl", batch_size=7))
    monkeypatch.setattr(dest, "_load_run", lambda: run_cfg)
    monkeypatch.setattr(dest, "_load_collections", lambda: None)
    monkeypatch.setattr(dest, "ensure_schema",
                        lambda env: (_ for _ in ()).throw(AssertionError("schema write")))
    monkeypatch.setattr(route_boundary, "check_boundaries", fake_check)
    monkeypatch.setattr(route_notion_mod, "query_knowledge_boundaries",
                        lambda env: [PageBoundary("k", "A", "b", None, None)])
    isa.main(["run", "--stage", "route", "--evaluate"])
    out = capsys.readouterr().out
    assert seen == {"proposals": {"a1": "B", "c1": "B"}, "model": "mdl", "refuse": {"Mine"},
                    "batch_size": 7, "keep": tmp_path / "route-eval" / "failed-reply.txt"}
    assert "tag 0/1 -> boundary 1/1" in out and "\nSHIP\n" in out
    assert len(list((tmp_path / "route-eval").glob("*.json"))) == 1


def test_not_boundary_targets_are_the_recipe_and_research_log_targets(monkeypatch):
    from insta_save.destinations.biz_research_log.config import IntelConfig
    from insta_save.destinations.recipes.config import RecipeConfig

    monkeypatch.setattr(
        "insta_save.destinations.biz_research_log.config.load_intel_config",
        lambda: IntelConfig(target="Log"),
    )
    monkeypatch.setattr(dest, "load_recipes", lambda: RecipeConfig(target="Dishes"))
    assert dest._not_boundary_targets() == frozenset({"Log", "Dishes"})


def test_a_missing_recipes_file_contributes_no_target(monkeypatch):
    from insta_save.destinations.biz_research_log.config import IntelConfig

    def missing():
        raise FileNotFoundError("config/recipes.json")

    monkeypatch.setattr(
        "insta_save.destinations.biz_research_log.config.load_intel_config",
        lambda: IntelConfig(target="Log"),
    )
    monkeypatch.setattr(dest, "load_recipes", missing)
    assert dest._not_boundary_targets() == frozenset({"Log"})


def test_a_malformed_recipes_file_exits_cleanly(monkeypatch):
    from insta_save.destinations.biz_research_log.config import IntelConfig

    def malformed():
        raise ValueError("config/recipes.json: 'target' is required")

    monkeypatch.setattr(
        "insta_save.destinations.biz_research_log.config.load_intel_config",
        lambda: IntelConfig(target="Log"),
    )
    monkeypatch.setattr(dest, "load_recipes", malformed)
    with pytest.raises(SystemExit):
        dest._not_boundary_targets()


def test_a_relation_under_another_name_does_not_place_the_item():
    (k,) = _build([_item("i1", kb=["kp-b"], target="Page A")], knowledge_relation="Dishes")
    assert k.expected == "Page A"


def test_a_missing_relation_name_is_warned_about(caplog):
    with caplog.at_level("WARNING"):
        _build([_item("i1", kb=["kp-b"])], knowledge_relation="Knowledge Base")
    assert "Knowledge Base" in caplog.text


def test_no_warning_when_the_named_relation_is_present(caplog):
    with caplog.at_level("WARNING"):
        _build([_item("i1", kb=["kp-b"])])
    assert caplog.text == ""
