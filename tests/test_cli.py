import json
import types
from pathlib import Path

import pytest
from cli import destinations as dest
from cli.isa import build_parser


def test_run_accepts_mode_and_stage():
    a = build_parser().parse_args(["run", "--mode", "first-time", "--stage", "enrich"])
    assert a.command == "run" and a.mode == "first-time" and a.stage == "enrich"


def test_run_mode_defaults_to_incremental():
    a = build_parser().parse_args(["run"])
    assert a.mode == "incremental" and a.stage is None


def test_invalid_mode_rejected():
    with pytest.raises(SystemExit):
        build_parser().parse_args(["run", "--mode", "bogus"])


def test_invalid_stage_rejected():
    with pytest.raises(SystemExit):
        build_parser().parse_args(["run", "--stage", "teleport"])


def test_subcommands_exist():
    for cmd in (["discover"], ["status"], ["backup", "--restore-check"]):
        assert build_parser().parse_args(cmd).command == cmd[0]


from cli import isa


def test_run_extract_dispatches(monkeypatch):
    calls = {}
    monkeypatch.setattr(isa, "_load_env", lambda: "ENV")
    monkeypatch.setattr(isa, "_load_run", lambda: type("R", (), {"extract": "EX"})())
    monkeypatch.setattr(isa, "_load_collections", lambda: "COLS")
    monkeypatch.setattr(isa, "ensure_schema", lambda env: calls.setdefault("schema", env))
    monkeypatch.setattr(isa, "setup_logging", lambda name: "logpath")

    class _SP:
        def __enter__(self): return self
        def __exit__(self, *a): return False
    monkeypatch.setattr(isa, "StageProgress", lambda title: _SP())

    def _run_stage(env, ex, progress, **kw):
        calls["stage"] = (env, ex, kw)
        return {"extracted": 3, "failed": 0}
    monkeypatch.setattr(isa, "run_extract_stage", _run_stage)

    isa.dispatch_run(type("A", (), {
        "mode": "incremental", "stage": "extract", "group": "Hustling",
        "limit": 5, "reextract": False, "retry_failed": False, "retag": False})())

    assert calls["schema"] == "ENV"
    assert calls["stage"][0] == "ENV" and calls["stage"][1] == "EX"
    assert calls["stage"][2]["group"] == "Hustling" and calls["stage"][2]["limit"] == 5


def test_run_unimplemented_stage_raises():
    with __import__("pytest").raises(SystemExit):
        isa.dispatch_run(type("A", (), {
            "mode": "incremental", "stage": "discover", "group": None,
            "limit": None, "reextract": False, "retry_failed": False, "retag": False,
            "collection": None, "fresh": False, "dry_run": False, "headed": False,
            "confirm_removed": None, "apply": False, "prepare": False})())


def _fake_run():
    import types
    return types.SimpleNamespace(
        enrich=types.SimpleNamespace(backend="claude-code", model="claude-sonnet", effort="medium"),
        output_language="english", char_budget=80000, max_items=15, image_token_budget=120000)


def test_enrich_prepare_requires_group(monkeypatch, capsys):
    import cli.isa as isa
    args = isa.build_parser().parse_args(
        ["run", "--stage", "enrich", "--prepare"])
    try:
        isa.dispatch_run(args)
        assert False, "expected SystemExit"
    except SystemExit as e:
        assert "group" in str(e).lower()


def test_calibrate_requires_group(monkeypatch):
    import cli.isa as isa
    args = isa.build_parser().parse_args(["run", "--stage", "calibrate"])
    try:
        isa.dispatch_run(args)
        assert False, "expected SystemExit"
    except SystemExit as e:
        assert "group" in str(e).lower()


def test_calibrate_invokes_gate_with_group(monkeypatch):
    import cli.isa as isa
    calls = {}
    monkeypatch.setattr(isa, "_load_env", lambda: object())
    monkeypatch.setattr(isa, "_load_run", lambda: type("R", (), {"enrich": type("E", (), {"backend": "claude-p"})()})())
    monkeypatch.setattr(isa, "_load_collections", lambda: object())
    monkeypatch.setattr(isa, "get_backend", lambda name: object())
    monkeypatch.setattr(isa, "setup_logging", lambda name: "logs/calibrate.log")
    monkeypatch.setattr(isa, "run_calibrate_gate",
                        lambda env, run_cfg, *, collections_cfg, backend, group: calls.update(group=group))
    isa.dispatch_run(isa.build_parser().parse_args(["run", "--stage", "calibrate", "--group", "Biz"]))
    assert calls["group"] == "Biz"


class _FakeProgress:
    """Stub StageProgress so the rich live display never runs under pytest."""
    def __enter__(self): return self
    def __exit__(self, *a): return False


def _patch_prepare_path(monkeypatch, prepare_return):
    """Wire the enrich --prepare dispatch path with stubs, prepare() -> prepare_return."""
    import cli.isa as isa
    monkeypatch.setattr(isa, "_load_env", lambda: object())
    monkeypatch.setattr(isa, "_load_run", lambda: _fake_run())
    monkeypatch.setattr(isa, "ensure_schema", lambda env: None)
    monkeypatch.setattr(isa, "load_vocab", lambda: "VOCAB")
    monkeypatch.setattr(isa, "_load_collections", lambda: "COLS")
    monkeypatch.setattr(isa, "setup_logging", lambda name: "log")
    monkeypatch.setattr(isa, "StageProgress", lambda title: _FakeProgress())
    monkeypatch.setattr(isa.enrich, "prepare", lambda *a, **k: prepare_return)
    return isa


def test_enrich_prepare_prints_drained_sentinel_when_empty(monkeypatch, capsys):
    isa = _patch_prepare_path(monkeypatch, prepare_return=0)
    args = isa.build_parser().parse_args(
        ["run", "--stage", "enrich", "--prepare", "--group", "Hustling"])
    isa.dispatch_run(args)
    out = capsys.readouterr().out
    assert "ENRICH_DRAINED group=Hustling lane=text" in out


def test_enrich_prepare_no_sentinel_when_items_left(monkeypatch, capsys):
    isa = _patch_prepare_path(monkeypatch, prepare_return=5)
    args = isa.build_parser().parse_args(
        ["run", "--stage", "enrich", "--prepare", "--group", "Hustling"])
    isa.dispatch_run(args)
    assert "ENRICH_DRAINED" not in capsys.readouterr().out


def test_enrich_apply_calls_stage(monkeypatch):
    import cli.isa as isa
    calls = {}
    monkeypatch.setattr(isa, "_load_env", lambda: object())
    monkeypatch.setattr(isa, "_load_run", lambda: _fake_run())
    monkeypatch.setattr(isa, "ensure_schema", lambda env: None)
    monkeypatch.setattr(isa, "load_vocab", lambda: "VOCAB")
    monkeypatch.setattr(isa, "_load_collections", lambda: "COLS")
    monkeypatch.setattr(isa, "setup_logging", lambda name: "log")
    monkeypatch.setattr(isa, "StageProgress", lambda title: _FakeProgress())
    def _fake_apply(env, *, vocab, model, collections_cfg, progress=None):
        calls["apply"] = (vocab, model, collections_cfg, progress is not None)
        return {"written": 1, "failed": 0}
    monkeypatch.setattr(isa.enrich, "apply", _fake_apply)
    args = isa.build_parser().parse_args(["run", "--stage", "enrich", "--apply"])
    isa.dispatch_run(args)
    assert calls["apply"] == ("VOCAB", "claude-sonnet", "COLS", True)  # collections_cfg + progress passed through


def test_discover_parser_accepts_flags():
    from cli.isa import build_parser
    args = build_parser().parse_args(["discover", "--headed", "--fresh", "--collection", "Dev"])
    assert args.command == "discover" and args.headed and args.fresh and args.collection == "Dev"


def _stub_progress(monkeypatch):
    class _SP:
        def __enter__(self): return self
        def __exit__(self, *a): return False
    monkeypatch.setattr(isa, "StageProgress", lambda title: _SP())


def _det_common(monkeypatch, run_obj):
    monkeypatch.setattr(isa, "_load_env", lambda: type("E", (), {"notion_write_delay": 0.4})())
    monkeypatch.setattr(isa, "_load_run", lambda: run_obj)
    monkeypatch.setattr(isa, "_load_collections", lambda: "COLS")
    monkeypatch.setattr(isa, "ensure_schema", lambda env: None)
    monkeypatch.setattr(isa, "setup_logging", lambda name: "logpath")
    _stub_progress(monkeypatch)


def _det_args(**kw):
    base = {"mode": "incremental", "stage": "deterministic", "group": None, "limit": None,
            "prepare": False, "apply": False, "reextract": False,
            "retry_failed": False, "retag": False, "collection": None}
    base.update(kw)
    return type("A", (), base)()


def test_deterministic_template_dispatches(monkeypatch):
    run_obj = type("R", (), {"deterministic_title_mode": "template",
                             "output_language": "english", "max_items": None})()
    _det_common(monkeypatch, run_obj)
    seen = {}
    import insta_save.stages.deterministic as det
    monkeypatch.setattr(det, "run_deterministic_stage",
                        lambda env, cols, progress, **kw: seen.setdefault("kw", kw) or {"tagged": 2, "skipped_extract_path": 1})
    isa.dispatch_run(_det_args(group="Leisure", limit=5))
    assert seen["kw"] == {"limit": 5, "group": "Leisure", "write_delay": 0.4}


def _llm_run_obj(backend="claude-code"):
    import types
    return types.SimpleNamespace(
        deterministic_title_mode="llm", output_language="english", max_items=None,
        enrich=types.SimpleNamespace(backend=backend, model="m"))


def test_deterministic_llm_requires_prepare_or_apply(monkeypatch):
    # agent-filled backend (claude-code): a step flag is required
    _det_common(monkeypatch, _llm_run_obj())
    with pytest.raises(SystemExit):
        isa.dispatch_run(_det_args())


def test_deterministic_llm_apply_dispatches(monkeypatch):
    _det_common(monkeypatch, _llm_run_obj())
    import insta_save.stages.deterministic as det
    monkeypatch.setattr(det, "apply", lambda env, progress=None: {"written": 3, "failed": 0})
    isa.dispatch_run(_det_args(apply=True))  # no SystemExit = dispatched


def test_deterministic_llm_prepare_requires_group(monkeypatch):
    _det_common(monkeypatch, _llm_run_obj())
    with pytest.raises(SystemExit):
        isa.dispatch_run(_det_args(prepare=True))  # --prepare without --group


def test_deterministic_llm_automated_backend_drains(monkeypatch, capsys):
    import insta_save.stages.deterministic as det
    from insta_save.backends import local_ollama
    _det_common(monkeypatch, _llm_run_obj("local"))
    monkeypatch.setattr(isa, "_load_env", lambda: type("E", (), {"tmp_dir": "tmp"})())
    calls = {"prepare": 0, "fill": 0, "apply": 0}
    batched = iter([1, 0])  # batch once, then drained
    monkeypatch.setattr(det, "prepare", lambda *a, **k: calls.__setitem__("prepare", calls["prepare"] + 1)
                        or {"batched": next(batched), "finalized_template": 0})
    monkeypatch.setattr(local_ollama, "fill",
                        lambda env, run_cfg, enrich_dir: calls.__setitem__("fill", calls["fill"] + 1))
    monkeypatch.setattr(det, "apply", lambda env, progress=None: calls.__setitem__("apply", calls["apply"] + 1)
                        or {"written": 1, "failed": 0})
    isa.dispatch_run(_det_args(group="Leisure"))
    assert calls == {"prepare": 2, "fill": 1, "apply": 1}
    assert "DETERMINISTIC_DRAINED group=Leisure" in capsys.readouterr().out


def _fake_run_backend(backend):
    import types
    return types.SimpleNamespace(
        enrich=types.SimpleNamespace(backend=backend, model="m", effort="medium",
                                     api_mode="sync"),
        output_language="english", char_budget=80000, max_items=15, image_token_budget=120000)


def test_enrich_vision_lane_rejects_non_vision_backend(monkeypatch):
    import cli.isa as isa
    monkeypatch.setattr(isa, "_load_env", lambda: object())
    monkeypatch.setattr(isa, "_load_run", lambda: _fake_run_backend("local"))
    monkeypatch.setattr(isa, "ensure_schema", lambda env: None)
    args = isa.build_parser().parse_args(
        ["run", "--stage", "enrich", "--prepare", "--group", "G", "--lane", "vision"])
    with pytest.raises(SystemExit) as e:
        isa.dispatch_run(args)
    assert "vision-capable" in str(e.value)


def test_enrich_automated_backend_drains(monkeypatch, capsys):
    import types
    import cli.isa as isa
    from insta_save.backends import base, local_ollama

    env = types.SimpleNamespace(tmp_dir="tmp")
    monkeypatch.setattr(isa, "_load_env", lambda: env)
    monkeypatch.setattr(isa, "_load_run", lambda: _fake_run_backend("local"))
    monkeypatch.setattr(isa, "ensure_schema", lambda env: None)
    monkeypatch.setattr(isa, "load_vocab", lambda: "VOCAB")
    monkeypatch.setattr(isa, "_load_collections", lambda: "COLS")
    monkeypatch.setattr(isa, "setup_logging", lambda name: "log")
    monkeypatch.setattr(isa, "StageProgress", lambda title: _FakeProgress())

    calls = {"prepare": 0, "fill": 0, "apply": 0}
    counts = iter([2, 0])  # batch once, then drained
    # The drain confirms an empty prepare before believing it; no need to wait in a test.
    monkeypatch.setattr(isa.enrich, "_DRAIN_RECHECK_SECONDS", 0)

    def _prepare(*a, **k):
        calls["prepare"] += 1
        return next(counts, 0)
    monkeypatch.setattr(isa.enrich, "prepare", _prepare)
    monkeypatch.setattr(local_ollama, "fill",
                        lambda env, run_cfg, enrich_dir: calls.__setitem__("fill", calls["fill"] + 1)
                        or base.FillResult(filled=2, failed=0))
    monkeypatch.setattr(isa.enrich, "apply",
                        lambda env, **k: calls.__setitem__("apply", calls["apply"] + 1)
                        or {"written": 2, "failed": 0})

    args = isa.build_parser().parse_args(
        ["run", "--stage", "enrich", "--group", "Hustling"])
    isa.dispatch_run(args)

    # 3 prepares: the batch, the empty result, and the confirmation that the lane
    # really is empty — a lagging query is not proof on its own.
    assert calls == {"prepare": 3, "fill": 1, "apply": 1}
    assert "ENRICH_DRAINED group=Hustling lane=text" in capsys.readouterr().out


def test_enrich_automated_backend_stops_on_no_progress(monkeypatch, capsys):
    import types
    import cli.isa as isa
    from insta_save.backends import base, local_ollama

    env = types.SimpleNamespace(tmp_dir="tmp")
    monkeypatch.setattr(isa, "_load_env", lambda: env)
    monkeypatch.setattr(isa, "_load_run", lambda: _fake_run_backend("local"))
    monkeypatch.setattr(isa, "ensure_schema", lambda env: None)
    monkeypatch.setattr(isa, "load_vocab", lambda: "VOCAB")
    monkeypatch.setattr(isa, "_load_collections", lambda: "COLS")
    monkeypatch.setattr(isa, "setup_logging", lambda name: "log")
    monkeypatch.setattr(isa, "StageProgress", lambda title: _FakeProgress())

    calls = {"prepare": 0, "fill": 0, "apply": 0}

    def _prepare(*a, **k):
        calls["prepare"] += 1
        return 2  # never drains: items stay Extracted because apply writes nothing
    monkeypatch.setattr(isa.enrich, "prepare", _prepare)
    monkeypatch.setattr(local_ollama, "fill",
                        lambda env, run_cfg, enrich_dir: calls.__setitem__("fill", calls["fill"] + 1)
                        or base.FillResult(filled=0, failed=2))
    monkeypatch.setattr(isa.enrich, "apply",
                        lambda env, **k: calls.__setitem__("apply", calls["apply"] + 1)
                        or {"written": 0, "failed": 2})

    args = isa.build_parser().parse_args(
        ["run", "--stage", "enrich", "--group", "Hustling"])
    isa.dispatch_run(args)

    # The guard breaks after one zero-progress apply: prepare runs exactly once.
    assert calls == {"prepare": 1, "fill": 1, "apply": 1}
    assert "no items applied for group Hustling" in capsys.readouterr().out


def test_enrich_status_prints_remaining(monkeypatch, capsys):
    import cli.isa as isa
    from insta_save.backends import cowork
    monkeypatch.setattr(isa, "_load_env", lambda: object())
    monkeypatch.setattr(isa, "_load_run", lambda: _fake_run_backend("local"))
    monkeypatch.setattr(isa, "ensure_schema", lambda env: None)
    monkeypatch.setattr(isa, "_load_collections", lambda: "COLS")
    monkeypatch.setattr(cowork, "status", lambda env, cols, group: 7)
    args = isa.build_parser().parse_args(
        ["run", "--stage", "enrich", "--status", "--group", "Hustling"])
    isa.dispatch_run(args)
    assert "Hustling: 7 enrichable remaining" in capsys.readouterr().out


def test_enrich_lane_arg_defaults_to_none_meaning_all_lanes():
    from cli.isa import build_parser
    args = build_parser().parse_args(["run", "--stage", "enrich", "--prepare", "--group", "G"])
    assert args.lane is None
    args2 = build_parser().parse_args(
        ["run", "--stage", "enrich", "--prepare", "--group", "G", "--lane", "vision"])
    assert args2.lane == "vision"


class _FakeProgress2:
    def __enter__(self): return self
    def __exit__(self, *a): return False


def _route_common(monkeypatch):
    """Patch everything dispatch_run needs for the route branch except run_route_stage."""
    import insta_save.routing.stage as route_mod
    monkeypatch.setattr(dest, "_load_env", lambda: type("E", (), {"notion_write_delay": 0.4})())
    monkeypatch.setattr(dest, "_load_collections", lambda: "COLS")
    monkeypatch.setattr(dest, "_load_run", lambda: None)  # route reads run.json for the flag
    monkeypatch.setattr(dest, "ensure_schema", lambda env: None)
    monkeypatch.setattr(dest, "setup_logging", lambda name: "logpath")
    monkeypatch.setattr(dest, "StageProgress", lambda title: _FakeProgress2())
    monkeypatch.setattr(dest, "load_routes", lambda: [])
    return route_mod


