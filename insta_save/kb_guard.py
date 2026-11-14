"""Guards that keep the user's text untouchable: the guard-file loader, and (Task 4) the checks."""

import json
import logging
from dataclasses import dataclass
from pathlib import Path

from insta_save.kb_tree import (
    text_sha256,
)  # noqa: F401  (re-exported: the hash the guard file uses)

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class GuardEntry:
    id: str
    kind: str
    sha256: str
    user_prefix_chars: int | None = None


def load_user_blocks(path: str, page_title: str) -> dict:
    """The guard-file entries for one page, keyed by block id. A missing file or page is `{}`:
    the classifier then treats everything not provably ISA's as the user's anyway."""
    file = Path(path)
    if not file.exists():
        log.warning("kb_guard: no guard file at %s — classifying without it", path)
        return {}
    page = json.loads(file.read_text(encoding="utf-8")).get(page_title)
    if page is None:
        log.warning("kb_guard: no guard-file entry for page %r", page_title)
        return {}
    return {
        b["id"]: GuardEntry(b["id"], b["kind"], b["sha256"], b.get("user_prefix_chars"))
        for b in page.get("blocks", [])
    }
