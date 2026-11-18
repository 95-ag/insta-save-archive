import pytest

from insta_save.backends.base import TerminalBackendError
from insta_save.helpers.model_call import call_checked


def _run(replies, check, **kw):
    seen, naps = [], []

    def call(prompt, model):
        reply = replies[min(len(seen), len(replies) - 1)]
        seen.append(prompt)
        if isinstance(reply, Exception):
            raise reply
        return reply

    out = call_checked("p", "m", call=call, sleep=naps.append, label="job", check=check, **kw)
    return out, seen, naps


def test_retries_then_returns():
    def check(reply):
        if reply == "bad":
            raise ValueError("malformed")
        return reply.upper()

    out, seen, naps = _run(["bad", "good"], check)
    assert out == "GOOD" and len(seen) == 2 and naps == [2.0]


def test_gives_up_after_the_attempts_with_the_label_in_the_message():
    def check(reply):
        raise ValueError("still bad")

    with pytest.raises(RuntimeError, match=r"job failed after 3 attempts: still bad"):
        _run(["x"], check)


def test_terminal_error_raises_immediately():
    class Limit(Exception):
        pass

    import insta_save.helpers.model_call as mc

    original = mc.is_terminal_error
    mc.is_terminal_error = lambda exc: isinstance(exc, Limit)
    try:
        with pytest.raises(TerminalBackendError, match=r"terminal error \(job\)"):
            _run([Limit("usage limit")], lambda r: r)
    finally:
        mc.is_terminal_error = original


def test_keep_receives_last_failed_reply(tmp_path):
    kept = tmp_path / "failed-reply.txt"

    def check(reply):
        raise ValueError("no")

    with pytest.raises(RuntimeError):
        _run(["THE RAW REPLY"], check, keep=kept)
    assert kept.read_text(encoding="utf-8") == "THE RAW REPLY"
