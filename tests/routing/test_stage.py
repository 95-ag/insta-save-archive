import pytest

import insta_save.routing.stage as route
from insta_save.routing import notion as route_notion
from insta_save.routing.config import Routes


@pytest.fixture(autouse=True)
def schema_calls(monkeypatch):
    calls = []
    monkeypatch.setattr(route, "ensure_routing_schema", lambda env: calls.append(env))
    return calls


class _Cfg:
    def group_of(self, name): return {"a-coll": "Biz", "art-coll": "Art"}.get(name, "uncategorized")

    def enrich_group(self, names):
        """Mirrors CollectionsConfig: the last group among extract=yes collections; here
        only `art-coll` and `a-coll` extract, and `det-coll` is deterministic."""
        groups = [self.group_of(n) for n in names if n in ("a-coll", "art-coll")]
        return groups[-1] if groups else None


def _item(pid="p1", tags=None, collections=None):
    return {"page_id": pid, "source_id": pid, "tags": tags or [], "collections": collections or []}


def test_route_item_routes_on_tag(monkeypatch):
    written = {}
    monkeypatch.setattr(route, "write_route", lambda env, page_id, target: written.update({page_id: target}))
    routes = Routes(by_tag=[("tool", "ToolsDB")])
    assert route._route_item(None, _item(tags=["tool"]), routes, _Cfg()) == "routed"
    assert written == {"p1": "ToolsDB"}


def test_route_item_unrouted_when_no_mapping(monkeypatch):
    monkeypatch.setattr(route, "write_route", lambda *a: (_ for _ in ()).throw(AssertionError("should not write")))
    assert route._route_item(None, _item(tags=["x"]), Routes(), _Cfg()) == "unrouted"


def test_route_item_dry_run_does_not_write(monkeypatch):
    monkeypatch.setattr(route, "write_route", lambda *a: (_ for _ in ()).throw(AssertionError("dry-run wrote")))
    assert route._route_item(None, _item(tags=["tool"]), Routes(by_tag=[("tool", "T")]), _Cfg(), dry_run=True) == "routed"


def test_route_item_routes_on_collection(monkeypatch):
    written = {}
    monkeypatch.setattr(route, "write_route", lambda env, page_id, target: written.update({page_id: target}))
    routes = Routes(by_collection={"a-coll": "CollDB"})
    assert route._route_item(None, _item(collections=["a-coll"]), routes, _Cfg()) == "routed"
    assert written == {"p1": "CollDB"}


def test_route_item_routes_on_group(monkeypatch):
    written = {}
    monkeypatch.setattr(route, "write_route", lambda env, page_id, target: written.update({page_id: target}))
    routes = Routes(by_group={"Biz": "BizDB"})
    # "a-coll" maps to "Biz" via _Cfg.group_of
    assert route._route_item(None, _item(collections=["a-coll"]), routes, _Cfg()) == "routed"
    assert written == {"p1": "BizDB"}


def test_route_item_tag_wins_over_collection(monkeypatch):
    written = {}
    monkeypatch.setattr(route, "write_route", lambda env, page_id, target: written.update({page_id: target}))
    routes = Routes(by_tag=[("tool", "TagDB")], by_collection={"a-coll": "CollDB"})
    assert route._route_item(None, _item(tags=["tool"], collections=["a-coll"]), routes, _Cfg()) == "routed"
    assert written == {"p1": "TagDB"}


# ---------------------------------------------------------------------------
# Item 3: dry_run=True forces write_delay=0 regardless of the caller's value
# ---------------------------------------------------------------------------

def test_run_route_stage_dry_run_forces_write_delay_zero(monkeypatch):
    """When dry_run=True, run_route_stage must pass write_delay=0 to run_priority_stage
    regardless of the write_delay argument supplied by the caller."""
    captured = {}

    def _fake_runner(env, status, fn, progress, *, limit=None, group=None,
                     collections_cfg=None, stage_key=None, bar_label=None,
                     write_delay=0.0, delay_on=None, **_kw):
        captured["write_delay"] = write_delay
        return {}

    monkeypatch.setattr(route, "run_priority_stage", _fake_runner)
    route.run_route_stage(None, Routes(), _Cfg(), None,
                          dry_run=True, write_delay=0.5)
    assert captured["write_delay"] == 0


def test_run_route_stage_non_dry_passes_write_delay(monkeypatch):
    """When dry_run=False, run_route_stage forwards the write_delay argument unchanged."""
    captured = {}

    def _fake_runner(env, status, fn, progress, *, limit=None, group=None,
                     collections_cfg=None, stage_key=None, bar_label=None,
                     write_delay=0.0, delay_on=None, **_kw):
        captured["write_delay"] = write_delay
        return {}

    monkeypatch.setattr(route, "run_priority_stage", _fake_runner)
    route.run_route_stage(None, Routes(), _Cfg(), None,
                          dry_run=False, write_delay=0.7)
    assert captured["write_delay"] == 0.7


# ---------------------------------------------------------------------------
# Task 5: re-evaluate already-Routed items against the current routes
# ---------------------------------------------------------------------------

def _routed_item(pid="p1", tags=None, collections=None, route_target="Old"):
    return {"page_id": pid, "source_id": pid, "tags": tags or [], "collections": collections or [],
            "route_target": route_target}


def test_reroute_item_unchanged_when_target_matches(monkeypatch):
    monkeypatch.setattr(route, "write_route", lambda *a: (_ for _ in ()).throw(AssertionError("should not write")))
    monkeypatch.setattr(route, "write_unroute", lambda *a: (_ for _ in ()).throw(AssertionError("should not write")))
    routes = Routes(by_tag=[("tool", "ToolsDB")])
    moves = {}
    item = _routed_item(tags=["tool"], route_target="ToolsDB")
    assert route._reroute_item(None, item, routes, _Cfg(), moves) == "unchanged"
    assert moves == {}