def test_route_dispatches_with_group(monkeypatch):
    route_mod = _route_common(monkeypatch)
    calls = {}
    def _fake_run_route(env, routes, collections_cfg, progress, *, limit=None, group=None, source_id=None, run_cfg=None, boundary_check=False,
                        dry_run=False, write_delay=0.0):
        calls["kwargs"] = {"limit": limit, "group": group, "dry_run": dry_run}
        return {"routed": 3, "unrouted": 1, "failed": 0}
    monkeypatch.setattr(route_mod, "run_route_stage", _fake_run_route)

    args = isa.build_parser().parse_args(["run", "--stage", "route", "--group", "Biz"])
    isa.dispatch_run(args)

    assert calls["kwargs"]["group"] == "Biz"
    assert calls["kwargs"]["dry_run"] is False


def test_route_passes_source_id(monkeypatch):
    route_mod = _route_common(monkeypatch)
    calls = {}

    def _fake_run_route(env, routes, collections_cfg, progress, *, limit=None, group=None,
                        source_id=None, run_cfg=None, dry_run=False, write_delay=0.0,
                        boundary_check=False):
        calls["source_id"] = source_id
        return {"routed": 1, "unrouted": 0, "failed": 0}

    monkeypatch.setattr(route_mod, "run_route_stage", _fake_run_route)
    args = isa.build_parser().parse_args(["run", "--stage", "route", "--source-id", "ABC"])
    isa.dispatch_run(args)
    assert calls["source_id"] == "ABC"


def test_route_dispatches_dry_run(monkeypatch):
    route_mod = _route_common(monkeypatch)
    calls = {}
    def _fake_run_route(env, routes, collections_cfg, progress, *, limit=None, group=None, source_id=None, run_cfg=None, boundary_check=False,
                        dry_run=False, write_delay=0.0):
        calls["kwargs"] = {"limit": limit, "group": group, "dry_run": dry_run}
        return {"routed": 0, "unrouted": 2, "failed": 0}
    monkeypatch.setattr(route_mod, "run_route_stage", _fake_run_route)

    args = isa.build_parser().parse_args(["run", "--stage", "route", "--dry-run"])
    isa.dispatch_run(args)

    assert calls["kwargs"]["dry_run"] is True


def test_route_boundary_check_is_off_unless_the_flag_is_given(monkeypatch):
    route_mod = _route_common(monkeypatch)
    seen = []
    monkeypatch.setattr(route_mod, "run_route_stage",
                        lambda *a, **k: seen.append(k["boundary_check"]) or {"routed": 0})
    for argv in (["run", "--stage", "route"], ["run", "--stage", "route", "--boundary-check"]):
        isa.main(argv)
    assert seen == [False, True]


def test_reroute_passes_the_boundary_check_flag(monkeypatch):
    route_mod = _route_common(monkeypatch)
    seen = []
    monkeypatch.setattr(route_mod, "run_reroute_stage",
                        lambda *a, **k: seen.append(k["boundary_check"]) or {"moves": {}})
    isa.dispatch_run(isa.build_parser().parse_args(
        ["run", "--stage", "route", "--reroute", "--boundary-check", "--dry-run"]))
    assert seen == [True]


def test_a_refused_boundary_replay_exits_with_its_message(monkeypatch):
    route_mod = _route_common(monkeypatch)

    def refuse(*a, **k):
        raise RuntimeError("no boundary dry run to replay — run it again with --dry-run")

    monkeypatch.setattr(route_mod, "run_route_stage", refuse)
    with pytest.raises(SystemExit, match="--dry-run"):
        isa.dispatch_run(isa.build_parser().parse_args(
            ["run", "--stage", "route", "--boundary-check"]))


def test_route_reroute_dispatches_to_reroute_stage_not_route_stage(monkeypatch, capsys):
    route_mod = _route_common(monkeypatch)
    monkeypatch.setattr(route_mod, "run_route_stage",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("wrong stage fn")))
    calls = {}

    def _fake_run_reroute(env, routes, collections_cfg, progress, *, limit=None, group=None, source_id=None, run_cfg=None, boundary_check=False,
                          dry_run=False, write_delay=0.0):
        calls["kwargs"] = {"limit": limit, "group": group, "dry_run": dry_run}
        return {"rerouted": 2, "unrouted": 1, "unchanged": 3, "failed": 0,
                "moves": {("Old", "New"): 2, ("Old", None): 1}}
    monkeypatch.setattr(route_mod, "run_reroute_stage", _fake_run_reroute)

    args = isa.build_parser().parse_args(
        ["run", "--stage", "route", "--reroute", "--group", "Biz", "--limit", "5"])
    isa.dispatch_run(args)

    assert calls["kwargs"]["dry_run"] is False
    assert calls["kwargs"]["limit"] == 5
    assert calls["kwargs"]["group"] == "Biz"
    out = capsys.readouterr().out
    assert "2 rerouted" in out and "1 back to Tagged" in out and "3 unchanged" in out
    assert "Old → New : 2" in out
    assert "Old → Tagged : 1" in out


def test_route_reroute_summary_includes_failed_when_nonzero(monkeypatch, capsys):
    route_mod = _route_common(monkeypatch)
    monkeypatch.setattr(route_mod, "run_reroute_stage",
                        lambda *a, **k: {"rerouted": 1, "unrouted": 0, "unchanged": 0,
                                         "failed": 2, "moves": {}})
    args = isa.build_parser().parse_args(["run", "--stage", "route", "--reroute"])
    isa.dispatch_run(args)
    assert "2 failed" in capsys.readouterr().out


def test_route_reroute_summary_omits_failed_when_zero(monkeypatch, capsys):
    route_mod = _route_common(monkeypatch)
    monkeypatch.setattr(route_mod, "run_reroute_stage",
                        lambda *a, **k: {"rerouted": 1, "unrouted": 0, "unchanged": 0,
                                         "failed": 0, "moves": {}})
    args = isa.build_parser().parse_args(["run", "--stage", "route", "--reroute"])
    isa.dispatch_run(args)
    assert "failed" not in capsys.readouterr().out


def test_route_reroute_summary_includes_skipped_stale_when_nonzero(monkeypatch, capsys):
    route_mod = _route_common(monkeypatch)
    monkeypatch.setattr(route_mod, "run_reroute_stage",
                        lambda *a, **k: {"rerouted": 0, "unrouted": 0, "unchanged": 0,
                                         "skipped_stale": 3, "failed": 0, "moves": {}})
    args = isa.build_parser().parse_args(["run", "--stage", "route", "--reroute"])
    isa.dispatch_run(args)
    assert "3 skipped (stale)" in capsys.readouterr().out


def test_route_reroute_summary_formats_missing_previous_target_as_none_marker(monkeypatch, capsys):
    route_mod = _route_common(monkeypatch)
    monkeypatch.setattr(route_mod, "run_reroute_stage",
                        lambda *a, **k: {"rerouted": 0, "unrouted": 1, "unchanged": 0,
                                         "failed": 0, "moves": {(None, "NewDB"): 1}})
    args = isa.build_parser().parse_args(["run", "--stage", "route", "--reroute"])
    isa.dispatch_run(args)
    out = capsys.readouterr().out
    assert "(none) → NewDB : 1" in out
    assert "None → NewDB" not in out


def test_route_reroute_dry_run_marks_summary(monkeypatch, capsys):
    route_mod = _route_common(monkeypatch)
    calls = {}

    def _fake_run_reroute(env, routes, collections_cfg, progress, *, limit=None, group=None, source_id=None, run_cfg=None, boundary_check=False,
                          dry_run=False, write_delay=0.0):
        calls["kwargs"] = {"dry_run": dry_run}
        return {"rerouted": 0, "unrouted": 0, "unchanged": 0, "failed": 0, "moves": {}}
    monkeypatch.setattr(route_mod, "run_reroute_stage", _fake_run_reroute)

    args = isa.build_parser().parse_args(["run", "--stage", "route", "--reroute", "--dry-run"])
    isa.dispatch_run(args)

    assert calls["kwargs"]["dry_run"] is True
    assert "(dry-run)" in capsys.readouterr().out


def test_route_summary_prints_the_decided_by_breakdown_when_routed(monkeypatch, capsys):
    route_mod = _route_common(monkeypatch)
    monkeypatch.setattr(route_mod, "run_route_stage",
                        lambda *a, **k: {"routed": 2, "unrouted": 1, "failed": 0,
                                         "decided_by": {"primary": 1, "order": 1}})
    args = isa.build_parser().parse_args(["run", "--stage", "route"])
    isa.dispatch_run(args)
    out = capsys.readouterr().out
    assert "decided by primary topic: 1" in out and "by rule order: 1" in out


def test_route_summary_omits_the_decided_by_breakdown_when_nothing_routed(monkeypatch, capsys):
    route_mod = _route_common(monkeypatch)
    monkeypatch.setattr(route_mod, "run_route_stage",
                        lambda *a, **k: {"routed": 0, "unrouted": 3, "failed": 0,
                                         "decided_by": {"primary": 0, "order": 0}})
    args = isa.build_parser().parse_args(["run", "--stage", "route"])
    isa.dispatch_run(args)
    out = capsys.readouterr().out
    assert "decided by primary topic" not in out


def test_route_without_reroute_still_uses_route_stage(monkeypatch):
    """--reroute defaults to False; a plain route run must not call run_reroute_stage."""
    route_mod = _route_common(monkeypatch)
    monkeypatch.setattr(route_mod, "run_reroute_stage",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("wrong stage fn")))
    monkeypatch.setattr(route_mod, "run_route_stage",
                        lambda *a, **k: {"routed": 1, "unrouted": 0, "failed": 0})

    args = isa.build_parser().parse_args(["run", "--stage", "route"])
    isa.dispatch_run(args)


# ---------------------------------------------------------------------------
# backup CLI tests
# ---------------------------------------------------------------------------

def _patch_backup_common(monkeypatch, tmp_dir):
    """Patch the common scaffolding for the backup command."""
    import types
    import insta_save.helpers.backup as backup_mod

    env = types.SimpleNamespace(tmp_dir=tmp_dir, data_dir=tmp_dir)
    monkeypatch.setattr(isa, "_load_env", lambda: env)
    monkeypatch.setattr(isa, "_load_collections", lambda: "COLS")
    monkeypatch.setattr(isa, "setup_logging", lambda name: "logpath")
    return env, backup_mod


def test_backup_command_calls_backup_and_prints_path(monkeypatch, tmp_path, capsys):
    """isa backup → calls backup() and prints the written path."""
    env, _ = _patch_backup_common(monkeypatch, str(tmp_path))

    written_path = tmp_path / "backups" / "notion-20260616_120000.json"
    calls = {}

    def _fake_backup(env_arg, *, out_dir, ts):
        calls["args"] = (env_arg, str(out_dir), ts)
        written_path.parent.mkdir(parents=True, exist_ok=True)
        written_path.write_text('{"snapshot_ts":"t","count":5,"pages":[]}', encoding="utf-8")
        return written_path

    # Patch at the isa module level (isa imports backup at module load time)
    monkeypatch.setattr(isa, "backup", _fake_backup)

    import types as _types

    _args = _types.SimpleNamespace(command="backup", restore_check=False)

    class _FakeParser:
        def parse_args(self, argv=None):
            return _args

    monkeypatch.setattr(isa, "build_parser", lambda: _FakeParser())

    isa.main()

    out = capsys.readouterr().out
    assert "backup" in out.lower() or str(written_path) in out or "notion-" in out
    assert calls  # backup() was called


def test_backup_writes_under_data_dir(monkeypatch, tmp_path):
    env, _ = _patch_backup_common(monkeypatch, str(tmp_path / "t"))
    env.data_dir = str(tmp_path / "d")
    seen = {}

    def _fake_backup(env_arg, *, out_dir, ts):
        seen["out_dir"] = Path(out_dir)
        written = Path(out_dir) / "notion-x.json"
        written.parent.mkdir(parents=True, exist_ok=True)
        written.write_text('{"snapshot_ts":"t","count":0,"pages":[]}', encoding="utf-8")
        return written

    monkeypatch.setattr(isa, "backup", _fake_backup)
    monkeypatch.setattr(
        isa,
        "build_parser",
        lambda: type(
            "P",
            (),
            {
                "parse_args": lambda self, argv=None: types.SimpleNamespace(
                    command="backup", restore_check=False
                )
            },
        )(),
    )
    isa.main()
    assert seen["out_dir"] == tmp_path / "d" / "backups"


def test_backup_command_restore_check_ok(monkeypatch, tmp_path, capsys):
    """isa backup --restore-check → calls restore_check on newest file, prints OK."""
    env, _ = _patch_backup_common(monkeypatch, str(tmp_path))

    # Pre-create a backup file so newest-file lookup finds it
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir(parents=True)
    backup_file = backup_dir / "notion-20260616_120000.json"
    backup_file.write_text('{"snapshot_ts":"t","count":2,"pages":[]}', encoding="utf-8")

    calls = {}

    def _fake_restore_check(env_arg, path, collections_cfg):
        calls["args"] = (env_arg, path, collections_cfg)
        return {"ok": True, "count": 2, "mismatches": []}

    # Patch at the isa module level (isa imports restore_check at module load time)
    monkeypatch.setattr(isa, "restore_check", _fake_restore_check)

    import types as _types

    _args = _types.SimpleNamespace(command="backup", restore_check=True)

    class _FakeParser:
        def parse_args(self, argv=None):
            return _args

    monkeypatch.setattr(isa, "build_parser", lambda: _FakeParser())

    isa.main()

    out = capsys.readouterr().out
    assert "ok" in out.lower() or "2" in out
    assert calls  # restore_check() was called


def test_backup_command_restore_check_mismatch(monkeypatch, tmp_path, capsys):
    """isa backup --restore-check → prints mismatch summary when ok=False."""
    env, _ = _patch_backup_common(monkeypatch, str(tmp_path))

    backup_dir = tmp_path / "backups"
    backup_dir.mkdir(parents=True)
    backup_file = backup_dir / "notion-20260616_120000.json"
    backup_file.write_text('{"snapshot_ts":"t","count":2,"pages":[]}', encoding="utf-8")

    def _fake_restore_check(env_arg, path, collections_cfg):
        return {"ok": False, "count": 2, "mismatches": ["count delta: backup=2 live=3"]}

    monkeypatch.setattr(isa, "restore_check", _fake_restore_check)

    import types as _types

    _args = _types.SimpleNamespace(command="backup", restore_check=True)

    class _FakeParser:
        def parse_args(self, argv=None):
            return _args

    monkeypatch.setattr(isa, "build_parser", lambda: _FakeParser())

    isa.main()

    out = capsys.readouterr().out
    assert "mismatch" in out.lower() or "delta" in out.lower() or "2" in out


# ---------------------------------------------------------------------------
# status CLI tests
# ---------------------------------------------------------------------------

def _fake_status_rows():
    return [
        {"group": "Hustling", "Imported": 2, "Queued": 0, "Extracted": 1,
         "Tagged": 3, "Routed": 0, "Failed": 0, "remaining": 3},
        {"group": "Biz", "Imported": 1, "Queued": 1, "Extracted": 0,
         "Tagged": 0, "Routed": 0, "Failed": 1, "remaining": 2},
        {"group": "TOTAL", "Imported": 3, "Queued": 1, "Extracted": 1,
         "Tagged": 3, "Routed": 0, "Failed": 1, "remaining": 5},
    ]


def _patch_status_common(monkeypatch):
    import types
    env = types.SimpleNamespace()
    monkeypatch.setattr(isa, "_load_env", lambda: env)
    monkeypatch.setattr(isa, "_load_collections", lambda: "COLS")
    monkeypatch.setattr(isa, "setup_logging", lambda name: "log")
    return env


def test_status_command_calls_build_status_and_prints_table(monkeypatch, capsys):
    _patch_status_common(monkeypatch)
    monkeypatch.setattr(isa, "build_status", lambda env, cols: _fake_status_rows())

    import types as _types
    _args = _types.SimpleNamespace(command="status", retry_failed=False)

    class _FakeParser:
        def parse_args(self, argv=None):
            return _args

    monkeypatch.setattr(isa, "build_parser", lambda: _FakeParser())
    isa.main()

    out = capsys.readouterr().out
    assert "Hustling" in out
    assert "Biz" in out
    assert "TOTAL" in out


def test_status_table_columns_include_distributed_and_misrouted():
    assert isa._STATUS_COLS == (
        "Imported", "Queued", "Extracted", "Tagged", "Routed",
        "Distributed", "Misrouted", "Failed", "remaining",
    )


def test_status_table_prints_distributed_and_misrouted_counts(monkeypatch, capsys):
    monkeypatch.setenv("COLUMNS", "200")
    row = {"group": "TOTAL", "Imported": 0, "Queued": 0, "Extracted": 0, "Tagged": 0,
           "Routed": 0, "Distributed": 41, "Misrouted": 17, "Failed": 0, "remaining": 0}
    isa._print_status_table([row])
    out = capsys.readouterr().out
    assert "Distributed" in out and "Misrouted" in out
    assert "41" in out and "17" in out


def test_status_retry_failed_calls_retry_and_prints_summary(monkeypatch, capsys):
    _patch_status_common(monkeypatch)
    monkeypatch.setattr(isa, "_retry_failed",
                        lambda env: {"requeued": 3, "to_extracted": 2, "to_queued": 1})

    import types as _types
    _args = _types.SimpleNamespace(command="status", retry_failed=True)

    class _FakeParser:
        def parse_args(self, argv=None):
            return _args

    monkeypatch.setattr(isa, "build_parser", lambda: _FakeParser())
    isa.main()

    out = capsys.readouterr().out
    assert "3" in out  # requeued count
    assert "Extracted" in out
    assert "Queued" in out


def test_status_parser_accepts_retry_failed():
    args = build_parser().parse_args(["status", "--retry-failed"])
    assert args.command == "status"
    assert args.retry_failed is True


def test_status_parser_retry_failed_defaults_false():
    args = build_parser().parse_args(["status"])
    assert args.retry_failed is False


def test_backup_command_restore_check_no_file(monkeypatch, tmp_path, capsys):
    """isa backup --restore-check with no backup file → prints clear message, no crash."""
    import insta_save.helpers.backup as backup_mod

    env, _ = _patch_backup_common(monkeypatch, str(tmp_path))
    # No backup file created — directory doesn't exist

    import types as _types

    _args = _types.SimpleNamespace(command="backup", restore_check=True)

    class _FakeParser:
        def parse_args(self, argv=None):
            return _args

    monkeypatch.setattr(isa, "build_parser", lambda: _FakeParser())

    # Should not crash
    isa.main()

    out = capsys.readouterr().out
    assert "no backup" in out.lower() or "not found" in out.lower() or "backup" in out.lower()


