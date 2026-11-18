import json
from pathlib import Path

import pytest

from insta_save.adapters.notion import PageBoundary
from insta_save.stages import route_boundary as rb

PAGES = [
    PageBoundary("k1", "Page A", "is it A?", "owns a", "b stuff → Page B"),
    PageBoundary("k2", "Page B", "is it B?", "owns b", None),
    PageBoundary("k3", "My Content Notes", "mine", "own text", None),
    PageBoundary("k4", "Intelligence Database", None, None, None),
]
REFUSE = {"My Content Notes"}


def _item(pid, title=None):
    return {"page_id": pid, "title": title or f"title {pid}", "summary": "sum " + pid,
            "tags": ["tag"]}


def _reply(**pages):
    return "\n".join(json.dumps({"id": i, "page": p, "reason": "r"}) for i, p in pages.items())


def _run(items, proposals, replies, **kw):
    prompts = []

    def call(prompt, model):
        prompts.append(prompt)
        return replies(prompt) if callable(replies) else replies[min(len(prompts) - 1,
                                                                    len(replies) - 1)]

    out = rb.check_boundaries(items, proposals, PAGES, refuse=REFUSE, model="m", call=call,
                              sleep=lambda s: None, **kw)
    return out, prompts


def test_targets_without_a_boundary_skip_the_check():
    out, prompts = _run([_item("i1")], {"i1": "Intelligence Database"}, [""])
    assert prompts == []
    assert out["i1"] == rb.Decision("i1", "Intelligence Database", False, None)


def test_refused_pages_are_never_candidates():
    _, prompts = _run([_item("i1")], {"i1": "Page A"}, [_reply(i1="Page A")])
    assert "Page A" in prompts[0] and "Page B" in prompts[0]
    assert "My Content Notes" not in prompts[0] and "Intelligence Database" not in prompts[0]


def test_reply_naming_unknown_or_refused_page_is_rejected():
    for bad in ("Nowhere", "My Content Notes"):
        with pytest.raises(RuntimeError, match="failed after 3 attempts"):
            _run([_item("i1")], {"i1": "Page A"}, [_reply(i1=bad)])


def test_reply_must_name_every_id_once():
    items = [_item("i1"), _item("i2")]
    props = {"i1": "Page A", "i2": "Page A"}
    for bad in (_reply(i1="Page A"), _reply(i1="Page A") + "\n" + _reply(i1="Page B"),
                _reply(i1="Page A", i2="Page A", zzz="Page A")):
        with pytest.raises(RuntimeError, match="failed after 3 attempts"):
            _run(items, props, [bad])


def test_null_page_is_unrouted():
    out, _ = _run([_item("i1")], {"i1": "Page A"}, [_reply(i1=None)])
    assert out["i1"].target is None and out["i1"].changed is True


def test_changed_only_when_the_page_differs_from_the_proposal():
    out, _ = _run([_item("i1"), _item("i2")], {"i1": "Page A", "i2": "Page A"},
                  [_reply(i1="Page A", i2="Page B")])
    assert (out["i1"].changed, out["i2"].changed) == (False, True)
    assert out["i2"].target == "Page B" and out["i2"].reason == "r"


def test_no_proposal_places_the_item_from_scratch():
    out, prompts = _run([_item("i1")], {"i1": None}, [_reply(i1="Page B")])
    assert len(prompts) == 1 and out["i1"].target == "Page B" and out["i1"].changed is True


def test_batches_by_batch_size():
    items = [_item(f"i{n}") for n in range(51)]
    props = {i["page_id"]: "Page A" for i in items}

    def replies(prompt):
        return "\n".join(
            json.dumps({"id": i["page_id"], "page": "Page A", "reason": "r"})
            for i in items if f"[{i['page_id']}]" in prompt)

    out, prompts = _run(items, props, replies, batch_size=25)
    assert len(prompts) == 3 and len(out) == 51


def test_prompt_carries_boundary_owns_and_redirects():
    _, prompts = _run([_item("i1", "A very particular title")], {"i1": "Page A"},
                      [_reply(i1="Page A")])
    p = prompts[0]
    for needle in ("is it A?", "owns a", "b stuff → Page B", "A very particular title", "sum i1"):
        assert needle in p


def test_shipped_prompt_has_the_slots():
    text = Path("prompts/route_boundary_v1.0.txt").read_text(encoding="utf-8")
    assert "{pages}" in text and "{items}" in text
    assert rb.render_prompt([_item("i1")], {"i1": "Page A"}, [PAGES[0]]).count("{pages}") == 0


def test_damaged_reason_does_not_cost_the_decision():
    reply = '{"id": "i1", "page": "Page B", "reason": "it says "quoted" and then is cut off'
    out, _ = _run([_item("i1")], {"i1": "Page A"}, [reply])
    assert out["i1"].target == "Page B" and out["i1"].reason is None


def test_damaged_line_without_an_id_is_still_rejected():
    with pytest.raises(RuntimeError, match="failed after 3 attempts"):
        _run([_item("i1")], {"i1": "Page A"}, ['{"page": "Page B", "reason": "cut off'])


def test_damaged_line_naming_an_unknown_page_is_still_rejected():
    with pytest.raises(RuntimeError, match="failed after 3 attempts"):
        _run([_item("i1")], {"i1": "Page A"}, ['{"id": "i1", "page": "Nowhere", "reason": "cut'])


def test_failed_reply_is_kept_for_diagnosis(tmp_path):
    kept = tmp_path / "failed-reply.txt"
    with pytest.raises(RuntimeError):
        rb.check_boundaries([_item("i1")], {"i1": "Page A"}, PAGES, refuse=REFUSE, model="m",
                            call=lambda p, m: "not json at all", sleep=lambda s: None,
                            keep=kept)
    assert kept.read_text(encoding="utf-8") == "not json at all"