def test_reroute_item_rerouted_on_new_target(monkeypatch):
    written = {}
    monkeypatch.setattr(route, "write_route", lambda env, page_id, target: written.update({page_id: target}))
    routes = Routes(by_tag=[("tool", "NewDB")])
    moves = {}
    item = _routed_item(tags=["tool"], route_target="OldDB")
    assert route._reroute_item(None, item, routes, _Cfg(), moves) == "rerouted"
    assert written == {"p1": "NewDB"}
    assert moves == {("OldDB", "NewDB"): 1}


def test_reroute_item_unrouted_when_no_mapping_writes_unroute(monkeypatch):
    unrouted = {}
    monkeypatch.setattr(route, "write_route", lambda *a: (_ for _ in ()).throw(AssertionError("should not route")))
    monkeypatch.setattr(route, "write_unroute", lambda env, page_id: unrouted.update({page_id: True}))
    routes = Routes()  # no mapping at all
    moves = {}
    item = _routed_item(tags=["x"], route_target="OldDB")
    assert route._reroute_item(None, item, routes, _Cfg(), moves) == "unrouted"
    assert unrouted == {"p1": True}
    assert moves == {("OldDB", None): 1}


def test_reroute_item_none_target_and_none_current_still_unroutes(monkeypatch):
    """A Routed item stuck with route_target already None must not be 'unchanged' forever
    — if it still resolves to no route, it goes back to Tagged so distribute isn't
    perpetually blind to it."""
    unrouted = {}
    monkeypatch.setattr(route, "write_route", lambda *a: (_ for _ in ()).throw(AssertionError("should not route")))
    monkeypatch.setattr(route, "write_unroute", lambda env, page_id: unrouted.update({page_id: True}))
    moves = {}
    item = _routed_item(tags=["x"], route_target=None)
    assert route._reroute_item(None, item, Routes(), _Cfg(), moves) == "unrouted"
    assert unrouted == {"p1": True}
    assert moves == {(None, None): 1}


def test_reroute_item_dry_run_does_not_write(monkeypatch):
    monkeypatch.setattr(route, "write_route", lambda *a: (_ for _ in ()).throw(AssertionError("dry-run wrote")))
    monkeypatch.setattr(route, "write_unroute", lambda *a: (_ for _ in ()).throw(AssertionError("dry-run wrote")))
    routes = Routes(by_tag=[("tool", "NewDB")])
    moves = {}
    item = _routed_item(tags=["tool"], route_target="OldDB")
    assert route._reroute_item(None, item, routes, _Cfg(), moves, dry_run=True) == "rerouted"
    assert moves == {("OldDB", "NewDB"): 1}


def test_reroute_item_counts_repeated_moves(monkeypatch):
    monkeypatch.setattr(route, "write_route", lambda *a: None)
    routes = Routes(by_tag=[("tool", "NewDB")])
    moves = {}
    route._reroute_item(None, _routed_item(pid="p1", tags=["tool"], route_target="OldDB"), routes, _Cfg(), moves)
    route._reroute_item(None, _routed_item(pid="p2", tags=["tool"], route_target="OldDB"), routes, _Cfg(), moves)
    assert moves == {("OldDB", "NewDB"): 2}


# ---------------------------------------------------------------------------
# R5 fix 3: stale-read guard around the real write
# ---------------------------------------------------------------------------

def test_reroute_item_guarded_dry_run_makes_no_retrieve_call(monkeypatch):
    monkeypatch.setattr(route, "get_item_status",
                        lambda *a: (_ for _ in ()).throw(AssertionError("dry-run read status")))
    monkeypatch.setattr(route, "write_route", lambda *a: (_ for _ in ()).throw(AssertionError("dry-run wrote")))
    routes = Routes(by_tag=[("tool", "NewDB")])
    moves = {}
    item = _routed_item(tags=["tool"], route_target="OldDB")
    assert route._reroute_item_guarded(None, item, routes, _Cfg(), moves, dry_run=True) == "rerouted"
    assert moves == {("OldDB", "NewDB"): 1}


def test_reroute_item_guarded_unchanged_makes_no_retrieve_call(monkeypatch):
    monkeypatch.setattr(route, "get_item_status",
                        lambda *a: (_ for _ in ()).throw(AssertionError("unchanged read status")))
    routes = Routes(by_tag=[("tool", "ToolsDB")])
    moves = {}
    item = _routed_item(tags=["tool"], route_target="ToolsDB")
    assert route._reroute_item_guarded(None, item, routes, _Cfg(), moves) == "unchanged"
    assert moves == {}


def test_reroute_item_guarded_skips_stale_candidate_with_no_write(monkeypatch):
    """A candidate whose live status has already moved past Routed (e.g. distribute
    settled it) is skipped — no write, no move recorded."""
    monkeypatch.setattr(route, "get_item_status", lambda env, page_id: "Distributed")
    monkeypatch.setattr(route, "write_route", lambda *a: (_ for _ in ()).throw(AssertionError("should not write")))
    monkeypatch.setattr(route, "write_unroute", lambda *a: (_ for _ in ()).throw(AssertionError("should not write")))
    routes = Routes(by_tag=[("tool", "NewDB")])
    moves = {}
    item = _routed_item(tags=["tool"], route_target="OldDB")
    assert route._reroute_item_guarded(None, item, routes, _Cfg(), moves) == "skipped_stale"
    assert moves == {}


def test_reroute_item_guarded_writes_when_still_routed(monkeypatch):
    written = {}
    monkeypatch.setattr(route, "get_item_status", lambda env, page_id: "Routed")
    monkeypatch.setattr(route, "write_route", lambda env, page_id, target: written.update({page_id: target}))
    routes = Routes(by_tag=[("tool", "NewDB")])
    moves = {}
    item = _routed_item(tags=["tool"], route_target="OldDB")
    assert route._reroute_item_guarded(None, item, routes, _Cfg(), moves) == "rerouted"
    assert written == {"p1": "NewDB"}
    assert moves == {("OldDB", "NewDB"): 1}