# ---------------------------------------------------------------------------
# Mode dispatch (isa run --mode first-time / incremental, no --stage)
# ---------------------------------------------------------------------------

import types as _types_mod
from insta_save.orchestrator.sequence import GroupStep, Plan


def _make_plan(action="done", automated=True, next_action_idx=None):
    """Build a minimal Plan for testing."""
    step = GroupStep(group="TestG", action=action, automated=automated,
                     detail=f"{action} detail")
    done = action == "done"
    return Plan(steps=[step], next_action=None if done else step, done=done)


def _patch_mode_dispatch(monkeypatch, plan, mode="first-time", dry_run=False):
    """Patch all I/O so _dispatch_mode runs without real Notion/FS calls.

    Returns the calls dict (records mode/dry_run passed to run_pipeline).
    """
    import insta_save.orchestrator.pipeline as pipeline_mod

    calls = {}

    env = _types_mod.SimpleNamespace(tmp_dir="tmp", notion_write_delay=0.0, ig_username="testuser")
    run_cfg = _types_mod.SimpleNamespace(
        enrich=_types_mod.SimpleNamespace(backend="claude-code", model="m", effort="medium"),
        output_language="english", char_budget=80000, max_items=15,
        guardrails_max_items_per_run=None, guardrails_max_spend_usd=None,
    )
    backend = _types_mod.SimpleNamespace(AUTOMATED=False, NAME="claude-code",
                                         VISION_CAPABLE=False,
                                         batch_budgets=lambda r: None)

    monkeypatch.setattr(isa, "_load_env", lambda: env)
    monkeypatch.setattr(isa, "_load_run", lambda: run_cfg)
    monkeypatch.setattr(isa, "_load_collections", lambda: "COLS")
    monkeypatch.setattr(isa, "load_vocab", lambda: "VOCAB")
    monkeypatch.setattr(isa, "get_backend", lambda name: backend)
    monkeypatch.setattr(isa, "load_routes", lambda: _types_mod.SimpleNamespace(
        by_tag=[], by_collection={}, by_group={}))
    monkeypatch.setattr(isa, "setup_logging", lambda name: "logs/run-20260101_000000.log")
    monkeypatch.setattr(isa, "preflight", lambda env, run_cfg, stages: None)
    monkeypatch.setattr(isa, "build_status",
                        lambda env, cols: [{"group": "TOTAL", "remaining": 5}])
    monkeypatch.setattr(isa, "ensure_run_json", lambda *a, **k: None)
    monkeypatch.setattr(isa, "run_config_gate", lambda run_cfg, **k: run_cfg)
    monkeypatch.setattr(isa, "_has_collections", lambda: True)   # warm path by default
    monkeypatch.setattr(isa, "ensure_schema", lambda env: calls.setdefault("schema", env))

    # _dispatch_mode now calls run_pipeline via a function-local import.
    # Patch the attribute on the pipeline module so the local import picks it up.
    def _fake_pipeline(env, run_cfg, cols, vocab, backend, routes, *,
                       mode, dry_run=False, select_mode="inline",
                       ig_username=None, headed=False, fresh=False,
                       progress_factory=None):
        calls["mode"] = mode
        calls["dry_run"] = dry_run
        calls["select_mode"] = select_mode
        calls["fresh"] = fresh
        calls["cols"] = cols
        return plan

    monkeypatch.setattr(pipeline_mod, "run_pipeline", _fake_pipeline)

    args = isa.build_parser().parse_args(
        ["run", "--mode", mode] + (["--dry-run"] if dry_run else []))
    return args, calls


def test_mode_first_time_dispatches_run_pipeline(monkeypatch, capsys):
    plan = _make_plan("done")
    args, calls = _patch_mode_dispatch(monkeypatch, plan, mode="first-time")
    isa._dispatch_mode(args)
    assert calls.get("mode") == "first-time"
    assert "All groups complete" in capsys.readouterr().out


def test_mode_run_ensures_the_schema_but_a_dry_run_does_not(monkeypatch):
    plan = _make_plan("done")
    args, calls = _patch_mode_dispatch(monkeypatch, plan, mode="incremental")
    isa._dispatch_mode(args)
    assert "schema" in calls
    args, calls = _patch_mode_dispatch(monkeypatch, plan, mode="incremental", dry_run=True)
    isa._dispatch_mode(args)
    assert "schema" not in calls


@pytest.mark.parametrize("argv", [["run", "--add-columns"],
                                  ["run", "--add-columns", "--stage", "route"],
                                  ["run", "--add-columns", "--mode", "first-time"]])
def test_setup_is_refused_outside_the_destination_stages(argv):
    with pytest.raises(SystemExit, match="--add-columns: only with"):
        isa.main(argv)


def test_mode_incremental_dispatches_run_pipeline(monkeypatch, capsys):
    plan = _make_plan("done")
    args, calls = _patch_mode_dispatch(monkeypatch, plan, mode="incremental")
    isa._dispatch_mode(args)
    assert calls.get("mode") == "incremental"
    assert "All groups complete" in capsys.readouterr().out


def test_load_collections_error_exits_cleanly(monkeypatch):
    """When collections.json can't load on a non-cold run (incremental, or a corrupt file),
    exit with the actionable message — not an uncaught RuntimeError traceback."""
    import pytest
    plan = _make_plan("done")
    args, _ = _patch_mode_dispatch(monkeypatch, plan, mode="incremental")

    def _raise():
        raise RuntimeError("Collections config not found: config/collections.json\n"
                           "Build it with `isa discover` (see README.md).")
    monkeypatch.setattr(isa, "_load_collections", _raise)
    with pytest.raises(SystemExit) as exc:
        isa._dispatch_mode(args)
    assert "isa discover" in str(exc.value)


def test_first_time_cold_start_bootstraps(monkeypatch):
    """A first-time real run with no collections.json proceeds (the pipeline's front-fold
    discover builds it): it must NOT load collections or run the pre-run guardrail, and it
    passes collections_cfg=None to run_pipeline."""
    plan = _make_plan("done")
    args, calls = _patch_mode_dispatch(monkeypatch, plan, mode="first-time")
    monkeypatch.setattr(isa, "_has_collections", lambda: False)   # cold

    def _boom(*a, **k):
        raise AssertionError("must not be called on a cold start")
    monkeypatch.setattr(isa, "_load_collections", _boom)
    monkeypatch.setattr(isa, "build_status", _boom)               # guardrail skipped

    isa._dispatch_mode(args)
    assert calls["mode"] == "first-time"
    assert calls["cols"] is None


def test_mode_dry_run_passes_through(monkeypatch, capsys):
    plan = _make_plan("done")
    args, calls = _patch_mode_dispatch(monkeypatch, plan, mode="first-time", dry_run=True)
    isa._dispatch_mode(args)
    assert calls.get("dry_run") is True


def test_mode_prints_calibrate_gate(monkeypatch, capsys):
    """When the plan next_action is a calibrate gate, prints the inline-gate hint."""
    plan = _make_plan("calibrate", automated=False)
    args, calls = _patch_mode_dispatch(monkeypatch, plan, mode="first-time")
    isa._dispatch_mode(args)
    out = capsys.readouterr().out
    assert "calibrate gate runs inline" in out
    assert "calibrate" in out.lower()
    assert "TestG" in out


def test_mode_prints_agent_enrich_gate(monkeypatch, capsys):
    """When the plan next_action is a non-automated enrich step, prints the prepare hint."""
    plan = _make_plan("enrich", automated=False)
    args, calls = _patch_mode_dispatch(monkeypatch, plan, mode="first-time")
    isa._dispatch_mode(args)
    out = capsys.readouterr().out
    assert "NEXT (manual)" in out
    assert "enrich" in out.lower()
    assert "TestG" in out


def test_mode_calls_preflight(monkeypatch):
    """preflight is called before the sequencer."""
    plan = _make_plan("done")
    calls = {}
    args, _ = _patch_mode_dispatch(monkeypatch, plan, mode="incremental")
    monkeypatch.setattr(isa, "preflight",
                        lambda env, run_cfg, stages: calls.__setitem__("preflight", stages))
    isa._dispatch_mode(args)
    assert "preflight" in calls
    assert "extract" in calls["preflight"]
    assert "enrich" in calls["preflight"]


def test_first_time_runs_config_gate(monkeypatch, capsys):
    plan = _make_plan("done")
    args, calls = _patch_mode_dispatch(monkeypatch, plan, mode="first-time")
    gate = {"n": 0}
    monkeypatch.setattr(isa, "ensure_run_json", lambda *a, **k: None)
    def _fake_gate(run_cfg, **k):
        gate["n"] += 1
        return run_cfg
    monkeypatch.setattr(isa, "run_config_gate", _fake_gate)
    isa._dispatch_mode(args)
    assert gate["n"] == 1


def test_incremental_skips_config_gate(monkeypatch, capsys):
    plan = _make_plan("done")
    args, calls = _patch_mode_dispatch(monkeypatch, plan, mode="incremental")
    gate = {"n": 0}
    monkeypatch.setattr(isa, "ensure_run_json", lambda *a, **k: None)
    monkeypatch.setattr(isa, "run_config_gate",
                        lambda run_cfg, **k: gate.update(n=gate["n"] + 1) or run_cfg)
    isa._dispatch_mode(args)
    assert gate["n"] == 0


def test_mode_calls_guardrail_check(monkeypatch):
    """check_item_cap is called with the remaining count from build_status."""
    plan = _make_plan("done")
    calls = {}
    args, _ = _patch_mode_dispatch(monkeypatch, plan, mode="first-time")
    monkeypatch.setattr(isa.guardrails, "check_item_cap",
                        lambda planned, run_cfg: calls.__setitem__("planned", planned))
    isa._dispatch_mode(args)
    # build_status mock returns remaining=5 for TOTAL
    assert calls.get("planned") == 5


def test_mode_usage_reminder_printed_for_session_backend(monkeypatch, capsys):
    """usage_reminder output is printed when the backend is session-based."""
    plan = _make_plan("done")
    args, _ = _patch_mode_dispatch(monkeypatch, plan, mode="first-time")
    monkeypatch.setattr(isa.guardrails, "usage_reminder",
                        lambda run_cfg: "watch your Claude-Max usage")
    isa._dispatch_mode(args)
    assert "watch your Claude-Max usage" in capsys.readouterr().out


def test_mode_usage_reminder_not_printed_when_none(monkeypatch, capsys):
    """usage_reminder returns None for non-session backends — nothing extra printed."""
    plan = _make_plan("done")
    args, _ = _patch_mode_dispatch(monkeypatch, plan, mode="first-time")
    monkeypatch.setattr(isa.guardrails, "usage_reminder", lambda run_cfg: None)
    isa._dispatch_mode(args)
    out = capsys.readouterr().out
    assert "usage" not in out.lower() and "reminder" not in out.lower()


# ---------------------------------------------------------------------------
# Item 1: --prepare / --apply mutual exclusivity
# ---------------------------------------------------------------------------

def test_enrich_both_prepare_and_apply_raises(monkeypatch):
    """Passing both --prepare and --apply on the agent-filled enrich path must raise SystemExit."""
    import cli.isa as isa
    monkeypatch.setattr(isa, "_load_env", lambda: object())
    monkeypatch.setattr(isa, "_load_run", lambda: _fake_run())
    monkeypatch.setattr(isa, "ensure_schema", lambda env: None)
    args = isa.build_parser().parse_args(
        ["run", "--stage", "enrich", "--prepare", "--apply", "--group", "Hustling"])
    with pytest.raises(SystemExit) as exc_info:
        isa.dispatch_run(args)
    assert "exactly one" in str(exc_info.value)


def test_deterministic_llm_both_prepare_and_apply_raises(monkeypatch):
    """Passing both --prepare and --apply on the deterministic llm agent-filled path must raise SystemExit."""
    import cli.isa as isa
    _det_common(monkeypatch, _llm_run_obj())
    args = isa.build_parser().parse_args(
        ["run", "--stage", "deterministic", "--prepare", "--apply"])
    with pytest.raises(SystemExit) as exc_info:
        isa.dispatch_run(args)
    assert "exactly one" in str(exc_info.value)


# ---------------------------------------------------------------------------
# Item 2: Relative log path in printed output
# ---------------------------------------------------------------------------

def test_select_prints_relative_log_path(monkeypatch, capsys):
    """The 'Logging to ...' line should print a relative path, not an absolute one."""
    import os
    import types
    import cli.isa as isa
    from insta_save.stages import select as select_mod

    abs_log = os.path.join(os.getcwd(), "logs", "select-20260616_120000.log")
    monkeypatch.setattr(isa, "_load_env",
                        lambda: types.SimpleNamespace(notion_write_delay=0.0))
    monkeypatch.setattr(isa, "_load_collections", lambda: "COLS")
    monkeypatch.setattr(isa, "setup_logging", lambda name: abs_log)
    monkeypatch.setattr(isa, "StageProgress", lambda title: _FakeProgress())
    monkeypatch.setattr(select_mod, "run_select_stage",
                        lambda env, cols, progress, **kw: {"queued": 1, "deterministic_pending": 0})

    args = isa.build_parser().parse_args(["run", "--stage", "select"])
    isa.dispatch_run(args)

    out = capsys.readouterr().out
    log_line = next(l for l in out.splitlines() if "Logging to" in l)
    # Must be relative (not starting with /)
    logged_path = log_line.split("Logging to ", 1)[1].strip()
    assert not os.path.isabs(logged_path), f"Expected relative path, got: {logged_path}"


# ---------------------------------------------------------------------------
# Item 3: Route dry-run forces write_delay=0; non-dry forwards env.notion_write_delay
# ---------------------------------------------------------------------------

def test_route_dry_run_forces_write_delay_zero(monkeypatch):
    """run_route_stage must receive write_delay=0 when dry_run=True."""
    route_mod = _route_common(monkeypatch)
    calls = {}

    def _fake_run_route(env, routes, collections_cfg, progress, *, limit=None, group=None, source_id=None, run_cfg=None, boundary_check=False,
                        dry_run=False, write_delay=0.0):
        calls["write_delay"] = write_delay
        return {"routed": 0, "unrouted": 1, "failed": 0}

    monkeypatch.setattr(route_mod, "run_route_stage", _fake_run_route)

    args = isa.build_parser().parse_args(["run", "--stage", "route", "--dry-run"])
    isa.dispatch_run(args)

    assert calls["write_delay"] == 0


def test_route_non_dry_forwards_notion_write_delay(monkeypatch):
    """run_route_stage must receive write_delay=env.notion_write_delay on a normal (non-dry) run."""
    route_mod = _route_common(monkeypatch)
    calls = {}

    def _fake_run_route(env, routes, collections_cfg, progress, *, limit=None, group=None, source_id=None, run_cfg=None, boundary_check=False,
                        dry_run=False, write_delay=0.0):
        calls["write_delay"] = write_delay
        return {"routed": 2, "unrouted": 0, "failed": 0}

    monkeypatch.setattr(route_mod, "run_route_stage", _fake_run_route)
    # _route_common patches notion_write_delay=0.4 via _load_env
    args = isa.build_parser().parse_args(["run", "--stage", "route"])
    isa.dispatch_run(args)

    assert calls["write_delay"] == 0.4


# ---------------------------------------------------------------------------
# Item 4: Dry-run label on gate messages in _print_plan
# ---------------------------------------------------------------------------

def test_mode_calibrate_gate_prints_dry_run_label(monkeypatch, capsys):
    """When dry_run=True and the next_action is a calibrate gate, the gate message should contain '(dry-run)'."""
    plan = _make_plan("calibrate", automated=False)
    args, calls = _patch_mode_dispatch(monkeypatch, plan, mode="first-time", dry_run=True)
    isa._dispatch_mode(args)
    out = capsys.readouterr().out
    assert "NEXT (dry-run)" in out
    assert "(dry-run)" in out


def test_mode_agent_enrich_gate_prints_dry_run_label(monkeypatch, capsys):
    """When dry_run=True and the next_action is a non-automated enrich step, the gate message should contain '(dry-run)'."""
    plan = _make_plan("enrich", automated=False)
    args, calls = _patch_mode_dispatch(monkeypatch, plan, mode="first-time", dry_run=True)
    isa._dispatch_mode(args)
    out = capsys.readouterr().out
    assert "NEXT (manual)" in out
    assert "(dry-run)" in out


def test_mode_passes_nested_progress_factory(monkeypatch):
    plan = _make_plan("done")
    args, calls = _patch_mode_dispatch(monkeypatch, plan, mode="first-time")
    monkeypatch.setattr(isa, "_has_collections", lambda: True)
    captured = {}
    import insta_save.orchestrator.pipeline as pipeline_mod

    def _fake_pipeline(env, run_cfg, cols, vocab, backend, routes, *, mode, dry_run=False,
                       select_mode="inline", ig_username=None, headed=False, fresh=False,
                       progress_factory=None):
        captured["pf"] = progress_factory
        return plan

    monkeypatch.setattr(pipeline_mod, "run_pipeline", _fake_pipeline)
    isa._dispatch_mode(args)
    from insta_save.helpers.observability import StageProgress
    prog = captured["pf"]("Extract · G")
    assert isinstance(prog, StageProgress) and prog._indent == 3


def test_dispatch_mode_exits_cleanly_on_run_stopped(monkeypatch, capsys):
    from insta_save.orchestrator.run_control import RunStopped
    import insta_save.orchestrator.pipeline as pipeline_mod
    plan = _make_plan("done")
    args, calls = _patch_mode_dispatch(monkeypatch, plan, mode="first-time")
    monkeypatch.setattr(isa, "_has_collections", lambda: True)
    def _boom(*a, **k):
        raise RunStopped()
    monkeypatch.setattr(pipeline_mod, "run_pipeline", _boom)
    isa._dispatch_mode(args)                          # must NOT raise (clean exit)
    out = capsys.readouterr().out
    assert "resume" in out.lower() and "isa run --mode first-time" in out


# ---------------------------------------------------------------------------
# B1: CLI secondary-command config-error guards
# Each test patches a loader on the `isa` module to raise its known error type
# and asserts the handler converts it to a clean SystemExit (not a raw traceback).
# ---------------------------------------------------------------------------

