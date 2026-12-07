import types

from insta_save.helpers import tui


def test_primitives_exist():
    for name in ("select", "select_or_other", "text", "checkbox", "confirm_action", "OTHER"):
        assert hasattr(tui, name)


def test_select_or_other_returns_plain_choice(monkeypatch):
    monkeypatch.setattr(tui, "select", lambda message, choices, **k: "claude-p")
    assert tui.select_or_other("backend", [("claude-p", "claude-p", "h")]) == "claude-p"


def test_select_or_other_falls_to_text_on_other(monkeypatch):
    monkeypatch.setattr(tui, "select", lambda message, choices, **k: tui.OTHER)
    monkeypatch.setattr(tui, "text", lambda message, **k: "custom-model")
    assert tui.select_or_other("model", [("claude-sonnet", "claude-sonnet", "h")]) == "custom-model"


def test_checkbox_ticks_checked_and_locked_choices_and_returns_the_answer(monkeypatch):
    seen = {}

    def fake_checkbox(message, choices, **kwargs):
        seen.update(message=message, choices=choices, kwargs=kwargs)
        return types.SimpleNamespace(ask=lambda: ["a", "b"])

    monkeypatch.setattr(tui.questionary, "checkbox", fake_checkbox)
    answer = tui.checkbox(
        "Which?", [("A", "a", False, True), ("B", "b", True, False), ("C", "c", False, False)]
    )
    assert answer == ["a", "b"]
    a, b, c = seen["choices"]
    assert (a.checked, bool(a.disabled)) == (True, True)
    assert (b.checked, bool(b.disabled)) == (True, False)
    assert (c.checked, bool(c.disabled)) == (False, False)
    assert seen["kwargs"]["instruction"] == "space = tick, enter = next"


def test_checkbox_returns_none_on_ctrl_c(monkeypatch):
    monkeypatch.setattr(
        tui.questionary, "checkbox", lambda *a, **k: types.SimpleNamespace(ask=lambda: None)
    )
    assert tui.checkbox("Which?", [("A", "a", False, True)]) is None


def test_checkbox_returns_a_locked_value_the_answer_dropped(monkeypatch):
    seen = {}

    def fake_checkbox(message, choices, **kwargs):
        seen["choices"] = choices
        return types.SimpleNamespace(ask=lambda: [])

    monkeypatch.setattr(tui.questionary, "checkbox", fake_checkbox)
    assert tui.checkbox("Which?", [("A", "a", False, True), ("B", "b", False, False)]) == ["a"]
    assert seen["choices"][0].disabled == "always"