def test_run_reroute_stage_reads_routed_status(monkeypatch):
    """run_reroute_stage must read the Routed status, never Tagged/Distributed/Misrouted."""
    captured = {}

    def _fake_runner(env, status, fn, progress, *, limit=None, group=None,
                     collections_cfg=None, stage_key=None, bar_label=None,
                     write_delay=0.0, delay_on=None, **_kw):
        captured["status"] = status
        return {}

    monkeypatch.setattr(route, "run_priority_stage", _fake_runner)
    route.run_reroute_stage(None, Routes(), _Cfg(), None)
    assert captured["status"] == "Routed"


def test_run_reroute_stage_dry_run_forces_write_delay_zero(monkeypatch):
    captured = {}

    def _fake_runner(env, status, fn, progress, *, limit=None, group=None,
                     collections_cfg=None, stage_key=None, bar_label=None,
                     write_delay=0.0, delay_on=None, **_kw):
        captured["write_delay"] = write_delay
        return {}

    monkeypatch.setattr(route, "run_priority_stage", _fake_runner)
    route.run_reroute_stage(None, Routes(), _Cfg(), None, dry_run=True, write_delay=0.5)
    assert captured["write_delay"] == 0


def test_run_reroute_stage_non_dry_passes_write_delay(monkeypatch):
    captured = {}

    def _fake_runner(env, status, fn, progress, *, limit=None, group=None,
                     collections_cfg=None, stage_key=None, bar_label=None,
                     write_delay=0.0, delay_on=None, **_kw):
        captured["write_delay"] = write_delay
        return {}

    monkeypatch.setattr(route, "run_priority_stage", _fake_runner)
    route.run_reroute_stage(None, Routes(), _Cfg(), None, dry_run=False, write_delay=0.7)
    assert captured["write_delay"] == 0.7


def test_run_reroute_stage_returns_counts_and_moves(monkeypatch):
    """run_reroute_stage drives process_fn over the fake items and aggregates the
    per-item counters + moves the runner never sees itself."""
    routes = Routes(by_tag=[("tool", "NewDB")])
    items = [
        _routed_item(pid="p1", tags=["tool"], route_target="OldDB"),   # rerouted OldDB->NewDB
        _routed_item(pid="p2", tags=["tool"], route_target="NewDB"),   # unchanged
        _routed_item(pid="p3", tags=[], route_target="OldDB"),         # unrouted OldDB->None
    ]

    def _fake_runner(env, status, fn, progress, *, limit=None, group=None,
                     collections_cfg=None, stage_key=None, bar_label=None,
                     write_delay=0.0, delay_on=None, **_kw):
        counts = {}
        for it in items:
            counter = fn(env, it, None)
            counts[counter] = counts.get(counter, 0) + 1
        counts.setdefault("failed", 0)
        return counts

    monkeypatch.setattr(route, "run_priority_stage", _fake_runner)
    monkeypatch.setattr(route, "write_route", lambda *a: None)
    monkeypatch.setattr(route, "write_unroute", lambda *a: None)
    # run_reroute_stage now drives _reroute_item_guarded, which re-reads live status
    # before a real write (R5 fix 3) — every item here is still genuinely Routed.
    monkeypatch.setattr(route, "get_item_status", lambda env, page_id: "Routed")

    r = route.run_reroute_stage(None, routes, _Cfg(), None)
    assert r["rerouted"] == 1 and r["unchanged"] == 1 and r["unrouted"] == 1 and r["failed"] == 0
    assert r["moves"] == {("OldDB", "NewDB"): 1, ("OldDB", None): 1}


# ---------------------------------------------------------------------------
# P4: the item's primary topic decides the target when it has a by_tag rule
# ---------------------------------------------------------------------------

_P4_ROUTES = Routes(by_tag=[("web-dev", "WebDB"), ("ui-ux", "UiDB")])


def test_route_item_routes_on_primary_topic_over_a_higher_ranked_tag(monkeypatch):
    written = {}
    monkeypatch.setattr(route, "write_route", lambda env, page_id, target: written.update({page_id: target}))
    item = _item(tags=["web-dev", "ui-ux"])
    item["primary_topic"] = "ui-ux"
    assert route._route_item(None, item, _P4_ROUTES, _Cfg()) == "routed"
    assert written == {"p1": "UiDB"}


def test_route_item_falls_back_to_tag_order_without_a_primary_topic(monkeypatch):
    written = {}
    monkeypatch.setattr(route, "write_route", lambda env, page_id, target: written.update({page_id: target}))
    assert route._route_item(None, _item(tags=["web-dev", "ui-ux"]), _P4_ROUTES, _Cfg()) == "routed"
    assert written == {"p1": "WebDB"}


# ---------------------------------------------------------------------------
# Review fix round 1 (Fix 2): _route_item / run_route_stage track the same
# decided-by-primary-vs-order breakdown as reroute.
# ---------------------------------------------------------------------------

def test_route_item_records_a_primary_decision_when_it_changes_the_destination(monkeypatch):
    monkeypatch.setattr(route, "write_route", lambda *a: None)
    decided = {}
    item = _item(tags=["web-dev", "ui-ux"])
    item["primary_topic"] = "ui-ux"
    assert route._route_item(None, item, _P4_ROUTES, _Cfg(), decided=decided) == "routed"
    assert decided == {"primary": 1}


def test_route_item_records_an_order_decision_without_a_primary_topic(monkeypatch):
    monkeypatch.setattr(route, "write_route", lambda *a: None)
    decided = {}
    item = _item(tags=["web-dev", "ui-ux"])
    assert route._route_item(None, item, _P4_ROUTES, _Cfg(), decided=decided) == "routed"
    assert decided == {"order": 1}