def test_status_load_env_error_raises_system_exit(monkeypatch):
    """isa status: _load_env raising ValueError -> clean SystemExit, not raw traceback."""
    monkeypatch.setattr(isa, "_load_env", lambda: (_ for _ in ()).throw(ValueError("bad .env: NOTION_TOKEN missing")))
    monkeypatch.setattr(isa, "setup_logging", lambda name: "log")

    import types as _t
    _args = _t.SimpleNamespace(command="status", retry_failed=False)

    class _FakeParser:
        def parse_args(self, argv=None): return _args

    monkeypatch.setattr(isa, "build_parser", lambda: _FakeParser())
    with pytest.raises(SystemExit):
        isa.main()


def test_status_load_collections_error_raises_system_exit(monkeypatch):
    """isa status: _load_collections raising RuntimeError -> clean SystemExit."""
    monkeypatch.setattr(isa, "_load_env", lambda: object())
    monkeypatch.setattr(isa, "_load_collections",
                        lambda: (_ for _ in ()).throw(RuntimeError("Collections config not found")))
    monkeypatch.setattr(isa, "setup_logging", lambda name: "log")

    import types as _t
    _args = _t.SimpleNamespace(command="status", retry_failed=False)

    class _FakeParser:
        def parse_args(self, argv=None): return _args

    monkeypatch.setattr(isa, "build_parser", lambda: _FakeParser())
    with pytest.raises(SystemExit):
        isa.main()


def test_stage_extract_load_run_error_raises_system_exit(monkeypatch):
    """isa run --stage extract: _load_run raising FileNotFoundError -> clean SystemExit."""
    monkeypatch.setattr(isa, "_load_env", lambda: object())
    monkeypatch.setattr(isa, "_load_run",
                        lambda: (_ for _ in ()).throw(FileNotFoundError("config/run.json not found")))

    args = isa.build_parser().parse_args(["run", "--stage", "extract"])
    with pytest.raises(SystemExit):
        isa.dispatch_run(args)


# ---------------------------------------------------------------------------
# distribute stage CLI wiring
# ---------------------------------------------------------------------------

class _FakeTemplateLoader:
    """Stand-in for `load_prompt` inside the distribute prepare path, so reading the
    prompt template never touches the real filesystem."""

    seen_names: list = []

    def __call__(self, name):
        _FakeTemplateLoader.seen_names.append(name)
        return "TEMPLATE"


def _empty_distribute_preview(**overrides):
    fields = dict(placed=[], skipped=[], unplaced=[], tables=0, diff_text="", violations=[])
    return types.SimpleNamespace(**{**fields, **overrides})


def _default_rebuild_preview(**overrides):
    """A RebuildPreview stand-in with something to rebuild, so the default `--rebuild` path
    reaches the confirmation prompt instead of short-circuiting on "nothing to rebuild"."""
    fields = dict(
        isa_blocks=2,
        merged_tails=0,
        headings_emptied=[],
        user_blocks_kept=1,
        items=[("a", "Item A", "Distributed")],
        unrecorded_merged=[],
    )
    return types.SimpleNamespace(**{**fields, **overrides})


def _default_rebuild_counts():
    return {"items_reset": 1, "relations_removed": 1, "isa_blocks_trashed": 2,
            "tails_stripped": 0, "headings_trashed": 0, "kept_distributed": 0}


def _make_confirm(values):
    """A scripted `tui.confirm_action` replacement — needs `*args, **kwargs` since
    confirm_action is called positionally with (message, actions)."""
    it = iter(values)
    return lambda *a, **k: next(it)


def _run_distribute_cli(monkeypatch, tmp_path, argv, *, preview=None, confirm=None,
                        rebuild_preview=None, rebuild=None):
    """Wire the distribute stage dispatch with lightweight stubs, then call isa.main(argv).

    `tmp_path` keeps distribute.staging_dir's real mkdir off the repo's tmp/. `preview` and
    `confirm` override the default stubs for distribute.preview (an empty no-op preview) and
    tui.confirm_action (immediate "apply") — only reached by the apply path. `rebuild_preview`
    and `rebuild` override the default stubs for the `--rebuild` path."""
    monkeypatch.setattr(dest, "_load_env", lambda: types.SimpleNamespace(
        tmp_dir=str(tmp_path), distribute_version="v3.0-distribute"))
    monkeypatch.setattr(dest, "_load_run", lambda: types.SimpleNamespace(
        distribute=types.SimpleNamespace(
            backend="claude-p", model="m", refuse_pages=("Mine",), widen_tables=("tbl",))))
    monkeypatch.setattr(dest, "ensure_schema", lambda env: None)
    monkeypatch.setattr(dest, "ensure_routing_schema", lambda env: None)
    monkeypatch.setattr(dest, "load_routes", lambda: "ROUTES")
    monkeypatch.setattr(dest, "load_vocab", lambda: "VOCAB")
    monkeypatch.setattr(dest, "setup_logging", lambda name: "log")
    from insta_save.backends import base
    monkeypatch.setattr(base, "get_backend", lambda name: types.SimpleNamespace(
        batch_budgets=lambda run_cfg: types.SimpleNamespace(max_items=10, char_budget=1000)))
    monkeypatch.setattr(dest, "load_prompt", _FakeTemplateLoader())
    monkeypatch.setattr("insta_save.destinations.knowledge_extract.stage.preview",
                        preview or (lambda env, **kw: _empty_distribute_preview()))
    monkeypatch.setattr("insta_save.helpers.tui.confirm_action", confirm or _make_confirm(["apply"]))
    monkeypatch.setattr("insta_save.destinations.knowledge_extract.stage.rebuild_preview",
                        rebuild_preview or (lambda env, **kw: _default_rebuild_preview()))
    monkeypatch.setattr("insta_save.destinations.knowledge_extract.stage.rebuild",
                        rebuild or (lambda env, **kw: _default_rebuild_counts()))
    isa.main(argv)


STAGE = ["run", "--stage", "knowledge", "--target", "Page B"]


def _stub_stage(monkeypatch, seen, *, pending=3):
    def _prepare(env, **kw):
        seen["prepare"] = kw
        return pending

    def _fill(env, **kw):
        seen["fill"] = kw
        return {"calls": 1, "placed": 3, "skipped": 0, "tables": 0, "failed_chunks": 0}

    monkeypatch.setattr("insta_save.destinations.knowledge_extract.stage.prepare", _prepare)
    monkeypatch.setattr("insta_save.destinations.knowledge_extract.stage.fill", _fill)


_APPLY_COUNTS = {"placed": 1, "skipped": 0, "unverified": 0, "unaccounted": 0, "inbox_added": True}


def _stub_distribute_apply(monkeypatch, calls, counts=None):
    monkeypatch.setattr(
        "insta_save.destinations.knowledge_extract.stage.apply",
        lambda env, **kw: calls.append(1) or (counts or _APPLY_COUNTS),
    )


def _tty(monkeypatch, value=True):
    monkeypatch.setattr(isa.sys, "stdin", types.SimpleNamespace(isatty=lambda: value))


def test_distribute_requires_a_target(monkeypatch, tmp_path):
    monkeypatch.setattr(dest, "_load_env", lambda: types.SimpleNamespace(tmp_dir=str(tmp_path)))
    with pytest.raises(SystemExit, match="--target"):
        isa.main(["run", "--stage", "knowledge"])


def test_distribute_prepare_then_fill_stages_without_applying(monkeypatch, tmp_path, capsys):
    seen = {}
    _stub_stage(monkeypatch, seen)
    monkeypatch.setattr("insta_save.destinations.knowledge_extract.stage.apply",
                        lambda env, **kw: pytest.fail("apply must not run without --apply"))
    _FakeTemplateLoader.seen_names.clear()
    _run_distribute_cli(monkeypatch, tmp_path, STAGE)
    assert seen["prepare"]["target"] == "Page B"
    assert seen["prepare"]["refuse_pages"] == ("Mine",)
    assert not seen["prepare"].get("stage_empty")
    assert not seen["fill"].get("tables_only")
    assert seen["fill"]["widen_tables"] == ("tbl",)
    assert seen["fill"]["template"] == "TEMPLATE" and seen["fill"]["tables_template"] == "TEMPLATE"
    assert _FakeTemplateLoader.seen_names == [
        "distribute_v3.0.txt", "distribute_tables_v1.0.txt"]
    out = capsys.readouterr().out
    assert "--apply" in out and "Nothing has been written to the page yet." in out


def test_distribute_tables_flag_runs_tables_only(monkeypatch, tmp_path):
    seen = {}
    _stub_stage(monkeypatch, seen, pending=0)
    _run_distribute_cli(monkeypatch, tmp_path, STAGE + ["--tables"])
    assert seen["prepare"]["stage_empty"] is True
    assert seen["fill"]["tables_only"] is True


def test_distribute_tables_and_rebuild_refused_together(monkeypatch, tmp_path):
    monkeypatch.setattr(dest, "_load_env", lambda: pytest.fail("must not load config"))
    with pytest.raises(SystemExit, match="--tables and --rebuild cannot be combined"):
        isa.main(STAGE + ["--tables", "--rebuild"])


