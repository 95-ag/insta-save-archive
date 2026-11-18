"""One checked model call: retry what a retry can fix, stop on what it cannot."""

import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

from insta_save.backends.base import TerminalBackendError, is_terminal_error

log = logging.getLogger(__name__)

ATTEMPTS = 3  # 1 initial + 2 retries for a transient or malformed reply
BACKOFF_S = 2.0  # linear: attempt N waits N * this before retrying


def call_checked(
    prompt: str,
    model: str,
    *,
    call: Callable[[str, str], str],
    sleep: Callable[[float], None],
    label: str,
    check: Callable[[str], Any],
    keep: Path | None = None,
    attempts: int = ATTEMPTS,
    backoff_s: float = BACKOFF_S,
) -> Any:
    """One model call, parsed and validated by `check`. Retries transient failures AND a reply
    that is malformed or breaks a guard (claude-p is non-deterministic and usually succeeds on
    retry). A terminal error — auth expiry, usage limit — raises immediately. `keep` is a path
    that receives the latest reply that failed, so a refusal can be diagnosed afterwards."""
    last = None
    for attempt in range(1, attempts + 1):
        reply = None
        try:
            reply = call(prompt, model)
            return check(reply)
        except Exception as exc:  # noqa: BLE001 — classify, then retry or stop
            if keep is not None and reply is not None:
                keep.write_text(reply, encoding="utf-8")
            if is_terminal_error(exc):
                raise TerminalBackendError(
                    f"claude-p hit a terminal error ({label}): {exc}"
                ) from exc
            last = exc
            log.warning("%s: attempt %d/%d failed — %s", label, attempt, attempts, exc)
            if attempt < attempts:
                sleep(backoff_s * attempt)
    raise RuntimeError(f"{label} failed after {attempts} attempts: {last}")