def test_route_item_records_an_order_decision_when_primary_topic_agrees_with_tag_order(monkeypatch):
    monkeypatch.setattr(route, "write_route", lambda *a: None)
    decided = {}
    item = _item(tags=["web-dev"])
    item["primary_topic"] = "web-dev"
    assert route._route_item(None, item, _P4_ROUTES, _Cfg(), decided=decided) == "routed"
    assert decided == {"order": 1}


def test_route_item_dry_run_records_the_decision_without_writing(monkeypatch):
    monkeypatch.setattr(route, "write_route", lambda *a: (_ for _ in ()).throw(AssertionError("dry-run wrote")))
    decided = {}
    item = _item(tags=["web-dev", "ui-ux"])
    item["primary_topic"] = "ui-ux"
    assert route._route_item(None, item, _P4_ROUTES, _Cfg(), dry_run=True, decided=decided) == "routed"
    assert decided == {"primary": 1}


def test_route_item_unrouted_item_records_no_decision(monkeypatch):
    monkeypatch.setattr(route, "write_route", lambda *a: (_ for _ in ()).throw(AssertionError("should not write")))
    decided = {}
    assert route._route_item(None, _item(tags=["nope"]), _P4_ROUTES, _Cfg(), decided=decided) == "unrouted"
    assert decided == {}


def test_route_item_failed_write_records_no_decision(monkeypatch):
    def _boom(*a):
        raise RuntimeError("notion write failed")
    monkeypatch.setattr(route, "write_route", _boom)
    decided = {}
    item = _item(tags=["web-dev"])
    with pytest.raises(RuntimeError):
        route._route_item(None, item, _P4_ROUTES, _Cfg(), decided=decided)
    assert decided == {}


def test_run_route_stage_returns_decided_by_counts(monkeypatch):
    items = [
        _item(pid="p1", tags=["web-dev", "ui-ux"]),
        _item(pid="p2", tags=["web-dev"]),
        _item(pid="p3", tags=["nope"]),
    ]
    items[0]["primary_topic"] = "ui-ux"

    def _fake_runner(env, status, fn, progress, *, limit=None, group=None,
                     collections_cfg=None, stage_key=None, bar_label=None,
                     write_delay=0.0, delay_on=None, **_kw):
        counts = {}
        for it in items:
            counter = fn(env, it, None)
            counts[counter] = counts.get(counter, 0) + 1
        counts.setdefault("failed", 0)
        return counts

    monkeypatch.setattr(route, "run_priority_stage", _fake_runner)
    monkeypatch.setattr(route, "write_route", lambda *a: None)

    r = route.run_route_stage(None, _P4_ROUTES, _Cfg(), None)
    assert r["routed"] == 2 and r["unrouted"] == 1
    assert r["decided_by"] == {"primary": 1, "order": 1}


def test_run_route_stage_dry_run_reports_decided_by_without_writing(monkeypatch):
    items = [_item(pid="p1", tags=["web-dev"])]

    def _fake_runner(env, status, fn, progress, *, limit=None, group=None,
                     collections_cfg=None, stage_key=None, bar_label=None,
                     write_delay=0.0, delay_on=None, **_kw):
        counts = {}
        for it in items:
            counter = fn(env, it, None)
            counts[counter] = counts.get(counter, 0) + 1
        counts.setdefault("failed", 0)
        return counts

    monkeypatch.setattr(route, "run_priority_stage", _fake_runner)
    monkeypatch.setattr(route, "write_route",
                        lambda *a: (_ for _ in ()).throw(AssertionError("dry-run wrote")))

    r = route.run_route_stage(None, _P4_ROUTES, _Cfg(), None, dry_run=True)
    assert r["routed"] == 1
    assert r["decided_by"] == {"primary": 0, "order": 1}


def test_run_route_stage_reports_zero_decisions_when_nothing_routed(monkeypatch):
    def _fake_runner(env, status, fn, progress, *, limit=None, group=None,
                     collections_cfg=None, stage_key=None, bar_label=None,
                     write_delay=0.0, delay_on=None, **_kw):
        return {"failed": 0}

    monkeypatch.setattr(route, "run_priority_stage", _fake_runner)
    r = route.run_route_stage(None, _P4_ROUTES, _Cfg(), None)
    assert r["decided_by"] == {"primary": 0, "order": 0}


def test_reroute_item_moves_an_item_its_primary_topic_points_elsewhere(monkeypatch):
    written = {}
    monkeypatch.setattr(route, "write_route", lambda env, page_id, target: written.update({page_id: target}))
    moves, decided = {}, {}
    item = _routed_item(tags=["web-dev", "ui-ux"], route_target="WebDB")
    item["primary_topic"] = "ui-ux"
    assert route._reroute_item(None, item, _P4_ROUTES, _Cfg(), moves, decided=decided) == "rerouted"
    assert written == {"p1": "UiDB"}
    assert moves == {("WebDB", "UiDB"): 1}
    assert decided == {"primary": 1}


def test_reroute_item_records_an_order_decision_without_a_primary_rule(monkeypatch):
    monkeypatch.setattr(route, "write_route", lambda *a: None)
    moves, decided = {}, {}
    item = _routed_item(tags=["web-dev"], route_target="OldDB")
    item["primary_topic"] = "unmapped-topic"
    assert route._reroute_item(None, item, _P4_ROUTES, _Cfg(), moves, decided=decided) == "rerouted"
    assert moves == {("OldDB", "WebDB"): 1}
    assert decided == {"order": 1}


def test_reroute_item_records_an_order_decision_when_primary_topic_agrees_with_tag_order(monkeypatch):
    """Review fix round 1: the primary topic has a by_tag rule, but it resolves to the
    SAME target that plain tag order alone would have picked — the primary topic didn't
    change anything, so it counts as order, not primary."""
    monkeypatch.setattr(route, "write_route", lambda *a: None)
    moves, decided = {}, {}
    item = _routed_item(tags=["web-dev"], route_target="OldDB")
    item["primary_topic"] = "web-dev"
    assert route._reroute_item(None, item, _P4_ROUTES, _Cfg(), moves, decided=decided) == "rerouted"
    assert decided == {"order": 1}