def test_distribute_apply_skips_prepare(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr("insta_save.destinations.knowledge_extract.stage.prepare",
                        lambda env, **kw: pytest.fail("prepare must not run with --apply"))
    calls = []
    _stub_distribute_apply(monkeypatch, calls, {**_APPLY_COUNTS, "placed": 2, "skipped": 1})
    _run_distribute_cli(monkeypatch, tmp_path, STAGE + ["--apply", "--yes"])
    out = capsys.readouterr().out
    assert "2 placed" in out and "1 already covered" in out
    assert "misrouted" not in out.lower()


def test_distribute_apply_reports_unverified_and_unaccounted(monkeypatch, tmp_path, capsys):
    _stub_distribute_apply(monkeypatch, [], {**_APPLY_COUNTS, "unverified": 1, "unaccounted": 2})
    _run_distribute_cli(monkeypatch, tmp_path, STAGE + ["--apply", "--yes"])
    out = capsys.readouterr().out
    assert "1 placed item(s) had no link on the page" in out
    assert "2 item(s) appeared in no op" in out


def test_distribute_reports_nothing_left(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr("insta_save.destinations.knowledge_extract.stage.prepare", lambda env, **kw: 0)
    monkeypatch.setattr("insta_save.destinations.knowledge_extract.stage.fill",
                        lambda env, **kw: pytest.fail("fill must not run on an empty batch"))
    _run_distribute_cli(monkeypatch, tmp_path, STAGE)
    assert "Nothing left to file" in capsys.readouterr().out


def test_distribute_ensure_schema_runs_before_prepare(monkeypatch, tmp_path):
    """ensure_schema and ensure_routing_schema must run before prepare — the distribute
    props/statuses ensure_routing_schema creates (distribute_notes/distribute_version,
    Distributed/Misrouted) must exist first."""
    order = []
    monkeypatch.setattr(dest, "_load_env", lambda: types.SimpleNamespace(
        tmp_dir=str(tmp_path), distribute_version="v3.0-distribute"))
    monkeypatch.setattr(dest, "_load_run", lambda: types.SimpleNamespace(
        distribute=types.SimpleNamespace(
            backend="claude-p", model="m", refuse_pages=(), widen_tables=())))
    monkeypatch.setattr(dest, "ensure_schema", lambda env: order.append("schema"))
    monkeypatch.setattr(dest, "ensure_routing_schema", lambda env: order.append("routing schema"))
    monkeypatch.setattr(dest, "load_routes", lambda: "ROUTES")
    monkeypatch.setattr(dest, "load_vocab", lambda: "VOCAB")
    monkeypatch.setattr(dest, "setup_logging", lambda name: "log")
    from insta_save.backends import base
    monkeypatch.setattr(base, "get_backend", lambda name: types.SimpleNamespace(
        batch_budgets=lambda run_cfg: types.SimpleNamespace(max_items=10, char_budget=1000)))
    monkeypatch.setattr("insta_save.destinations.knowledge_extract.stage.prepare",
                        lambda env, **kw: order.append("prepare") or 0)
    isa.main(STAGE)
    assert order == ["schema", "routing schema", "prepare"]


def _stub_distribute_setup(monkeypatch, tmp_path, plan, writes):
    from insta_save.destinations.knowledge_extract import notion as ke_notion

    monkeypatch.setattr(dest, "_load_env", lambda: types.SimpleNamespace(
        tmp_dir=str(tmp_path), notion_knowledge_database_id="kdb"))
    monkeypatch.setattr(dest, "setup_logging", lambda name: "log")
    monkeypatch.setattr(dest, "ensure_schema", lambda env: pytest.fail("schema write"))
    monkeypatch.setattr(dest, "ensure_routing_schema", lambda env: pytest.fail("schema write"))
    monkeypatch.setattr(ke_notion, "plan_setup", lambda env: plan)
    monkeypatch.setattr(ke_notion, "setup", lambda env: writes.append(1) or {"relation": "R"})


SETUP = ["run", "--stage", "knowledge", "--add-columns"]
_SETUP_PLAN = {"add_relation": True, "add_action": "create"}


def test_distribute_setup_needs_no_target_and_writes_with_yes(monkeypatch, tmp_path, capsys):
    writes = []
    _stub_distribute_setup(monkeypatch, tmp_path, _SETUP_PLAN, writes)
    isa.main(SETUP + ["--yes"])
    out = capsys.readouterr().out
    assert writes == [1] and "Columns added" in out and "Columns to add:" in out


def test_distribute_setup_non_interactive_without_yes_refuses(monkeypatch, tmp_path):
    writes = []
    _stub_distribute_setup(monkeypatch, tmp_path, _SETUP_PLAN, writes)
    _tty(monkeypatch, False)
    with pytest.raises(SystemExit, match="without confirmation"):
        isa.main(SETUP)
    assert writes == []


def test_distribute_setup_cancel_writes_nothing(monkeypatch, tmp_path, capsys):
    writes = []
    _stub_distribute_setup(monkeypatch, tmp_path, _SETUP_PLAN, writes)
    _tty(monkeypatch)
    monkeypatch.setattr("insta_save.helpers.tui.confirm_action", _make_confirm(["cancel"]))
    isa.main(SETUP)
    assert writes == [] and "Cancelled" in capsys.readouterr().out


def test_distribute_setup_with_a_complete_schema_asks_nothing(monkeypatch, tmp_path, capsys):
    writes = []
    complete = {"add_relation": False, "add_action": None}
    _stub_distribute_setup(monkeypatch, tmp_path, complete, writes)
    _tty(monkeypatch, False)
    isa.main(SETUP)
    assert writes == [] and "Nothing to add" in capsys.readouterr().out


@pytest.mark.parametrize("flag", ["--apply", "--rebuild", "--tables", "--target=Page A"])
def test_distribute_setup_refuses_a_combined_flag(monkeypatch, tmp_path, flag):
    writes = []
    _stub_distribute_setup(monkeypatch, tmp_path, _SETUP_PLAN, writes)
    with pytest.raises(SystemExit, match="--add-columns cannot be combined with"):
        isa.main(SETUP + ["--yes", flag])
    assert writes == []


def test_distribute_setup_requires_the_topics_database(monkeypatch, tmp_path):
    monkeypatch.setattr(dest, "_load_env", lambda: types.SimpleNamespace(
        notion_knowledge_database_id=None))
    with pytest.raises(SystemExit, match="NOTION_KNOWLEDGE_DATABASE_ID"):
        isa.main(SETUP)


def test_distribute_prepare_runtime_error_becomes_system_exit(monkeypatch, tmp_path):
    monkeypatch.setattr("insta_save.destinations.knowledge_extract.stage.prepare",
                        lambda env, **kw: (_ for _ in ()).throw(
                            RuntimeError("distribute.prepare: the page's first heading_1 "
                                        "is the template section")))
    with pytest.raises(SystemExit, match="template section"):
        _run_distribute_cli(monkeypatch, tmp_path, STAGE)


def test_distribute_apply_refuses_on_violations(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr("insta_save.destinations.knowledge_extract.stage.apply",
                        lambda env, **kw: pytest.fail("apply must not run on a violation"))
    with pytest.raises(SystemExit, match=r"2 violation\(s\).*proposal.json"):
        _run_distribute_cli(
            monkeypatch, tmp_path, STAGE + ["--apply", "--yes"],
            preview=lambda env, **kw: _empty_distribute_preview(
                violations=["user block u1 (paragraph) was removed", "an invented number"]),
            confirm=lambda *a, **k: pytest.fail("must stop before the prompt"),
        )
    out = capsys.readouterr().out
    assert "user block u1" in out and "an invented number" in out


def test_distribute_apply_runtime_error_becomes_system_exit(monkeypatch, tmp_path):
    monkeypatch.setattr("insta_save.destinations.knowledge_extract.stage.apply",
                        lambda env, **kw: (_ for _ in ()).throw(
                            RuntimeError("knowledge.apply: 'Page B' changed since prepare")))
    with pytest.raises(SystemExit, match="changed since prepare"):
        _run_distribute_cli(monkeypatch, tmp_path, STAGE + ["--apply", "--yes"])


def test_distribute_fill_terminal_backend_error_stops_cleanly(monkeypatch, tmp_path, capsys):
    from insta_save.backends.base import TerminalBackendError
    monkeypatch.setattr("insta_save.destinations.knowledge_extract.stage.prepare", lambda env, **kw: 3)
    monkeypatch.setattr("insta_save.destinations.knowledge_extract.stage.fill",
                        lambda env, **kw: (_ for _ in ()).throw(
                            TerminalBackendError("claude-p: access token has expired")))
    _run_distribute_cli(monkeypatch, tmp_path, STAGE)
    out = capsys.readouterr().out
    assert "stopped" in out
    assert "access token has expired" in out


# ---------------------------------------------------------------------------
# distribute apply — the "review or apply?" gate
# ---------------------------------------------------------------------------


def _gate(monkeypatch, tmp_path, answers, *, diff="THE-FULL-DIFF"):
    calls, prompts = [], []
    _stub_distribute_apply(monkeypatch, calls)
    _tty(monkeypatch)
    it = iter(answers)

    def confirm(message, actions):
        prompts.append(message)
        return next(it)

    _run_distribute_cli(
        monkeypatch, tmp_path, STAGE + ["--apply"],
        preview=lambda env, **kw: _empty_distribute_preview(diff_text=diff), confirm=confirm,
    )
    return calls, prompts


def test_apply_gate_apply_now(monkeypatch, tmp_path, capsys):
    calls, prompts = _gate(monkeypatch, tmp_path, ["apply"])
    assert calls == [1] and prompts == ["Review or apply?"]
    assert "THE-FULL-DIFF" not in capsys.readouterr().out


def test_apply_gate_review_then_apply(monkeypatch, tmp_path, capsys):
    calls, prompts = _gate(monkeypatch, tmp_path, ["review", "apply"])
    assert calls == [1]
    assert prompts[0] == "Review or apply?" and prompts[1].startswith("Apply these changes")
    assert "THE-FULL-DIFF" in capsys.readouterr().out


def test_apply_gate_review_then_diff_again_then_apply(monkeypatch, tmp_path, capsys):
    calls, _ = _gate(monkeypatch, tmp_path, ["review", "diff", "apply"])
    assert calls == [1]
    assert capsys.readouterr().out.count("THE-FULL-DIFF") == 2


@pytest.mark.parametrize("answers", [["cancel"], [None], ["review", "cancel"]])
def test_apply_gate_cancel_does_not_apply(monkeypatch, tmp_path, capsys, answers):
    calls, _ = _gate(monkeypatch, tmp_path, answers)
    assert calls == []
    assert "Cancelled — nothing written" in capsys.readouterr().out


def test_distribute_apply_non_interactive_without_yes_refuses(monkeypatch, tmp_path):
    calls, confirmed = [], []
    _stub_distribute_apply(monkeypatch, calls)
    _tty(monkeypatch, False)
    with pytest.raises(SystemExit, match="refusing to write without confirmation"):
        _run_distribute_cli(monkeypatch, tmp_path, STAGE + ["--apply"],
                            confirm=lambda *a, **k: confirmed.append(1))
    assert calls == [] and confirmed == []


def test_distribute_apply_yes_applies_without_confirm_even_when_not_a_tty(
    monkeypatch, tmp_path, capsys
):
    calls, confirmed = [], []
    _stub_distribute_apply(monkeypatch, calls)
    _tty(monkeypatch, False)
    _run_distribute_cli(monkeypatch, tmp_path, STAGE + ["--apply", "--yes"],
                        confirm=lambda *a, **k: confirmed.append(1))
    assert calls == [1] and confirmed == []
    assert "1 placed" in capsys.readouterr().out


def test_distribute_stage_prints_preview_summary_before_applying(monkeypatch, tmp_path, capsys):
    """The staging (non-apply) path prints the preview summary and states that nothing has
    been written to the page yet."""
    _stub_stage(monkeypatch, {}, pending=2)
    review = _empty_distribute_preview(
        placed=[("a", "Tip A", "entry")], tables=1, unplaced=[("z", "Unmentioned")])
    _run_distribute_cli(monkeypatch, tmp_path, STAGE, preview=lambda env, **kw: review)
    out = capsys.readouterr().out
    assert "placed: 1" in out and "tables: 1" in out
    assert "Unmentioned" in out
    assert "Nothing has been written to the page yet." in out and "review.txt" in out


# ---------------------------------------------------------------------------
# distribute rebuild — CLI wiring
# ---------------------------------------------------------------------------


def test_distribute_rebuild_and_apply_cannot_combine(monkeypatch, tmp_path):
    monkeypatch.setattr(dest, "_load_env", lambda: pytest.fail("must not load config"))
    with pytest.raises(SystemExit, match="--rebuild and --apply cannot be combined"):
        isa.main(STAGE + ["--rebuild", "--apply"])


def test_distribute_rebuild_confirm_text_says_what_stays(monkeypatch, tmp_path, capsys):
    rebuilt, prompts = [], []
    _tty(monkeypatch)

    def confirm(message, actions):
        prompts.append(message)
        return "rebuild"

    _run_distribute_cli(
        monkeypatch, tmp_path, STAGE + ["--rebuild"], confirm=confirm,
        rebuild=lambda env, **kw: rebuilt.append(1) or _default_rebuild_counts(),
    )
    assert rebuilt == [1]
    assert "removes ISA's entries, keeps your text, resets 1 item(s) to Routed" in prompts[0]
    assert "1 item(s) reset to Routed" in capsys.readouterr().out


@pytest.mark.parametrize("answer", ["cancel", None])
def test_distribute_rebuild_cancel_does_not_rebuild(monkeypatch, tmp_path, capsys, answer):
    rebuilt = []
    _tty(monkeypatch)
    _run_distribute_cli(
        monkeypatch, tmp_path, STAGE + ["--rebuild"], confirm=_make_confirm([answer]),
        rebuild=lambda env, **kw: rebuilt.append(1),
    )
    assert rebuilt == []
    assert "Cancelled — nothing changed." in capsys.readouterr().out


def test_distribute_rebuild_non_interactive_without_yes_refuses(monkeypatch, tmp_path):
    rebuilt = []
    _tty(monkeypatch, False)
    with pytest.raises(SystemExit, match="refusing to change Notion"):
        _run_distribute_cli(monkeypatch, tmp_path, STAGE + ["--rebuild"],
                            rebuild=lambda env, **kw: rebuilt.append(1))
    assert rebuilt == []


def test_distribute_rebuild_yes_rebuilds_without_confirm_even_when_not_a_tty(
    monkeypatch, tmp_path
):
    rebuilt, confirmed = [], []
    _tty(monkeypatch, False)
    _run_distribute_cli(
        monkeypatch, tmp_path, STAGE + ["--rebuild", "--yes"],
        confirm=lambda *a, **k: confirmed.append(1),
        rebuild=lambda env, **kw: rebuilt.append(1) or _default_rebuild_counts(),
    )
    assert rebuilt == [1] and confirmed == []


def test_distribute_rebuild_refusal_surfaces_as_system_exit(monkeypatch, tmp_path):
    def refuse(env, **kw):
        raise RuntimeError("knowledge.rebuild: block b1 is the Quick Access section")

    with pytest.raises(SystemExit, match="Quick Access"):
        _run_distribute_cli(monkeypatch, tmp_path, STAGE + ["--rebuild"], rebuild_preview=refuse)


def test_distribute_rebuild_nothing_to_rebuild_skips_confirm(monkeypatch, tmp_path, capsys):
    rebuilt = []
    _run_distribute_cli(
        monkeypatch, tmp_path, STAGE + ["--rebuild"],
        rebuild_preview=lambda env, **kw: _default_rebuild_preview(
            isa_blocks=0, merged_tails=0, items=[]),
        confirm=lambda *a, **k: pytest.fail("must not prompt"),
        rebuild=lambda env, **kw: rebuilt.append(1),
    )
    assert rebuilt == []
    assert "Nothing to rebuild" in capsys.readouterr().out


def test_distribute_rebuild_warns_about_unrecorded_merged_blocks(monkeypatch, tmp_path, capsys):
    _run_distribute_cli(
        monkeypatch, tmp_path, STAGE + ["--rebuild", "--yes"],
        rebuild_preview=lambda env, **kw: _default_rebuild_preview(unrecorded_merged=["k1"]),
    )
    out = capsys.readouterr().out
    assert "k1" in out and "left as they are" in out


# ---------------------------------------------------------------------------
# preview formatters
# ---------------------------------------------------------------------------


def test_format_rebuild_preview_counts_and_groups_items_by_status():
    preview = _default_rebuild_preview(
        merged_tails=1, headings_emptied=["Old topic"],
        items=[("a", "Item A", "Distributed"), ("b", None, "Misrouted"), ("c", "C", "Extracted")])
    text = dest._format_rebuild_preview(preview)
    assert "ISA blocks to remove: 2" in text and "merged blocks cut back to your text: 1" in text
    assert "'Old topic'" in text and "your blocks kept: 1" in text
    assert "Distributed:" in text and "- Item A" in text
    assert "- b" in text  # no title: the source id, never a placeholder
    assert "relation is removed only" in text and "- C (Extracted)" in text


def test_format_distribute_preview_counts_and_lists_what_needs_a_look():
    preview = _empty_distribute_preview(
        placed=[("a", "Tip A", "entry"), ("b", None, "pointer")],
        skipped=[("s", "Skipped", "covered")], unplaced=[("u", "Left out")], tables=2,
        violations=["user block u1 (paragraph) was removed"])
    text = dest._format_distribute_preview(preview)
    assert "placed: 2" in text and "tables: 2" in text
    assert "- Skipped — covered" in text and "- Left out" in text
    assert "will stay Routed" in text
    assert "apply will refuse (1)" in text and "user block u1" in text


def test_format_distribute_preview_with_nothing_prints_no_changes_line():
    assert "No page content changes" in dest._format_distribute_preview(_empty_distribute_preview())


def test_route_reroute_summary_prints_the_decided_by_breakdown(monkeypatch, capsys):
    route_mod = _route_common(monkeypatch)
    monkeypatch.setattr(route_mod, "run_reroute_stage",
                        lambda *a, **k: {"rerouted": 3, "unrouted": 0, "unchanged": 0,
                                         "failed": 0, "moves": {("Old", "New"): 3},
                                         "decided_by": {"primary": 2, "order": 1}})
    args = isa.build_parser().parse_args(["run", "--stage", "route", "--reroute"])
    isa.dispatch_run(args)
    out = capsys.readouterr().out
    assert "decided by primary topic: 2" in out
    assert "by rule order: 1" in out


def test_route_reroute_dry_run_also_prints_the_decided_by_breakdown(monkeypatch, capsys):
    route_mod = _route_common(monkeypatch)
    monkeypatch.setattr(route_mod, "run_reroute_stage",
                        lambda *a, **k: {"rerouted": 1, "unrouted": 0, "unchanged": 0,
                                         "failed": 0, "moves": {("Old", "New"): 1},
                                         "decided_by": {"primary": 1, "order": 0}})
    args = isa.build_parser().parse_args(["run", "--stage", "route", "--reroute", "--dry-run"])
    isa.dispatch_run(args)
    out = capsys.readouterr().out
    assert "(dry-run)" in out
    assert "decided by primary topic: 1" in out and "by rule order: 0" in out


def test_enrich_ensure_schema_runs_before_the_drain(monkeypatch, tmp_path):
    """enrich writes primary_topic, so ensure_schema must run before any page update — a DB
    predating that property otherwise fails every batch with a ValidationError."""
    order = []
    monkeypatch.setattr(isa, "_load_env", lambda: types.SimpleNamespace(tmp_dir=str(tmp_path)))
    monkeypatch.setattr(isa, "_load_run", lambda: _fake_run())
    monkeypatch.setattr(isa, "ensure_schema", lambda env: order.append("schema"))
    monkeypatch.setattr(isa, "load_vocab", lambda: "VOCAB")
    monkeypatch.setattr(isa, "_load_collections", lambda: "COLS")
    monkeypatch.setattr(isa, "setup_logging", lambda name: "log")
    from insta_save.backends import base

    monkeypatch.setattr(
        base,
        "get_backend",
        lambda name: types.SimpleNamespace(
            NAME="local",
            AUTOMATED=True,
            VISION_CAPABLE=False,
            batch_budgets=lambda run_cfg: types.SimpleNamespace(
                max_items=15, char_budget=80000, image_token_budget=None
            ),
        ),
    )
    monkeypatch.setattr(
        "insta_save.stages.enrich.drain_enrich_group",
        lambda *a, **kw: order.append("drain") or {"lanes": {"text": {"stop_reason": "drained"}}},
    )
    isa.main(["run", "--stage", "enrich", "--group", "GroupOne", "--lane", "text"])
    assert order == ["schema", "drain"]


# ---------------------------------------------------------------------------
# recipe stage
# ---------------------------------------------------------------------------


def _recipe_env(recipe_db="rdb"):
    return types.SimpleNamespace(
        tmp_dir="tmp",
        notion_recipe_database_id=recipe_db,
        notion_grocery_database_id="gdb",
        recipe_version="v1.0-recipe",
    )


def _recipe_cfg():
    from insta_save.destinations.recipes.config import RecipeConfig

    return RecipeConfig(target="TargetDB", families={"FamilyOne": "d"}, tag_axes={})


def _stub_recipe(monkeypatch, *, staged=1, recipe_db="rdb", counts=None):
    import cli.isa as isa
    from insta_save.destinations.recipes import stage as recipes

    seen = {"order": [], "apply": 0, "fill": 0}
    monkeypatch.setattr(dest, "_load_env", lambda: _recipe_env(recipe_db))
    run_cfg = types.SimpleNamespace(recipe=types.SimpleNamespace(backend="claude-p", model="m"))
    monkeypatch.setattr(dest, "_load_run", lambda: run_cfg)
    monkeypatch.setattr(dest, "ensure_schema", lambda env: seen["order"].append("ensure_schema"))
    monkeypatch.setattr(
        dest, "ensure_routing_schema", lambda env: seen["order"].append("ensure_routing_schema")
    )
    monkeypatch.setattr(dest, "load_recipes", lambda: _recipe_cfg(), raising=False)
    monkeypatch.setattr(dest, "setup_logging", lambda name: "x.log")

    def _prepare(env, **kw):
        seen["order"].append("prepare")
        return staged

    def _fill(env, **kw):
        seen["fill"] += 1
        return {"proposed": staged, "rejected": 0, "unanswered": 0}

    def _apply(env, **kw):
        seen["apply"] += 1
        return counts or {"created": staged, "misrouted": 0, "failed": 0}

    monkeypatch.setattr(recipes, "prepare", _prepare)
    monkeypatch.setattr(recipes, "fill", _fill)
    monkeypatch.setattr(recipes, "apply", _apply)
    return seen


def test_recipe_stage_without_apply_writes_nothing(monkeypatch, capsys):
    import cli.isa as isa

    seen = _stub_recipe(monkeypatch, staged=3)
    args = isa.build_parser().parse_args(["run", "--stage", "meals"])
    isa.dispatch_run(args)
    assert seen["apply"] == 0 and seen["fill"] == 1
    assert "3" in capsys.readouterr().out


def test_recipe_stage_calls_ensure_schema_before_preparing(monkeypatch):
    """The stage writes the Recipes relation, so the property must exist first."""
    import cli.isa as isa

    seen = _stub_recipe(monkeypatch)
    isa.dispatch_run(isa.build_parser().parse_args(["run", "--stage", "meals"]))
    assert seen["order"][:3] == ["ensure_schema", "ensure_routing_schema", "prepare"]


def _stub_recipe_setup(monkeypatch, plan):
    from insta_save.destinations.recipes import notion as notion_recipes

    seen = _stub_recipe(monkeypatch)
    seen["setup"] = 0
    monkeypatch.setattr(notion_recipes, "plan_setup", lambda env, cfg: plan)

    def _setup(env, cfg):
        seen["setup"] += 1
        return plan

    monkeypatch.setattr(notion_recipes, "setup", _setup)
    return seen


_RECIPE_PLAN = {
    "add_columns": {"Mood": "multi_select"},
    "add_options": {},
    "add_recipes_relation": True,
    "add_ingredients": False,
}


def test_recipe_setup_shows_its_plan_and_writes_after_yes_without_the_routing_ensures(
    monkeypatch, capsys
):
    import cli.isa as isa

    seen = _stub_recipe_setup(monkeypatch, _RECIPE_PLAN)
    isa.dispatch_run(
        isa.build_parser().parse_args(["run", "--stage", "meals", "--add-columns", "--yes"])
    )
    assert seen["setup"] == 1
    assert seen["order"] == []
    assert "Mood" in capsys.readouterr().out


def test_recipe_setup_refuses_a_non_interactive_run_without_yes(monkeypatch):
    import sys as _sys

    import cli.isa as isa

    seen = _stub_recipe_setup(monkeypatch, _RECIPE_PLAN)
    monkeypatch.setattr(_sys.stdin, "isatty", lambda: False, raising=False)
    with pytest.raises(SystemExit, match="--yes"):
        isa.dispatch_run(
            isa.build_parser().parse_args(["run", "--stage", "meals", "--add-columns"])
        )
    assert seen["setup"] == 0


def test_recipe_setup_writes_nothing_when_the_schema_is_complete(monkeypatch, capsys):
    import cli.isa as isa

    plan = {
        "add_columns": {},
        "add_options": {},
        "add_recipes_relation": False,
        "add_ingredients": False,
    }
    seen = _stub_recipe_setup(monkeypatch, plan)
    isa.dispatch_run(
        isa.build_parser().parse_args(["run", "--stage", "meals", "--add-columns", "--yes"])
    )
    assert seen["setup"] == 0
    assert "Nothing to add" in capsys.readouterr().out


@pytest.mark.parametrize("flag", ["--apply", "--rebuild", "--tables"])
def test_recipe_setup_refuses_to_combine_with_another_stage_flag(monkeypatch, flag):
    import cli.isa as isa

    seen = _stub_recipe_setup(monkeypatch, _RECIPE_PLAN)
    args = isa.build_parser().parse_args(["run", "--stage", "meals", "--add-columns", flag])
    with pytest.raises(SystemExit, match=f"--add-columns cannot be combined with {flag}"):
        isa.dispatch_run(args)
    assert seen["setup"] == 0


def test_recipe_setup_turns_a_refusal_into_a_clean_exit(monkeypatch):
    import cli.isa as isa
    from insta_save.destinations.recipes import notion as notion_recipes

    _stub_recipe(monkeypatch)

    def _refuse(env, cfg):
        raise RuntimeError("notion: 'Mood' is a select property")

    monkeypatch.setattr(notion_recipes, "plan_setup", _refuse)
    with pytest.raises(SystemExit, match="'Mood' is a select property"):
        isa.dispatch_run(
            isa.build_parser().parse_args(["run", "--stage", "meals", "--add-columns"])
        )


def test_recipe_stage_stops_when_nothing_is_staged(monkeypatch, capsys):
    import cli.isa as isa

    seen = _stub_recipe(monkeypatch, staged=0)
    isa.dispatch_run(isa.build_parser().parse_args(["run", "--stage", "meals"]))
    assert seen["fill"] == 0
    assert "Nothing" in capsys.readouterr().out


def test_recipe_stage_refuses_without_a_configured_recipe_db(monkeypatch):
    import cli.isa as isa

    _stub_recipe(monkeypatch, recipe_db="")
    args = isa.build_parser().parse_args(["run", "--stage", "meals"])
    with pytest.raises(SystemExit, match="NOTION_RECIPE_DATABASE_ID"):
        isa.dispatch_run(args)


def test_recipe_stage_refuses_a_non_interactive_apply_without_yes(monkeypatch):
    import sys as _sys

    import cli.isa as isa

    _stub_recipe(monkeypatch)
    monkeypatch.setattr(_sys.stdin, "isatty", lambda: False, raising=False)
    args = isa.build_parser().parse_args(["run", "--stage", "meals", "--apply"])
    with pytest.raises(SystemExit, match="--yes"):
        isa.dispatch_run(args)


def test_recipe_stage_applies_with_yes(monkeypatch, capsys):
    import cli.isa as isa

    seen = _stub_recipe(monkeypatch, counts={"created": 2, "misrouted": 1, "failed": 0})
    args = isa.build_parser().parse_args(["run", "--stage", "meals", "--apply", "--yes"])
    isa.dispatch_run(args)
    assert seen["apply"] == 1
    out = capsys.readouterr().out
    assert "2" in out and "1" in out


def test_plan_report_lists_unmapped_groups_without_a_warning(capsys):
    """An unmapped group is a finished outcome. Reporting it under ⚠ is what buried real
    stalls: 5 parked groups warned on every incremental run."""
    import types

    import cli.isa as isa

    plan = types.SimpleNamespace(
        steps=[],
        skipped=[],
        done=True,
        next_action=None,
        unmapped=[
            {"group": "GroupOne", "unrouted": 5, "reason": "no rule"},
            {"group": "GroupTwo", "unrouted": 7, "reason": "no rule"},
        ],
    )
    isa._print_plan(plan, dry_run=False)
    out = capsys.readouterr().out
    assert "no routing mapping yet (12 Tagged item(s) in 2 group(s))" in out
    assert "GroupOne: 5 Tagged" in out
    assert "⚠" not in out, "an unmapped group is not a warning"


def test_plan_report_still_warns_for_a_genuinely_skipped_group(capsys):
    import types

    import cli.isa as isa

    plan = types.SimpleNamespace(
        steps=[],
        done=True,
        next_action=None,
        unmapped=[],
        skipped=[{"group": "GroupOne", "action": "route", "reason": "did not advance"}],
    )
    isa._print_plan(plan, dry_run=False)
    out = capsys.readouterr().out
    assert "⚠" in out and "did not advance" in out



def _patch_retag_cli(monkeypatch):
    calls = []
    monkeypatch.setattr(isa, "_load_env", lambda: types.SimpleNamespace(tmp_dir="tmp"))
    monkeypatch.setattr(isa, "_load_collections", lambda: "COLS")
    monkeypatch.setattr(isa, "setup_logging", lambda name: "log")
    monkeypatch.setattr(
        isa,
        "_retag_group",
        lambda env, cfg, group, *, dry_run: calls.append((group, dry_run))
        or {
            "selected": 3,
            "requeued": 0 if dry_run else 2,
            "skipped_status_changed": 0 if dry_run else 1,
            "failed": 0,
            "by_status": {"Tagged": 2, "Routed": 1},
        },
    )
    return calls


def test_retag_requires_group(monkeypatch):
    calls = _patch_retag_cli(monkeypatch)
    with pytest.raises(SystemExit, match="--group"):
        isa.main(["run", "--stage", "enrich", "--retag"])
    assert calls == []


def test_retag_refused_with_non_enrich_stage(monkeypatch):
    calls = _patch_retag_cli(monkeypatch)
    with pytest.raises(SystemExit, match="--stage enrich"):
        isa.main(["run", "--stage", "route", "--group", "Content", "--retag"])
    assert calls == []


def test_retag_dry_run_prints_counts_and_says_nothing_written(monkeypatch, capsys):
    calls = _patch_retag_cli(monkeypatch)
    isa.main(["run", "--stage", "enrich", "--group", "Content", "--retag", "--dry-run"])
    out = capsys.readouterr().out
    assert calls == [("Content", True)]
    assert "selected 3 (Tagged 2, Routed 1)" in out
    assert "dry run" in out


def test_retag_prints_requeued_and_skipped(monkeypatch, capsys):
    calls = _patch_retag_cli(monkeypatch)
    isa.main(["run", "--stage", "enrich", "--group", "Content", "--retag"])
    out = capsys.readouterr().out
    assert calls == [("Content", False)]
    assert "requeued 2" in out and "skipped 1 (status changed)" in out
    assert "failed" not in out


def test_retag_reports_failed_items_and_how_to_resume(monkeypatch, capsys):
    _patch_retag_cli(monkeypatch)
    monkeypatch.setattr(
        isa,
        "_retag_group",
        lambda env, cfg, group, *, dry_run: {
            "selected": 3,
            "requeued": 1,
            "skipped_status_changed": 0,
            "failed": 2,
            "by_status": {"Tagged": 3, "Routed": 0},
        },
    )
    isa.main(["run", "--stage", "enrich", "--group", "Content", "--retag"])
    out = capsys.readouterr().out
    assert "failed 2" in out
    assert "re-run isa run --stage enrich --group Content --retag" in out


def _automated_enrich(monkeypatch, tmp_path, *, vision_capable):
    """Wire the automated enrich path; returns the kwargs list drain_enrich_group saw."""
    seen = []
    monkeypatch.setattr(isa, "_load_env", lambda: types.SimpleNamespace(tmp_dir=str(tmp_path)))
    monkeypatch.setattr(isa, "_load_run", lambda: _fake_run())
    monkeypatch.setattr(isa, "ensure_schema", lambda env: None)
    monkeypatch.setattr(isa, "load_vocab", lambda: "VOCAB")
    monkeypatch.setattr(isa, "_load_collections", lambda: "COLS")
    monkeypatch.setattr(isa, "setup_logging", lambda name: "log")
    from insta_save.backends import base

    monkeypatch.setattr(
        base,
        "get_backend",
        lambda name: types.SimpleNamespace(
            NAME="local",
            AUTOMATED=True,
            VISION_CAPABLE=vision_capable,
            batch_budgets=lambda run_cfg: types.SimpleNamespace(
                max_items=15, char_budget=80000, image_token_budget=None
            ),
        ),
    )
    monkeypatch.setattr(
        "insta_save.stages.enrich.drain_enrich_group",
        lambda *a, **kw: seen.append(kw) or {"lanes": {"text": {"stop_reason": "drained"}}},
    )
    return seen


def test_enrich_automated_drains_all_lanes_without_lane_flag(monkeypatch, tmp_path):
    seen = _automated_enrich(monkeypatch, tmp_path, vision_capable=True)
    isa.main(["run", "--stage", "enrich", "--group", "G"])
    assert seen[0]["lanes"] is None


def test_enrich_lane_flag_limits_to_one_lane(monkeypatch, tmp_path):
    seen = _automated_enrich(monkeypatch, tmp_path, vision_capable=True)
    isa.main(["run", "--stage", "enrich", "--group", "G", "--lane", "vision"])
    assert seen[0]["lanes"] == ["vision"]


def test_enrich_prepare_defaults_to_text_lane(monkeypatch, capsys):
    isa_mod = _patch_prepare_path(monkeypatch, prepare_return=0)
    captured = {}
    monkeypatch.setattr(
        isa_mod.enrich, "prepare", lambda *a, **k: captured.update(k) or 0
    )
    args = isa_mod.build_parser().parse_args(
        ["run", "--stage", "enrich", "--prepare", "--group", "G"])
    isa_mod.dispatch_run(args)
    assert captured["kinds"] == {"Reel", "IGTV"}
    assert "lane=text" in capsys.readouterr().out


def test_route_prints_boundary_moves_and_the_boundary_count(monkeypatch, capsys):
    route_mod = _route_common(monkeypatch)
    monkeypatch.setattr(route_mod, "run_route_stage", lambda *a, **k: {
        "routed": 1, "unrouted": 1, "failed": 0,
        "decided_by": {"primary": 0, "order": 0, "boundary": 1},
        "boundary_changes": [
            {"title": "A post", "source_id": "s1", "from_target": "Page A",
             "to_target": "Page B", "reason": "B owns it"},
            {"title": None, "source_id": "s2", "from_target": "Page A",
             "to_target": None, "reason": "no page owns it"}]})
    isa.dispatch_run(isa.build_parser().parse_args(["run", "--stage", "route", "--dry-run"]))
    out = capsys.readouterr().out
    assert "by boundary: 1" in out
    assert "A post: Page A → Page B — B owns it" in out
    assert "s2: Page A → stays Tagged — no page owns it" in out


def _stub_intel(
    monkeypatch, tmp_path, *, intel_db="idb", staged=2, none_share=0.0, plan=None, replies=True
):
    import cli.isa as isa
    from insta_save.destinations.biz_research_log import notion as notion_intel
    from insta_save.destinations.biz_research_log import stage as intel

    seen = {
        "prepare_only": "unset",
        "fill": 0,
        "apply": 0,
        "setup": 0,
        "handoff": 0,
        "configs": [],
        "order": [],
    }
    env = types.SimpleNamespace(
        tmp_dir=str(tmp_path / "tmp"),
        data_dir=str(tmp_path / "data"),
        notion_intel_database_id=intel_db,
        intel_version="v1.0-intel",
    )
    monkeypatch.setattr(dest, "_load_env", lambda: env)
    if replies:
        (tmp_path / "tmp" / "research").mkdir(parents=True, exist_ok=True)
        (tmp_path / "tmp" / "research" / "replies.json").write_text("[]", encoding="utf-8")
    run_cfg = types.SimpleNamespace(intel=types.SimpleNamespace(backend="claude-p", model="m"))
    monkeypatch.setattr(dest, "_load_run", lambda: run_cfg)
    monkeypatch.setattr(dest, "ensure_schema", lambda e: seen["order"].append("ensure_schema"))
    monkeypatch.setattr(
        dest, "ensure_routing_schema", lambda e: seen["order"].append("ensure_routing_schema")
    )
    monkeypatch.setattr(dest, "setup_logging", lambda name: "x.log")

    def _prepare(e, *, only=None, config=None):
        seen["prepare_only"] = only
        seen["configs"].append(config)
        return {"staged": staged, "done": 0, "skipped_none": 0}

    def _fill(e, **kw):
        seen["fill"] += 1
        seen["configs"].append(kw.get("config"))
        return {"brand": staged, "lesson": 0, "none": 0, "unanswered": 0, "none_share": none_share}

    def _apply(e, **kw):
        seen["apply"] += 1
        seen["configs"].append(kw.get("config"))
        seen["accept"] = kw.get("accept_possible")
        return {"created": 1, "updated": 0, "distributed": 1, "none": 0, "failed": 0}

    monkeypatch.setattr(intel, "prepare", _prepare)
    monkeypatch.setattr(intel, "fill", _fill)
    monkeypatch.setattr(intel, "apply", _apply)
    monkeypatch.setattr(
        notion_intel, "plan_intel_schema", lambda e, config=None: plan or {"rename_title": True}
    )

    def _apply_schema(e, p, snapshot_dir, config=None):
        seen["setup"] += 1
        return {"title": "Name"}

    monkeypatch.setattr(notion_intel, "apply_intel_schema", _apply_schema)

    def _handoff(e, config=None):
        seen["handoff"] += 1
        seen["configs"].append(config)
        return tmp_path / "data" / "idb" / "cowork-handoff.md"

    monkeypatch.setattr("insta_save.destinations.biz_research_log.handoff.build_handoff", _handoff)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "prompts").mkdir()
    (tmp_path / "prompts" / "intel_v1.3.txt").write_text("{options}{items}", encoding="utf-8")
    return seen


def test_intel_stage_without_apply_writes_nothing(monkeypatch, tmp_path, capsys):
    import cli.isa as isa

    seen = _stub_intel(monkeypatch, tmp_path)
    isa.dispatch_run(isa.build_parser().parse_args(["run", "--stage", "research"]))
    assert seen["fill"] == 1 and seen["apply"] == 0 and seen["setup"] == 0
    assert "Nothing has been written" in capsys.readouterr().out


def test_intel_loads_its_config_once_and_hands_that_object_to_every_stage(monkeypatch, tmp_path):
    import cli.isa as isa
    from insta_save.destinations.biz_research_log import config as intel_config

    sentinel = intel_config.IntelConfig(target="Sentinel")
    loads = []

    def load(*args, **kwargs):
        loads.append(1)
        return sentinel

    monkeypatch.setattr(intel_config, "load_intel_config", load)
    seen = _stub_intel(monkeypatch, tmp_path)
    isa.dispatch_run(isa.build_parser().parse_args(["run", "--stage", "research"]))
    isa.dispatch_run(
        isa.build_parser().parse_args(["run", "--stage", "research", "--apply", "--yes"])
    )
    assert len(loads) == 2  # one per command, never per call
    assert len(seen["configs"]) == 4  # prepare, fill, apply, handoff
    assert all(config is sentinel for config in seen["configs"])


def test_intel_stage_refuses_without_intel_db_id(monkeypatch, tmp_path):
    import cli.isa as isa

    _stub_intel(monkeypatch, tmp_path, intel_db="")
    with pytest.raises(SystemExit, match="NOTION_RESEARCH_DATABASE_ID"):
        isa.dispatch_run(isa.build_parser().parse_args(["run", "--stage", "research"]))


def test_intel_apply_refuses_non_interactive_without_yes(monkeypatch, tmp_path):
    import sys as _sys

    import cli.isa as isa

    seen = _stub_intel(monkeypatch, tmp_path)
    monkeypatch.setattr(_sys.stdin, "isatty", lambda: False, raising=False)
    with pytest.raises(SystemExit, match="--yes"):
        isa.dispatch_run(isa.build_parser().parse_args(["run", "--stage", "research", "--apply"]))
    assert seen["apply"] == 0


def test_intel_apply_with_nothing_staged_says_so_before_any_prompt(monkeypatch, tmp_path, capsys):
    import sys as _sys

    import cli.isa as isa

    seen = _stub_intel(monkeypatch, tmp_path, replies=False)
    monkeypatch.setattr(_sys.stdin, "isatty", lambda: False, raising=False)
    isa.dispatch_run(isa.build_parser().parse_args(["run", "--stage", "research", "--apply"]))
    assert "nothing staged — run isa run --stage research first" in capsys.readouterr().out
    assert seen["apply"] == 0 and seen["handoff"] == 0


def test_intel_setup_refuses_non_interactive_without_yes(monkeypatch, tmp_path):
    import sys as _sys

    import cli.isa as isa

    seen = _stub_intel(monkeypatch, tmp_path)
    monkeypatch.setattr(_sys.stdin, "isatty", lambda: False, raising=False)
    with pytest.raises(SystemExit, match="--yes"):
        isa.dispatch_run(
            isa.build_parser().parse_args(["run", "--stage", "research", "--add-columns"])
        )
    assert seen["setup"] == 0


def test_intel_setup_with_yes_applies_the_plan(monkeypatch, tmp_path):
    import cli.isa as isa

    seen = _stub_intel(monkeypatch, tmp_path)
    isa.dispatch_run(
        isa.build_parser().parse_args(["run", "--stage", "research", "--add-columns", "--yes"])
    )
    assert seen["setup"] == 1


def test_intel_setup_skips_the_routing_ensures_and_prints_its_plan(monkeypatch, tmp_path, capsys):
    import cli.isa as isa

    seen = _stub_intel(monkeypatch, tmp_path, plan={"add_columns": {"Kind": "select"}})
    isa.dispatch_run(
        isa.build_parser().parse_args(["run", "--stage", "research", "--add-columns", "--yes"])
    )
    assert seen["setup"] == 1 and seen["order"] == []
    assert "Kind" in capsys.readouterr().out


def test_intel_setup_writes_nothing_when_the_schema_is_complete(monkeypatch, tmp_path, capsys):
    import cli.isa as isa

    plan = {"rename_title": False, "add_columns": {}, "add_options": {}, "add_relation": False}
    seen = _stub_intel(monkeypatch, tmp_path, plan=plan)
    isa.dispatch_run(
        isa.build_parser().parse_args(["run", "--stage", "research", "--add-columns", "--yes"])
    )
    assert seen["setup"] == 0
    assert "Nothing to add" in capsys.readouterr().out


@pytest.mark.parametrize("flag", ["--apply", "--rebuild", "--tables", "--target=Page A"])
def test_intel_setup_refuses_to_combine_with_another_stage_flag(monkeypatch, tmp_path, flag):
    import cli.isa as isa

    seen = _stub_intel(monkeypatch, tmp_path)
    args = isa.build_parser().parse_args(["run", "--stage", "research", "--add-columns", flag])
    with pytest.raises(
        SystemExit, match=f"--add-columns cannot be combined with {flag.split('=')[0]}"
    ):
        isa.dispatch_run(args)
    assert seen["setup"] == 0


def test_intel_setup_turns_a_refusal_into_a_clean_exit(monkeypatch, tmp_path):
    import cli.isa as isa
    from insta_save.destinations.biz_research_log import notion as notion_intel

    _stub_intel(monkeypatch, tmp_path)

    def _refuse(env, config=None):
        raise RuntimeError("notion: 'Kind' is a rich_text property")

    monkeypatch.setattr(notion_intel, "plan_intel_schema", _refuse)
    with pytest.raises(SystemExit, match="'Kind' is a rich_text property"):
        isa.dispatch_run(
            isa.build_parser().parse_args(["run", "--stage", "research", "--add-columns"])
        )


def test_intel_stage_ensures_both_schemas_before_preparing(monkeypatch, tmp_path):
    """The stage writes the Biz Research Log relation and the routing statuses, so both must exist."""
    import cli.isa as isa

    seen = _stub_intel(monkeypatch, tmp_path)
    isa.dispatch_run(isa.build_parser().parse_args(["run", "--stage", "research"]))
    assert seen["order"] == ["ensure_schema", "ensure_routing_schema"]


def test_intel_prints_the_none_share_warning_above_five_percent(monkeypatch, tmp_path, capsys):
    import cli.isa as isa

    _stub_intel(monkeypatch, tmp_path, none_share=0.15)
    isa.dispatch_run(isa.build_parser().parse_args(["run", "--stage", "research"]))
    assert "above 5%" in capsys.readouterr().out


def test_intel_no_warning_at_or_below_five_percent(monkeypatch, tmp_path, capsys):
    import cli.isa as isa

    _stub_intel(monkeypatch, tmp_path, none_share=0.05)
    isa.dispatch_run(isa.build_parser().parse_args(["run", "--stage", "research"]))
    assert "above 5%" not in capsys.readouterr().out


def test_intel_source_id_splits_on_commas(monkeypatch, tmp_path):
    import cli.isa as isa

    seen = _stub_intel(monkeypatch, tmp_path)
    args = ["run", "--stage", "research", "--source-id", "a, b,c"]
    isa.dispatch_run(isa.build_parser().parse_args(args))
    assert seen["prepare_only"] == {"a", "b", "c"}


def test_intel_apply_with_yes_passes_accepted_ids_and_writes_the_handoff(
    monkeypatch, tmp_path, capsys
):
    import cli.isa as isa

    seen = _stub_intel(monkeypatch, tmp_path)
    args = ["run", "--stage", "research", "--apply", "--yes", "--accept-possible", "x,y"]
    isa.dispatch_run(isa.build_parser().parse_args(args))
    assert seen["apply"] == 1 and seen["accept"] == {"x", "y"} and seen["handoff"] == 1
    assert "cowork-handoff.md" in capsys.readouterr().out


def test_intel_apply_failure_line_says_to_rerun_apply(monkeypatch, tmp_path, capsys):
    import cli.isa as isa
    from insta_save.destinations.biz_research_log import stage as intel

    _stub_intel(monkeypatch, tmp_path)
    monkeypatch.setattr(
        intel,
        "apply",
        lambda e, **kw: {"created": 1, "updated": 0, "distributed": 0, "none": 0, "failed": 1},
    )
    isa.dispatch_run(
        isa.build_parser().parse_args(["run", "--stage", "research", "--apply", "--yes"])
    )
    assert "isa run --stage research --apply" in capsys.readouterr().out


_PREVIEW = {
    "new_brand": [{"source_id": "N1", "name": "Fresh Label", "merged": False}],
    "matched": [{"source_id": "M1", "name": "Brand A", "row": "Brand A"}],
    "possible": [{"source_id": "P1", "name": "Zorvex", "row": "ZORVEX®"}],
    "lessons": [{"source_id": "L1", "title": "Block basics"}],
    "none": [{"source_id": "X1", "reason": "a meme"}],
    "missing_options": [["Method", "Craft"]],
    "disagreements": [{"source_id": "M1", "row": "Brand A", "column": "Region", "value": "UK"}],
}


def _write_preview(tmp_path):
    d = tmp_path / "tmp" / "research"
    d.mkdir(parents=True, exist_ok=True)
    (d / "preview.json").write_text(json.dumps(_PREVIEW), encoding="utf-8")


def test_intel_dry_run_prints_the_preview_and_the_possible_matches(monkeypatch, tmp_path, capsys):
    import cli.isa as isa

    _stub_intel(monkeypatch, tmp_path)
    _write_preview(tmp_path)
    isa.dispatch_run(isa.build_parser().parse_args(["run", "--stage", "research"]))
    out = capsys.readouterr().out
    assert "new brand rows 1" in out and "Zorvex" in out and "ZORVEX®" in out
    assert "--accept-possible" in out and "Craft" in out and "Region" in out


def test_intel_apply_shows_the_preview_before_it_writes(monkeypatch, tmp_path, capsys):
    import cli.isa as isa

    _stub_intel(monkeypatch, tmp_path)
    _write_preview(tmp_path)
    args = ["run", "--stage", "research", "--apply", "--yes"]
    isa.dispatch_run(isa.build_parser().parse_args(args))
    assert "Zorvex" in capsys.readouterr().out


# --- isa build-notion -----------------------------------------------------------------------------

_PAGE = "a" * 32
_OTHER_PAGE = "b" * 32


def _setup_world(monkeypatch, tmp_path, *, plan=None, help_gaps=None, token="tok", env_text=""):
    """A fake checkout and every collaborator `isa build-notion` calls, recording the call order."""
    import cli.isa as isa
    from cli import destinations as tier_two
    from insta_save.config.env import EnvConfig

    monkeypatch.chdir(tmp_path)
    (tmp_path / "config").mkdir()
    for name in ("run", "routes", "meals", "research"):
        (tmp_path / "config" / f"{name}.example.json").write_text("{}", encoding="utf-8")
    (tmp_path / "README.md").write_text("readme text", encoding="utf-8")
    (tmp_path / ".env").write_text(env_text, encoding="utf-8")
    monkeypatch.setattr(isa, "_REPO_ROOT", tmp_path)

    calls = []
    env = EnvConfig(
        notion_token=token,
        notion_database_id="",
        tmp_dir="tmp",
        extract_version="v",
        enrich_version="v",
        notion_write_delay=0.0,
        extract_delay_min=0.0,
        extract_delay_max=0.0,
        display_mode="none",
        cookies_file="c.json",
    )
    monkeypatch.setattr(isa, "_load_env", lambda: env)
    monkeypatch.setattr(isa, "Client", lambda auth: "client")
    full = {"intro": True, "sections": ["archive"], "databases": ["NOTION_DATABASE_ID"]}
    the_plan = {"page_title": "Test Page", **(full if plan is None else plan)}
    monkeypatch.setattr(
        isa, "plan_workspace", lambda c, p, s, e: calls.append(("plan", p)) or the_plan
    )
    gaps = {} if help_gaps is None else help_gaps
    monkeypatch.setattr(isa, "help_missing", lambda c, p, r, t: gaps)
    monkeypatch.setattr(
        isa,
        "fill_env_values",
        lambda path, values: calls.append(("parent", values)) or list(values),
    )
    monkeypatch.setattr(
        isa, "copy_examples", lambda cfg, names: calls.append(("copies", names)) or list(names)
    )
    monkeypatch.setattr(
        isa,
        "apply_workspace",
        lambda c, p, pl, s, e: calls.append(("workspace", [x.key for x in s]))
        or ({"NOTION_DATABASE_ID": "d" * 32}, None),
    )
    monkeypatch.setattr(
        isa, "ensure_schema", lambda e: calls.append(("schema", e.notion_database_id))
    )
    monkeypatch.setattr(
        tier_two,
        "finish_workspace",
        lambda e, names, cfg: calls.append(("finish", names)) or {n: {} for n in names},
    )
    monkeypatch.setattr(
        isa,
        "ensure_help",
        lambda c, p, r, tiers, page_id=None: calls.append(("help", tiers))
        or {"created": True, "added": {}},
    )
    return isa, calls


def _setup(isa, *argv):
    isa.main(["build-notion", *argv])


def test_build_notion_is_listed_in_the_help(capsys):
    with pytest.raises(SystemExit):
        build_parser().parse_args(["--help"])
    out = " ".join(capsys.readouterr().out.split())
    assert "build-notion Build the Notion workspace under one page you connected." in out
    assert "setup" not in out


def test_old_setup_subcommand_is_gone():
    with pytest.raises(SystemExit):
        build_parser().parse_args(["setup"])


def test_setup_happy_path_runs_in_order(monkeypatch, tmp_path, capsys):
    isa, calls = _setup_world(monkeypatch, tmp_path)
    _setup(isa, "--page", _PAGE, "--with", "research,knowledge", "--yes")
    assert [c[0] for c in calls] == [
        "plan",
        "parent",
        "copies",
        "workspace",
        "schema",
        "finish",
        "help",
    ]
    by_name = dict(calls)
    assert by_name["parent"] == {"NOTION_PARENT_PAGE_ID": _PAGE}
    assert by_name["copies"] == ["run", "routes", "research"]
    assert by_name["workspace"] == ["archive", "knowledge", "research"]
    assert by_name["schema"] == "d" * 32
    assert by_name["finish"] == ["knowledge", "research"]
    assert by_name["help"] == ["archive", "knowledge", "research"]
    out = capsys.readouterr().out
    assert "isa discover" in out and "first-time" in out


def test_setup_without_with_is_tier_one_only(monkeypatch, tmp_path):
    isa, calls = _setup_world(monkeypatch, tmp_path)
    _setup(isa, "--page", _PAGE, "--yes")
    assert "finish" not in [c[0] for c in calls]
    assert dict(calls)["copies"] == ["run"]
    assert dict(calls)["help"] == ["archive"]


def test_setup_with_all_takes_the_three(monkeypatch, tmp_path):
    isa, calls = _setup_world(monkeypatch, tmp_path)
    _setup(isa, "--page", _PAGE, "--with", "all", "--yes")
    assert dict(calls)["finish"] == ["knowledge", "meals", "research"]


def test_setup_uses_the_stored_page_when_none_is_given(monkeypatch, tmp_path):
    isa, calls = _setup_world(monkeypatch, tmp_path, env_text=f"NOTION_PARENT_PAGE_ID={_PAGE}\n")
    _setup(isa, "--yes")
    assert ("plan", _PAGE) in calls


def test_setup_refuses_a_page_that_differs_from_the_stored_one(monkeypatch, tmp_path):
    isa, calls = _setup_world(monkeypatch, tmp_path, env_text=f"NOTION_PARENT_PAGE_ID={_PAGE}\n")
    with pytest.raises(SystemExit) as exc:
        _setup(isa, "--page", _OTHER_PAGE, "--yes")
    assert _PAGE in str(exc.value) and _OTHER_PAGE in str(exc.value)
    assert calls == []


def test_setup_refuses_with_no_page_anywhere(monkeypatch, tmp_path):
    isa, calls = _setup_world(monkeypatch, tmp_path)
    with pytest.raises(SystemExit, match="--page"):
        _setup(isa, "--yes")
    assert calls == []


def test_setup_refuses_a_bad_page_link(monkeypatch, tmp_path):
    isa, calls = _setup_world(monkeypatch, tmp_path)
    with pytest.raises(SystemExit, match="not a Notion page"):
        _setup(isa, "--page", "nonsense", "--yes")
    assert calls == []


def test_setup_refuses_an_unknown_with_name(monkeypatch, tmp_path):
    isa, calls = _setup_world(monkeypatch, tmp_path)
    with pytest.raises(SystemExit, match="knowledge, meals, research"):
        _setup(isa, "--page", _PAGE, "--with", "knowledge,bogus", "--yes")
    assert calls == []


def test_setup_refuses_an_empty_token(monkeypatch, tmp_path):
    isa, calls = _setup_world(monkeypatch, tmp_path, token="")
    with pytest.raises(SystemExit, match=".env"):
        _setup(isa, "--page", _PAGE, "--yes")
    assert calls == []


def test_setup_non_interactive_without_yes_writes_nothing(monkeypatch, tmp_path):
    isa, calls = _setup_world(monkeypatch, tmp_path)
    monkeypatch.setattr(isa.sys, "stdin", types.SimpleNamespace(isatty=lambda: False))
    with pytest.raises(SystemExit, match="non-interactive"):
        _setup(isa, "--page", _PAGE)
    assert [c[0] for c in calls] == ["plan"]


def test_setup_cancel_writes_nothing(monkeypatch, tmp_path, capsys):
    isa, calls = _setup_world(monkeypatch, tmp_path)
    monkeypatch.setattr(isa.sys, "stdin", types.SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(isa.tui, "checkbox", lambda *a, **k: ["archive"])
    monkeypatch.setattr(isa.tui, "confirm_action", lambda *a, **k: "cancel")
    _setup(isa, "--page", _PAGE)
    assert [c[0] for c in calls] == ["plan"]
    assert "Cancelled" in capsys.readouterr().out


def _terminal(monkeypatch, isa, *, text=None, checkbox=None):
    """A terminal whose page and tier questions return the given answers."""
    monkeypatch.setattr(isa.sys, "stdin", types.SimpleNamespace(isatty=lambda: True))
    asked = {"text": [], "checkbox": []}

    def fake_text(message, **kwargs):
        asked["text"].append(message)
        return text

    def fake_checkbox(message, choices):
        asked["checkbox"].append(choices)
        return checkbox

    monkeypatch.setattr(isa.tui, "text", fake_text)
    monkeypatch.setattr(isa.tui, "checkbox", fake_checkbox)
    monkeypatch.setattr(isa.tui, "confirm_action", lambda *a, **k: "apply")
    return asked


def test_build_notion_asks_for_the_page_when_env_has_none(monkeypatch, tmp_path):
    isa, calls = _setup_world(monkeypatch, tmp_path)
    asked = _terminal(
        monkeypatch, isa, text=f"https://app.notion.com/p/Page-{_PAGE}", checkbox=["archive"]
    )
    _setup(isa)
    assert asked["text"] == ["Paste the link to your Notion page:"]
    assert ("parent", {"NOTION_PARENT_PAGE_ID": _PAGE}) in calls


def test_build_notion_does_not_ask_for_a_page_it_has(monkeypatch, tmp_path):
    isa, calls = _setup_world(monkeypatch, tmp_path, env_text=f"NOTION_PARENT_PAGE_ID={_PAGE}\n")
    asked = _terminal(monkeypatch, isa, checkbox=["archive"])
    _setup(isa)
    assert asked["text"] == [] and ("plan", _PAGE) in calls


def test_build_notion_a_pasted_bad_link_is_a_clean_exit(monkeypatch, tmp_path):
    isa, calls = _setup_world(monkeypatch, tmp_path)
    _terminal(monkeypatch, isa, text="nonsense")
    with pytest.raises(SystemExit, match="^isa build-notion: that is not a Notion page"):
        _setup(isa)
    assert calls == []


def test_build_notion_a_bad_page_flag_names_the_flag(monkeypatch, tmp_path):
    isa, calls = _setup_world(monkeypatch, tmp_path)
    _terminal(monkeypatch, isa)
    with pytest.raises(SystemExit, match="^isa build-notion: --page: that is not a Notion page"):
        _setup(isa, "--page", "nonsense")
    assert calls == []


def test_build_notion_asks_which_tiers_without_with(monkeypatch, tmp_path):
    isa, calls = _setup_world(monkeypatch, tmp_path)
    asked = _terminal(monkeypatch, isa, checkbox=["archive", "meals"])
    _setup(isa, "--page", _PAGE, "--yes")
    (choices,) = asked["checkbox"]
    assert [(value, checked, locked) for _, value, checked, locked in choices] == [
        ("archive", False, True),
        ("knowledge", False, False),
        ("meals", False, False),
        ("research", False, False),
    ]
    assert choices[0][0] == "Tier 1  Archive — one row per saved post"
    assert choices[3][0] == "Tier 2  Biz Research Log — brands and lessons"
    by_name = dict(calls)
    assert by_name["workspace"] == ["archive", "meals"]
    assert by_name["finish"] == ["meals"]


def test_build_notion_with_skips_the_tier_question(monkeypatch, tmp_path):
    isa, calls = _setup_world(monkeypatch, tmp_path)
    asked = _terminal(monkeypatch, isa, checkbox=["archive"])
    _setup(isa, "--page", _PAGE, "--with", "research", "--yes")
    assert asked["checkbox"] == []
    assert dict(calls)["workspace"] == ["archive", "research"]


def test_build_notion_shows_built_tiers_ticked(monkeypatch, tmp_path):
    isa, calls = _setup_world(
        monkeypatch, tmp_path, env_text=f"NOTION_RESEARCH_DATABASE_ID={'c' * 32}\n"
    )
    asked = _terminal(monkeypatch, isa, checkbox=["archive", "research"])
    _setup(isa, "--page", _PAGE, "--yes")
    (choices,) = asked["checkbox"]
    assert {value: checked for _, value, checked, _ in choices} == {
        "archive": False,
        "knowledge": False,
        "meals": False,
        "research": True,
    }
    assert dict(calls)["workspace"] == ["archive"]


def test_build_notion_without_a_terminal_never_prompts(monkeypatch, tmp_path):
    isa, calls = _setup_world(monkeypatch, tmp_path)
    monkeypatch.setattr(isa.sys, "stdin", types.SimpleNamespace(isatty=lambda: False))

    def never(*args, **kwargs):
        raise AssertionError("prompted without a terminal")

    for name in ("text", "checkbox", "confirm_action"):
        monkeypatch.setattr(isa.tui, name, never)
    with pytest.raises(SystemExit, match='isa build-notion: pass --page "<link'):
        _setup(isa, "--yes")
    with pytest.raises(SystemExit, match="refusing to write without confirmation"):
        _setup(isa, "--page", _PAGE)
    _setup(isa, "--page", _PAGE, "--yes")
    assert dict(calls)["workspace"] == ["archive"]
    assert "finish" not in [c[0] for c in calls]


@pytest.mark.parametrize("cancel_at", ["page", "empty page", "tiers"])
def test_cancel_at_page_or_tier_question_writes_nothing(monkeypatch, tmp_path, capsys, cancel_at):
    isa, calls = _setup_world(monkeypatch, tmp_path)
    page = {"page": None, "empty page": "  "}.get(cancel_at, _PAGE)
    _terminal(monkeypatch, isa, text=page, checkbox=None)
    _setup(isa)
    assert calls == []
    assert "Cancelled — nothing written." in capsys.readouterr().out
    assert (tmp_path / ".env").read_text() == ""


def test_second_run_prints_nothing_to_build(monkeypatch, tmp_path, capsys):
    empty = {"intro": False, "sections": [], "databases": []}
    keys = (
        "NOTION_DATABASE_ID",
        "NOTION_KNOWLEDGE_DATABASE_ID",
        "NOTION_RECIPE_DATABASE_ID",
        "NOTION_GROCERY_DATABASE_ID",
        "NOTION_RESEARCH_DATABASE_ID",
    )
    env_text = f"NOTION_PARENT_PAGE_ID={_PAGE}\n" + "".join(f"{k}={'e' * 32}\n" for k in keys)
    isa, calls = _setup_world(monkeypatch, tmp_path, plan=empty, env_text=env_text)
    for name in ("run", "routes", "meals", "research"):
        (tmp_path / "config" / f"{name}.json").write_text("{}", encoding="utf-8")
    asked = _terminal(monkeypatch, isa, checkbox=["archive", "knowledge", "meals", "research"])
    _setup(isa)
    out = capsys.readouterr().out
    assert "Nothing to build — your workspace is already in place." in out
    assert "In Notion" not in out and "Build it?" not in out
    assert [c[0] for c in calls] == ["plan"]
    assert asked["checkbox"] == []


def test_build_notion_plan_and_finish_print_the_tree_and_next_steps(monkeypatch, tmp_path, capsys):
    isa, calls = _setup_world(monkeypatch, tmp_path)
    _setup(isa, "--page", _PAGE, "--with", "research", "--yes")
    out = capsys.readouterr().out
    assert out.startswith("isa build-notion builds your Notion workspace")
    assert 'In Notion — inside "Test Page":' in out
    assert "Done." in out and "✓ Insta Saves" in out and "✓ ISA Help" in out
    assert "Next:" in out
    assert "  1. In the terminal: isa discover" in out
    assert "  2. In the terminal: isa run --mode first-time" in out


def test_build_notion_finish_says_what_the_research_config_needs(monkeypatch, tmp_path, capsys):
    from cli import destinations as tier_two

    isa, calls = _setup_world(monkeypatch, tmp_path)
    monkeypatch.setattr(
        tier_two, "finish_workspace", lambda e, names, cfg: {"research": {"business_empty": True}}
    )
    _setup(isa, "--page", _PAGE, "--with", "research", "--yes")
    out = capsys.readouterr().out
    assert (
        "3. In an editor: open config/research.json and write one line about your business" in out
    )


def test_build_notion_failure_after_the_ids_land_names_the_retry_command(monkeypatch, tmp_path):
    from cli import destinations as tier_two

    isa, calls = _setup_world(monkeypatch, tmp_path)

    def fail(env, names, cfg):
        raise RuntimeError("columns refused")

    monkeypatch.setattr(tier_two, "finish_workspace", fail)
    with pytest.raises(SystemExit) as exc:
        _setup(isa, "--page", _PAGE, "--with", "research,knowledge", "--yes")
    assert "run isa build-notion --with knowledge,research again" in str(exc.value)

    (tmp_path / "again").mkdir()
    isa, calls = _setup_world(monkeypatch, tmp_path / "again")
    monkeypatch.setattr(isa, "ensure_schema", lambda e: (_ for _ in ()).throw(RuntimeError("x")))
    with pytest.raises(SystemExit) as exc:
        _setup(isa, "--page", _PAGE, "--yes")
    assert str(exc.value).endswith("run isa build-notion again.")


def _knowledge_plan_world(monkeypatch, tmp_path):
    plan = {
        "page_title": "T",
        "intro": False,
        "sections": ["knowledge"],
        "databases": ["NOTION_KNOWLEDGE_DATABASE_ID"],
    }
    isa, calls = _setup_world(monkeypatch, tmp_path, plan=plan)
    monkeypatch.setattr(
        isa,
        "apply_workspace",
        lambda c, p, pl, s, e: ({"NOTION_KNOWLEDGE_DATABASE_ID": "k" * 32}, None),
    )
    return isa, calls


def test_build_notion_guard_line_names_the_real_path_and_only_when_it_will_be_written(
    monkeypatch, tmp_path, capsys
):
    isa, calls = _knowledge_plan_world(monkeypatch, tmp_path)
    import dataclasses

    real = isa._load_env()
    monkeypatch.setattr(
        isa, "_load_env", lambda: dataclasses.replace(real, kb_user_blocks="mine/b.json")
    )
    _setup(isa, "--page", _PAGE, "--with", "knowledge", "--yes")
    out = capsys.readouterr().out
    assert out.count("mine/     b.json   (keeps ISA off your own text") == 1  # plan only
    (tmp_path / "mine").mkdir()
    (tmp_path / "mine" / "b.json").write_text("{}")
    _setup(isa, "--page", _PAGE, "--with", "knowledge", "--yes")
    assert "b.json" not in capsys.readouterr().out


def test_build_notion_finish_ticks_the_guard_file_only_when_it_was_made(
    monkeypatch, tmp_path, capsys
):
    from cli import destinations as tier_two

    isa, calls = _knowledge_plan_world(monkeypatch, tmp_path)
    monkeypatch.setattr(
        tier_two,
        "finish_workspace",
        lambda e, n, c: {"knowledge": {"sample_topics": ["a"], "guard_file": False}},
    )
    _setup(isa, "--page", _PAGE, "--with", "knowledge", "--yes")
    finish = capsys.readouterr().out.split("Done.")[1]
    assert "data/" not in finish
    monkeypatch.setattr(
        tier_two,
        "finish_workspace",
        lambda e, n, c: {"knowledge": {"sample_topics": ["a"], "guard_file": True}},
    )
    _setup(isa, "--page", _PAGE, "--with", "knowledge", "--yes")
    assert "✓ data/     kb-user-blocks.json" in capsys.readouterr().out.split("Done.")[1]


def test_setup_with_nothing_to_do_says_so_and_asks_nothing(monkeypatch, tmp_path, capsys):
    empty = {"intro": False, "sections": [], "databases": []}
    isa, calls = _setup_world(
        monkeypatch, tmp_path, plan=empty, env_text=f"NOTION_PARENT_PAGE_ID={_PAGE}\n"
    )
    (tmp_path / "config" / "run.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(isa.sys, "stdin", types.SimpleNamespace(isatty=lambda: False))
    _setup(isa, "--page", _PAGE)
    assert [c[0] for c in calls] == ["plan"]
    assert "Nothing to build — your workspace is already in place." in capsys.readouterr().out


def test_setup_an_unstored_parent_page_is_work(monkeypatch, tmp_path):
    empty = {"intro": False, "sections": [], "databases": []}
    isa, calls = _setup_world(monkeypatch, tmp_path, plan=empty)
    (tmp_path / "config" / "run.json").write_text("{}", encoding="utf-8")
    _setup(isa, "--page", _PAGE, "--yes")
    assert ("parent", {"NOTION_PARENT_PAGE_ID": _PAGE}) in calls


def test_setup_names_a_malformed_stored_page_as_coming_from_env(monkeypatch, tmp_path):
    isa, calls = _setup_world(monkeypatch, tmp_path, env_text="NOTION_PARENT_PAGE_ID=junk\n")
    with pytest.raises(SystemExit, match="NOTION_PARENT_PAGE_ID in .env"):
        _setup(isa, "--yes")
    assert calls == []


def test_setup_plan_lists_env_lines_and_checks(monkeypatch, tmp_path, capsys):
    isa, calls = _setup_world(monkeypatch, tmp_path)
    monkeypatch.setattr(isa.sys, "stdin", types.SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(isa.tui, "confirm_action", lambda *a, **k: "cancel")
    _setup(isa, "--page", _PAGE, "--with", "knowledge")
    out = capsys.readouterr().out
    assert 'In Notion — inside "Test Page":' in out
    assert "└─ Insta Saves" in out and "(database)" in out
    assert ".env      your page link and 1 database id added" in out
    assert "config/   run.json, routes.json" in out


def test_setup_plan_time_failure_is_a_clean_exit(monkeypatch, tmp_path):
    isa, calls = _setup_world(monkeypatch, tmp_path)

    def refuse(*args):
        raise ValueError("bad readme passage")

    monkeypatch.setattr(isa, "help_missing", refuse)
    with pytest.raises(SystemExit, match="isa build-notion: bad readme passage"):
        _setup(isa, "--page", _PAGE, "--yes")
    assert "parent" not in [c[0] for c in calls]


def test_setup_apply_time_failure_is_a_clean_exit(monkeypatch, tmp_path):
    isa, calls = _setup_world(monkeypatch, tmp_path)

    def fail(*args):
        raise FileNotFoundError("missing example config: run.example.json")

    monkeypatch.setattr(isa, "copy_examples", fail)
    with pytest.raises(SystemExit, match="isa build-notion: missing example config") as exc:
        _setup(isa, "--page", _PAGE, "--yes")
    assert "already created is kept" in str(exc.value)


def test_setup_missing_example_stops_before_the_prompt_and_writes_nothing(monkeypatch, tmp_path):
    isa, calls = _setup_world(monkeypatch, tmp_path)
    (tmp_path / "config" / "run.example.json").unlink()
    with pytest.raises(
        SystemExit, match="run isa build-notion from the repo folder.*run.example.json"
    ):
        _setup(isa, "--page", _PAGE)
    assert calls == []


def test_setup_passes_the_new_help_page_id_and_prints_plain_finish(
    monkeypatch, tmp_path, capsys
):
    isa, calls = _setup_world(monkeypatch, tmp_path)
    seen = {}
    monkeypatch.setattr(isa, "apply_workspace", lambda c, p, pl, s, e: ({}, "help-id"))
    monkeypatch.setattr(
        isa,
        "ensure_help",
        lambda c, p, r, t, page_id=None: seen.update(page_id=page_id)
        or {"created": True, "added": {}},
    )
    from cli import destinations as tier_two

    monkeypatch.setattr(
        tier_two,
        "finish_workspace",
        lambda e, names, cfg: {"knowledge": {"guard_file": True}},
    )
    _setup(isa, "--page", _PAGE, "--with", "knowledge", "--yes")
    assert seen["page_id"] == "help-id"
    out = capsys.readouterr().out
    assert "Done." in out and "✓ Insta Saves" not in out
    assert "guard" not in out


def _notion_error():
    import httpx
    from notion_client import APIResponseError

    return APIResponseError("unauthorized", 401, "token refused", httpx.Headers(), "{}")


def test_setup_plan_time_notion_errors_are_a_clean_exit(monkeypatch, tmp_path):
    from notion_client.errors import RequestTimeoutError

    for number, error in enumerate((_notion_error(), RequestTimeoutError())):
        (tmp_path / str(number)).mkdir()
        isa, calls = _setup_world(monkeypatch, tmp_path / str(number))

        def refuse(*args, error=error):
            raise error

        monkeypatch.setattr(isa, "plan_workspace", refuse)
        with pytest.raises(SystemExit, match="isa build-notion:") as exc:
            _setup(isa, "--page", _PAGE, "--yes")
        assert "already created" not in str(exc.value)


def test_setup_apply_time_notion_errors_are_a_clean_exit(monkeypatch, tmp_path):
    from notion_client.errors import RequestTimeoutError

    for number, error in enumerate((_notion_error(), RequestTimeoutError())):
        (tmp_path / str(number)).mkdir()
        isa, calls = _setup_world(monkeypatch, tmp_path / str(number))

        def refuse(*args, error=error):
            raise error

        monkeypatch.setattr(isa, "apply_workspace", refuse)
        with pytest.raises(SystemExit, match="isa build-notion:") as exc:
            _setup(isa, "--page", _PAGE, "--yes")
        assert "already created is kept" in str(exc.value)


def test_setup_puts_every_created_id_on_its_env_field(monkeypatch, tmp_path):
    isa, calls = _setup_world(monkeypatch, tmp_path)
    ids = {key: str(n) * 32 for n, key in enumerate(isa._SETUP_ENV_FIELDS)}
    monkeypatch.setattr(isa, "apply_workspace", lambda c, p, pl, s, e: (ids, None))
    seen = {}
    monkeypatch.setattr(isa, "ensure_schema", lambda e: seen.update(vars(e)))
    _setup(isa, "--page", _PAGE, "--with", "all", "--yes")
    assert {seen[field] for field in isa._SETUP_ENV_FIELDS.values()} == set(ids.values())
    assert len(seen) > 5 and all(seen[f] for f in isa._SETUP_ENV_FIELDS.values())


def test_setup_with_names_still_finishes_when_the_workspace_is_complete(monkeypatch, tmp_path):
    empty = {"intro": False, "sections": [], "databases": []}
    isa, calls = _setup_world(monkeypatch, tmp_path, plan=empty)
    for name in ("run", "routes", "meals"):
        (tmp_path / "config" / f"{name}.json").write_text("{}", encoding="utf-8")
    _setup(isa, "--page", _PAGE, "--with", "meals", "--yes")
    assert ("finish", ["meals"]) in calls


def test_setup_help_gaps_alone_are_work(monkeypatch, tmp_path, capsys):
    empty = {"intro": False, "sections": [], "databases": []}
    isa, calls = _setup_world(monkeypatch, tmp_path, plan=empty, help_gaps={"run": ["archive"]})
    (tmp_path / "config" / "run.json").write_text("{}", encoding="utf-8")
    _setup(isa, "--page", _PAGE, "--yes")
    assert "help" in [c[0] for c in calls]


# --- cli.destinations: the workspace entries -----------------------------------------------


def test_workspace_sections_and_examples_use_the_canonical_order():
    assert [s.key for s in dest.workspace_sections(["research", "knowledge"])] == [
        "knowledge",
        "research",
    ]
    assert dest.workspace_examples(["research", "meals"]) == ["routes", "meals", "research"]
    assert dest.workspace_examples([]) == []
    with pytest.raises(ValueError, match="bogus"):
        dest.workspace_sections(["bogus"])


def _finish_world(monkeypatch, tmp_path, plans, business="Acme", empty=True):
    from insta_save.destinations.biz_research_log import notion as intel
    from insta_save.destinations.knowledge_extract import notion as knowledge
    from insta_save.destinations.recipes import notion as recipes

    calls = []
    monkeypatch.setattr(dest, "ensure_routing_schema", lambda e: calls.append("routing"))
    monkeypatch.setattr(dest, "_topics_database_is_empty", lambda e: empty)
    monkeypatch.setattr(dest, "load_recipes", lambda p: "RCFG")
    monkeypatch.setattr(
        dest, "load_intel_config", lambda p: types.SimpleNamespace(business=business)
    )
    monkeypatch.setattr(knowledge, "plan_setup", lambda e: plans["knowledge"])
    monkeypatch.setattr(knowledge, "setup", lambda e: calls.append("ke-setup") or {"ok": 1})
    monkeypatch.setattr(
        knowledge, "create_sample_topics", lambda e, t: calls.append(("topics", t)) or ["x"]
    )
    monkeypatch.setattr(recipes, "plan_setup", lambda e, c: plans["meals"])
    monkeypatch.setattr(recipes, "setup", lambda e, c: calls.append(("rc-setup", c)) or {"ok": 1})
    monkeypatch.setattr(intel, "plan_intel_schema", lambda e, c: plans["research"])
    monkeypatch.setattr(
        intel,
        "apply_intel_schema",
        lambda e, p, d, c: calls.append(("intel-apply", str(d))) or {"ok": 1},
    )
    env = types.SimpleNamespace(
        kb_user_blocks=str(tmp_path / "data" / "kb.json"), data_dir=str(tmp_path / "data")
    )
    return env, calls


def test_finish_workspace_runs_each_name_after_one_routing_schema(monkeypatch, tmp_path):
    plans = {"knowledge": {"a": True}, "meals": {"a": True}, "research": {"a": True}}
    env, calls = _finish_world(monkeypatch, tmp_path, plans)
    summary = dest.finish_workspace(env, ["research", "knowledge", "meals"], tmp_path)
    assert calls[0] == "routing" and calls.count("routing") == 1
    assert calls[1:] == [
        "ke-setup",
        ("topics", ("Tips & How-tos", "Ideas & Inspiration", "Tools & Resources")),
        ("rc-setup", "RCFG"),
        ("intel-apply", str(tmp_path / "data" / "idb")),
    ]
    assert (tmp_path / "data" / "kb.json").exists()
    assert list(summary) == ["knowledge", "meals", "research"]
    assert "business_empty" not in summary["research"]


def test_finish_workspace_skips_setups_with_nothing_to_do(monkeypatch, tmp_path):
    plans = {"knowledge": {"a": None}, "meals": {"a": False}, "research": {"a": []}}
    env, calls = _finish_world(monkeypatch, tmp_path, plans, business=None)
    summary = dest.finish_workspace(env, ["knowledge", "meals", "research"], tmp_path)
    assert calls == [
        "routing",
        ("topics", ("Tips & How-tos", "Ideas & Inspiration", "Tools & Resources")),
    ]
    assert summary["research"]["business_empty"] is True


def test_finish_workspace_writes_the_guard_file_before_the_samples(monkeypatch, tmp_path):
    from insta_save.destinations.knowledge_extract import notion as knowledge

    plans = {"knowledge": {"a": None}, "meals": {}, "research": {}}
    env, calls = _finish_world(monkeypatch, tmp_path, plans)

    def fail(e, titles):
        assert (tmp_path / "data" / "kb.json").exists()
        raise RuntimeError("sample create failed")

    monkeypatch.setattr(knowledge, "create_sample_topics", fail)
    with pytest.raises(RuntimeError):
        dest.finish_workspace(env, ["knowledge"], tmp_path)


def test_finish_workspace_leaves_a_topics_database_with_pages_alone(monkeypatch, tmp_path):
    plans = {"knowledge": {"a": True}, "meals": {}, "research": {}}
    env, calls = _finish_world(monkeypatch, tmp_path, plans, empty=False)
    summary = dest.finish_workspace(env, ["knowledge"], tmp_path)
    assert calls == ["routing", "ke-setup"]
    assert not (tmp_path / "data" / "kb.json").exists()
    assert summary["knowledge"]["note"] == (
        "Knowledge Extract already has pages, so no sample topics were added."
    )


def test_topics_database_is_empty_asks_for_one_page(monkeypatch):
    seen = {}

    class Fake:
        def __init__(self, auth):
            self.data_sources = self

        def query(self, data_source, **kwargs):
            seen.update(kwargs)
            return {"results": seen.get("rows", [])}

    monkeypatch.setattr(dest, "Client", Fake)
    monkeypatch.setattr(dest, "_get_data_source_id", lambda c, d: "ds")
    env = types.SimpleNamespace(notion_token="t", notion_knowledge_database_id="k")
    assert dest._topics_database_is_empty(env) is True
    assert seen["page_size"] == 1
    seen["rows"] = [{"id": "p"}]
    assert dest._topics_database_is_empty(env) is False


def test_finish_workspace_only_touches_the_named_destinations(monkeypatch, tmp_path):
    plans = {"knowledge": {"a": True}, "meals": {"a": True}, "research": {"a": True}}
    env, calls = _finish_world(monkeypatch, tmp_path, plans)
    dest.finish_workspace(env, ["meals"], tmp_path)
    assert calls == ["routing", ("rc-setup", "RCFG")]
    assert dest.finish_workspace(env, [], tmp_path) == {}
    with pytest.raises(ValueError):
        dest.finish_workspace(env, ["bogus"], tmp_path)


def test_old_stage_names_are_not_accepted(capsys):
    for old in ("distribute", "recipe", "intel"):
        with pytest.raises(SystemExit):
            isa.build_parser().parse_args(["run", "--stage", old])


def test_add_columns_only_with_a_destination_stage():
    with pytest.raises(
        SystemExit, match="--add-columns: only with --stage knowledge, meals or research"
    ):
        isa.main(["run", "--stage", "route", "--add-columns"])


def test_run_stage_discover_points_to_the_discover_command():
    import cli.isa as isa

    args = isa.build_parser().parse_args(["run", "--stage", "discover"])
    with pytest.raises(SystemExit) as exc:
        isa.dispatch_run(args)
    assert str(exc.value) == "isa run --stage discover: not a run stage — use isa discover"