def test_reroute_item_failed_write_records_no_decision(monkeypatch):
    """write_route raising must leave `decided` untouched — the runner counts the item as
    failed, and a partial decision-count would double-report on a later successful retry."""
    def _boom(*a):
        raise RuntimeError("notion write failed")
    monkeypatch.setattr(route, "write_route", _boom)
    moves, decided = {}, {}
    item = _routed_item(tags=["web-dev", "ui-ux"], route_target="WebDB")
    item["primary_topic"] = "ui-ux"
    with pytest.raises(RuntimeError):
        route._reroute_item(None, item, _P4_ROUTES, _Cfg(), moves, decided=decided)
    assert decided == {}
    assert moves == {}


def test_reroute_item_records_no_decision_for_unchanged_or_unrouted(monkeypatch):
    monkeypatch.setattr(route, "write_unroute", lambda *a: None)
    decided = {}
    unchanged = _routed_item(pid="p1", tags=["web-dev"], route_target="WebDB")
    assert route._reroute_item(None, unchanged, _P4_ROUTES, _Cfg(), {}, decided=decided) == "unchanged"
    lost = _routed_item(pid="p2", tags=["x"], route_target="WebDB")
    assert route._reroute_item(None, lost, _P4_ROUTES, _Cfg(), {}, decided=decided) == "unrouted"
    assert decided == {}


def test_reroute_item_dry_run_records_the_decision_without_writing(monkeypatch):
    monkeypatch.setattr(route, "write_route", lambda *a: (_ for _ in ()).throw(AssertionError("dry-run wrote")))
    moves, decided = {}, {}
    item = _routed_item(tags=["web-dev", "ui-ux"], route_target="WebDB")
    item["primary_topic"] = "ui-ux"
    assert route._reroute_item(None, item, _P4_ROUTES, _Cfg(), moves,
                               decided=decided, dry_run=True) == "rerouted"
    assert moves == {("WebDB", "UiDB"): 1} and decided == {"primary": 1}


def test_reroute_item_guarded_does_not_record_a_decision_for_a_stale_skip(monkeypatch):
    """The guard previews the decision before re-reading the live status — that preview
    must not leak into the reported counts when the write is then skipped."""
    monkeypatch.setattr(route, "get_item_status", lambda env, page_id: "Distributed")
    monkeypatch.setattr(route, "write_route", lambda *a: (_ for _ in ()).throw(AssertionError("should not write")))
    moves, decided = {}, {}
    item = _routed_item(tags=["web-dev"], route_target="OldDB")
    item["primary_topic"] = "web-dev"
    assert route._reroute_item_guarded(None, item, _P4_ROUTES, _Cfg(), moves,
                                       decided=decided) == "skipped_stale"
    assert moves == {} and decided == {}


def test_reroute_item_guarded_records_the_decision_once_when_it_writes(monkeypatch):
    monkeypatch.setattr(route, "get_item_status", lambda env, page_id: "Routed")
    monkeypatch.setattr(route, "write_route", lambda *a: None)
    moves, decided = {}, {}
    item = _routed_item(tags=["web-dev", "ui-ux"], route_target="WebDB")
    item["primary_topic"] = "ui-ux"
    assert route._reroute_item_guarded(None, item, _P4_ROUTES, _Cfg(), moves,
                                       decided=decided) == "rerouted"
    assert decided == {"primary": 1}


def test_run_reroute_stage_returns_decided_by_counts(monkeypatch):
    items = [
        _routed_item(pid="p1", tags=["web-dev", "ui-ux"], route_target="WebDB"),  # primary → UiDB
        _routed_item(pid="p2", tags=["web-dev", "ui-ux"], route_target="OldDB"),  # order → WebDB
        _routed_item(pid="p3", tags=["web-dev"], route_target="WebDB"),           # unchanged
    ]
    items[0]["primary_topic"] = "ui-ux"

    def _fake_runner(env, status, fn, progress, *, limit=None, group=None,
                     collections_cfg=None, stage_key=None, bar_label=None,
                     write_delay=0.0, delay_on=None, **_kw):
        counts = {}
        for it in items:
            counter = fn(env, it, None)
            counts[counter] = counts.get(counter, 0) + 1
        counts.setdefault("failed", 0)
        return counts

    monkeypatch.setattr(route, "run_priority_stage", _fake_runner)
    monkeypatch.setattr(route, "write_route", lambda *a: None)
    monkeypatch.setattr(route, "get_item_status", lambda env, page_id: "Routed")

    r = route.run_reroute_stage(None, _P4_ROUTES, _Cfg(), None)
    assert r["rerouted"] == 2 and r["unchanged"] == 1
    assert r["decided_by"] == {"primary": 1, "order": 1}


def test_run_reroute_stage_reports_zero_decisions_when_nothing_moves(monkeypatch):
    def _fake_runner(env, status, fn, progress, *, limit=None, group=None,
                     collections_cfg=None, stage_key=None, bar_label=None,
                     write_delay=0.0, delay_on=None, **_kw):
        return {"failed": 0}

    monkeypatch.setattr(route, "run_priority_stage", _fake_runner)
    r = route.run_reroute_stage(None, _P4_ROUTES, _Cfg(), None)
    assert r["decided_by"] == {"primary": 0, "order": 0}


# ---------------------------------------------------------------------------
# Group selection by enrich_group, and --source-id
# ---------------------------------------------------------------------------

def _sel(items, **kw):
    kw.setdefault("group", None)
    kw.setdefault("source_id", None)
    return [i["page_id"] for i in route.select_route_items(items, _Cfg(), **kw)]


def test_group_selects_by_enrich_group_not_collection():
    stray = _item("stray", collections=["a-coll", "art-coll"])  # enriched under Art (last)
    biz = _item("biz", collections=["a-coll"])
    assert _sel([stray, biz], group="Biz") == ["biz"]
    assert _sel([stray, biz], group="Art") == ["stray"]


def test_group_falls_back_to_collection_group_when_enrich_group_is_none():
    det = _item("det", collections=["det-coll"])
    det["collections"] = ["det-coll"]

    class _DetCfg(_Cfg):
        def group_of(self, name):
            return "Biz" if name == "det-coll" else super().group_of(name)

    got = route.select_route_items([det], _DetCfg(), group="Biz", source_id=None)
    assert [i["page_id"] for i in got] == ["det"]
    assert route.select_route_items([det], _DetCfg(), group="Art", source_id=None) == []


def test_source_id_selects_one_item_even_without_collections():
    bare = _item("bare")
    other = _item("other", collections=["a-coll"])
    assert _sel([bare, other], source_id="bare", group="Biz") == ["bare"]


def test_no_group_no_source_id_selects_everything():
    assert _sel([_item("a"), _item("b")]) == ["a", "b"]


def test_route_stages_select_through_select_route_items_not_runner_group(monkeypatch):
    seen = {}

    def _fake_runner(env, status, fn, progress, **kw):
        seen[status] = kw
        return {}

    monkeypatch.setattr(route, "run_priority_stage", _fake_runner)
    route.run_route_stage(None, Routes(), _Cfg(), None, group="Biz", source_id="s1")
    route.run_reroute_stage(None, Routes(), _Cfg(), None, group="Biz", source_id="s1")
    for status in ("Tagged", "Routed"):
        assert seen[status].get("group") is None
        picked = seen[status]["select_fn"](
            [_item("s1"), _item("s2", collections=["a-coll"])])
        assert [i["page_id"] for i in picked] == ["s1"]


# ---------------------------------------------------------------------------
# Boundary check wired into route / reroute
# ---------------------------------------------------------------------------

import json
from types import SimpleNamespace

from insta_save.backends.base import TerminalBackendError
from insta_save.routing.boundary import Decision


def _cfg():
    return SimpleNamespace(
        route=SimpleNamespace(model="m", batch_size=25),
        distribute=SimpleNamespace(refuse_pages=("Mine",)),
    )


class _MiniRunner:
    """Stands in for run_priority_stage: query -> select_fn -> process each item; an item
    whose fn raises counts "failed", as the real runner does."""

    def __init__(self, items):
        self.items, self.status = items, None

    def __call__(self, env, status, fn, progress, *, select_fn=None, limit=None, **kw):
        self.status = status
        chosen = select_fn(self.items) if select_fn else self.items
        counts = {"failed": 0}
        for item in chosen[:limit] if limit is not None else chosen:
            try:
                counter = fn(env, item, None)
            except Exception:
                counter = "failed"
            counts[counter] = counts.get(counter, 0) + 1
        return counts


def _boundary(monkeypatch, tmp_path, decisions, *, calls=None):
    def fake(items, proposals, pages, **kw):
        if calls is not None:
            calls.append((items, proposals, kw))
        return {i["page_id"]: decisions[i["page_id"]] for i in items}

    monkeypatch.setattr(route, "check_boundaries", fake)
    monkeypatch.setattr(route, "query_knowledge_boundaries", lambda env: ["pages"])
    monkeypatch.setattr(route, "_failed_reply_path", lambda env: None)
    monkeypatch.setattr(route, "_decisions_path", lambda env: tmp_path / "boundary-decisions.json")


def _model_must_not_run(monkeypatch):
    monkeypatch.setattr(route, "check_boundaries",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("model called")))


def _no_writes(monkeypatch):
    monkeypatch.setattr(route, "write_route",
                        lambda *a: (_ for _ in ()).throw(AssertionError("wrote")))


def _dec(pid, target, changed=True, reason="r"):
    return Decision(pid, target, changed, reason)


def _route(**kw):
    return route.run_route_stage(None, Routes(by_tag=[("tool", "T")]), _Cfg(), None,
                                 run_cfg=_cfg(), **kw)


def test_route_with_check_off_is_unchanged(monkeypatch):
    runner = _MiniRunner([_item("p1", tags=["tool"])])
    monkeypatch.setattr(route, "run_priority_stage", runner)
    monkeypatch.setattr(route, "write_route", lambda *a: None)
    _model_must_not_run(monkeypatch)
    counts = _route()
    assert counts["routed"] == 1 and counts["decided_by"] == {"primary": 0, "order": 1}
    assert "boundary_changes" not in counts


def test_boundary_dry_run_writes_the_decisions_file_and_no_route(monkeypatch, tmp_path):
    item = _item("p1", tags=["tool"], collections=["a-coll"])
    monkeypatch.setattr(route, "run_priority_stage", _MiniRunner([item]))
    _no_writes(monkeypatch)
    calls = []
    _boundary(monkeypatch, tmp_path, {"p1": _dec("p1", "Boundary Page")}, calls=calls)
    counts = _route(boundary_check=True, dry_run=True, group="Biz")
    assert calls[0][1] == {"p1": "T"} and calls[0][2]["refuse"] == {"Mine"}
    saved = json.loads((tmp_path / "boundary-decisions.json").read_text())
    assert saved["scope"] == {"reroute": False, "group": "Biz", "source_id": None, "limit": None}
    assert saved["decisions"] == {
        "p1": {"target": "Boundary Page", "reason": "r", "changed": True}}
    assert counts["boundary_changes"][0]["to_target"] == "Boundary Page"


def test_live_run_replays_the_file_and_never_calls_the_model(monkeypatch, tmp_path):
    monkeypatch.setattr(route, "run_priority_stage", _MiniRunner([_item("p1", tags=["tool"])]))
    _boundary(monkeypatch, tmp_path, {"p1": _dec("p1", "Boundary Page")})
    _route(boundary_check=True, dry_run=True)
    _model_must_not_run(monkeypatch)
    written = {}
    monkeypatch.setattr(route, "write_route", lambda env, pid, tgt: written.update({pid: tgt}))
    counts = _route(boundary_check=True)
    assert written == {"p1": "Boundary Page"}
    assert counts["decided_by"]["boundary"] == 1
    assert counts["boundary_changes"][0]["to_target"] == "Boundary Page"


def test_live_run_without_a_dry_run_is_refused(monkeypatch, tmp_path):
    monkeypatch.setattr(route, "run_priority_stage", _MiniRunner([_item("p1", tags=["tool"])]))
    _boundary(monkeypatch, tmp_path, {})
    _model_must_not_run(monkeypatch)
    _no_writes(monkeypatch)
    with pytest.raises(RuntimeError, match="dry run"):
        _route(boundary_check=True)


def test_live_run_with_another_scope_is_refused(monkeypatch, tmp_path):
    monkeypatch.setattr(route, "run_priority_stage", _MiniRunner([_item("p1", tags=["tool"])]))
    _boundary(monkeypatch, tmp_path, {"p1": _dec("p1", "Boundary Page")})
    _route(boundary_check=True, dry_run=True, source_id="p1")
    _model_must_not_run(monkeypatch)
    _no_writes(monkeypatch)
    with pytest.raises(RuntimeError, match="dry run"):
        _route(boundary_check=True, source_id="p1", limit=5)


def test_live_run_with_an_item_the_dry_run_never_decided_is_refused(monkeypatch, tmp_path):
    runner = _MiniRunner([_item("p1", tags=["tool"])])
    monkeypatch.setattr(route, "run_priority_stage", runner)
    _boundary(monkeypatch, tmp_path, {"p1": _dec("p1", "Boundary Page")})
    _route(boundary_check=True, dry_run=True)
    runner.items = [_item("p1", tags=["tool"]), _item("p2", tags=["tool"])]
    _model_must_not_run(monkeypatch)
    _no_writes(monkeypatch)
    with pytest.raises(RuntimeError, match="dry run"):
        _route(boundary_check=True)


def test_decisions_file_is_deleted_after_a_clean_live_run(monkeypatch, tmp_path):
    monkeypatch.setattr(route, "run_priority_stage", _MiniRunner([_item("p1", tags=["tool"])]))
    _boundary(monkeypatch, tmp_path, {"p1": _dec("p1", "Boundary Page")})
    _route(boundary_check=True, dry_run=True)
    monkeypatch.setattr(route, "write_route", lambda *a: None)
    _route(boundary_check=True)
    assert not (tmp_path / "boundary-decisions.json").exists()


def test_decisions_file_is_kept_after_a_live_run_with_a_failure(monkeypatch, tmp_path):
    monkeypatch.setattr(route, "run_priority_stage", _MiniRunner([_item("p1", tags=["tool"])]))
    _boundary(monkeypatch, tmp_path, {"p1": _dec("p1", "Boundary Page")})
    _route(boundary_check=True, dry_run=True)
    _no_writes(monkeypatch)
    counts = _route(boundary_check=True)
    assert counts["failed"] == 1
    assert (tmp_path / "boundary-decisions.json").exists()


def test_route_null_boundary_leaves_item_tagged(monkeypatch, tmp_path):
    monkeypatch.setattr(route, "run_priority_stage", _MiniRunner([_item("p1", tags=["tool"])]))
    _no_writes(monkeypatch)
    _boundary(monkeypatch, tmp_path, {"p1": _dec("p1", None)})
    counts = _route(boundary_check=True, dry_run=True)
    assert counts["unrouted"] == 1 and counts["decided_by"]["boundary"] == 0


def test_decided_by_counts_boundary_changes(monkeypatch, tmp_path):
    items = [_item("a", tags=["tool"]), _item("b", tags=["tool"])]
    monkeypatch.setattr(route, "run_priority_stage", _MiniRunner(items))
    _boundary(monkeypatch, tmp_path,
              {"a": _dec("a", "T", changed=False), "b": _dec("b", "Other")})
    counts = _route(boundary_check=True, dry_run=True)
    assert counts["decided_by"] == {"primary": 0, "order": 1, "boundary": 1}


def test_terminal_error_writes_nothing(monkeypatch, tmp_path):
    items = [_item("a", tags=["tool"]), _item("b", tags=["tool"])]
    monkeypatch.setattr(route, "run_priority_stage", _MiniRunner(items))
    _no_writes(monkeypatch)
    _boundary(monkeypatch, tmp_path, {})

    def boom(*a, **k):
        raise TerminalBackendError("usage limit")

    monkeypatch.setattr(route, "check_boundaries", boom)
    with pytest.raises(TerminalBackendError):
        _route(boundary_check=True, dry_run=True)
    assert not (tmp_path / "boundary-decisions.json").exists()


def _reroute(**kw):
    return route.run_reroute_stage(None, Routes(by_tag=[("tool", "Tag")]), _Cfg(), None,
                                   run_cfg=_cfg(), **kw)


def test_reroute_unchanged_when_boundary_keeps_current_target(monkeypatch, tmp_path):
    runner = _MiniRunner([_routed_item("p1", tags=["tool"], route_target="Keep")])
    monkeypatch.setattr(route, "run_priority_stage", runner)
    _no_writes(monkeypatch)
    monkeypatch.setattr(route, "get_item_status",
                        lambda *a: (_ for _ in ()).throw(AssertionError("read")))
    _boundary(monkeypatch, tmp_path, {"p1": _dec("p1", "Keep")})
    _reroute(boundary_check=True, dry_run=True)
    counts = _reroute(boundary_check=True)
    assert counts["unchanged"] == 1 and counts["moves"] == {}


def test_reroute_never_reads_distributed_or_misrouted(monkeypatch):
    runner = _MiniRunner([])
    monkeypatch.setattr(route, "run_priority_stage", runner)
    _reroute()
    assert runner.status == "Routed"


def test_reroute_replays_the_dry_run_with_the_stale_read_guard(monkeypatch, tmp_path):
    runner = _MiniRunner([_routed_item("p1", tags=["tool"], route_target="Old")])
    monkeypatch.setattr(route, "run_priority_stage", runner)
    _boundary(monkeypatch, tmp_path, {"p1": _dec("p1", "New")})
    _reroute(boundary_check=True, dry_run=True)
    saved = json.loads((tmp_path / "boundary-decisions.json").read_text())
    assert saved["scope"]["reroute"] is True
    _model_must_not_run(monkeypatch)
    written = {}
    monkeypatch.setattr(route, "write_route", lambda env, pid, tgt: written.update({pid: tgt}))
    monkeypatch.setattr(route, "get_item_status", lambda env, pid: "Routed")
    counts = _reroute(boundary_check=True)
    assert written == {"p1": "New"} and counts["moves"] == {("Old", "New"): 1}
    assert counts["decided_by"]["boundary"] == 1


def test_a_route_dry_run_file_does_not_feed_a_reroute(monkeypatch, tmp_path):
    runner = _MiniRunner([_item("p1", tags=["tool"])])
    monkeypatch.setattr(route, "run_priority_stage", runner)
    _boundary(monkeypatch, tmp_path, {"p1": _dec("p1", "New")})
    _route(boundary_check=True, dry_run=True)
    runner.items = [_routed_item("p1", tags=["tool"], route_target="Old")]
    _model_must_not_run(monkeypatch)
    _no_writes(monkeypatch)
    with pytest.raises(RuntimeError, match="dry run"):
        _reroute(boundary_check=True)


def test_a_failed_dry_run_leaves_no_older_decisions_to_replay(monkeypatch, tmp_path):
    monkeypatch.setattr(route, "run_priority_stage", _MiniRunner([_item("p1", tags=["tool"])]))
    _boundary(monkeypatch, tmp_path, {"p1": _dec("p1", "Old Answer")})
    _route(boundary_check=True, dry_run=True)

    def boom(*a, **k):
        raise TerminalBackendError("usage limit")

    monkeypatch.setattr(route, "check_boundaries", boom)
    with pytest.raises(TerminalBackendError):
        _route(boundary_check=True, dry_run=True)
    assert not (tmp_path / "boundary-decisions.json").exists()


def test_a_corrupt_decisions_file_is_refused_with_the_one_line_message(monkeypatch, tmp_path):
    monkeypatch.setattr(route, "run_priority_stage", _MiniRunner([_item("p1", tags=["tool"])]))
    _boundary(monkeypatch, tmp_path, {})
    (tmp_path / "boundary-decisions.json").write_text("{not json", encoding="utf-8")
    _model_must_not_run(monkeypatch)
    _no_writes(monkeypatch)
    with pytest.raises(RuntimeError, match="dry run"):
        _route(boundary_check=True)


def test_route_stages_ensure_the_routing_schema_before_writing_but_not_on_a_dry_run(
    monkeypatch, schema_calls
):
    monkeypatch.setattr(route, "run_priority_stage", lambda *a, **k: {})
    monkeypatch.setattr(route, "_finish_replay", lambda *a, **k: None)
    for stage in (route.run_route_stage, route.run_reroute_stage):
        schema_calls.clear()
        stage("env", Routes(), _Cfg(), None, dry_run=True)
        assert schema_calls == []
        stage("env", Routes(), _Cfg(), None)
        assert schema_calls == ["env"]


class _SchemaEnv:
    notion_token = "t"
    notion_database_id = "db"


def _schema_client(monkeypatch, *, properties, status_options):
    updates = []

    class _DataSources:
        def retrieve(self, data_source_id=None, **kw):
            props = dict(properties)
            props["status"] = {"select": {"options": [{"name": n} for n in status_options]}}
            return {"properties": props}

        def update(self, data_source_id=None, properties=None, **kw):
            updates.append(properties)

    class _Client:
        def __init__(self, auth=None):
            self.data_sources = _DataSources()

    monkeypatch.setattr(route_notion, "validate_notion", lambda env: None)
    monkeypatch.setattr(route_notion, "_get_data_source_id", lambda c, db: "ds")
    monkeypatch.setattr(route_notion, "Client", _Client)
    return updates


_TIER_ONE_STATUSES = ["Imported", "Queued", "Extracted", "Tagged", "Failed"]


def test_ensure_routing_schema_adds_properties_and_keeps_every_existing_status(monkeypatch):
    updates = _schema_client(
        monkeypatch, properties={"tags": {}}, status_options=_TIER_ONE_STATUSES
    )
    route_notion.ensure_routing_schema(_SchemaEnv())
    assert len(updates) == 1
    sent = updates[0]
    assert {"route_target", "distribute_notes", "distribute_version"} <= set(sent)
    assert "tags" not in sent
    assert sent["status"]["select"]["options"] == [
        {"name": n} for n in _TIER_ONE_STATUSES + ["Routed", "Distributed", "Misrouted"]
    ]


def test_ensure_routing_schema_completes_a_partial_status_set_with_the_full_list(monkeypatch):
    present = _TIER_ONE_STATUSES + ["Routed", "Custom"]
    complete_props = {"route_target": {}, "distribute_notes": {}, "distribute_version": {}}
    updates = _schema_client(monkeypatch, properties=complete_props, status_options=present)
    route_notion.ensure_routing_schema(_SchemaEnv())
    assert list(updates[0]) == ["status"]
    assert updates[0]["status"]["select"]["options"] == [
        {"name": n} for n in present + ["Distributed", "Misrouted"]
    ]


def test_ensure_routing_schema_sends_no_write_on_a_complete_schema(monkeypatch):
    complete_props = {"route_target": {}, "distribute_notes": {}, "distribute_version": {}}
    statuses = _TIER_ONE_STATUSES + ["Routed", "Distributed", "Misrouted"]
    updates = _schema_client(monkeypatch, properties=complete_props, status_options=statuses)
    route_notion.ensure_routing_schema(_SchemaEnv())
    assert updates == []
