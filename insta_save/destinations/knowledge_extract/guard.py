"""Guards that keep the user's text untouchable: the guard-file loader and the change checks."""

import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path

from insta_save.destinations.knowledge_extract.tree import _HEADING_LEVELS, Node, _span_href, _span_text, plain_text

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class GuardEntry:
    id: str
    kind: str
    sha256: str
    user_prefix_chars: int | None = None


def load_user_blocks(path: str, page_title: str) -> dict:
    """The guard-file entries for one page, keyed by block id.

    Without the file the classifier reads any block carrying a page item's link as ISA's, so the
    user's text merged with an ISA entry would be rewritten or trashed — a missing file is refused.
    A file holding `{}` is the deliberate opt-out. A page with no entry has no user text recorded
    and is classified without one."""
    file = Path(path)
    if not file.exists():
        raise RuntimeError(
            f"knowledge guard: no user-block guard file at {path} — "
            f"set KNOWLEDGE_USER_BLOCKS to it, or write {{}} there to run without one"
        )
    page = json.loads(file.read_text(encoding="utf-8")).get(page_title)
    if page is None:
        log.warning("knowledge guard: no guard-file entry for page %r", page_title)
        return {}
    return {
        b["id"]: GuardEntry(b["id"], b["kind"], b["sha256"], b.get("user_prefix_chars"))
        for b in page.get("blocks", [])
    }


# ---- guards ---------------------------------------------------------------------------------


def _index(nodes: list) -> dict:
    """id -> (node, parent id, position among its siblings), for every node that has an id."""
    found: dict = {}

    def walk(siblings, parent_id):
        for position, node in enumerate(siblings):
            if node.id is not None:
                found[node.id] = (node, parent_id, position)
            walk(node.children, node.id)

    walk(nodes, None)
    return found


def _walk(nodes: list):
    for node in nodes:
        yield node
        yield from _walk(node.children)


def _protected_text(node: Node) -> str:
    text = plain_text(node)
    return text if node.user_prefix is None else text[: node.user_prefix]


def _hrefs(node: Node, *, protected_only: bool = False) -> set:
    """Link hrefs in the node's spans; `protected_only` limits them to a merged block's user
    prefix, since ISA's tail may go (a rebuild cuts it) but the user's own links may not."""
    spans, used = [], 0
    for span in node.rich_text:
        if protected_only and node.user_prefix is not None and used >= node.user_prefix:
            break
        spans.append(span)
        used += len(_span_text(span))
    return {h for h in (_span_href(s) for s in spans) if h}


def _row_cells(row: Node) -> list:
    cells = row.raw.get("table_row", {}).get("cells", [])
    return [
        "".join(s.get("plain_text") or s.get("text", {}).get("content", "") for s in c)
        for c in cells
    ]


def _table_cells(table: Node, *, only_user: bool = False) -> set:
    return {
        cell
        for row in table.children
        if not only_user or row.provenance == "user"
        for cell in _row_cells(row)
    }


def _section(siblings: list, heading_index: int) -> list:
    """The siblings a heading governs: up to the next heading of the same or a higher level."""
    level = _HEADING_LEVELS[siblings[heading_index].type]
    section = []
    for node in siblings[heading_index + 1 :]:
        if _HEADING_LEVELS.get(node.type, 99) <= level:
            break
        section.append(node)
    return section


def _emptied_by_isa_removal(heading: Node, siblings: list, after_ids: set) -> bool:
    """A heading may go when it held ISA blocks, all of which are gone, and nothing of the
    user's but sub-headings — it is empty only because this operation emptied it."""
    section = _section(siblings, siblings.index(heading))
    content = [n for sub in section for n in _walk([sub]) if n.type not in _HEADING_LEVELS]
    isa = [n for n in content if n.provenance == "isa"]
    return (
        bool(isa)
        and not any(n.provenance == "user" for n in content)
        and not any(n.id in after_ids for n in isa)
    )


def _widened_ok(table: Node, after: list, before_ids: set) -> bool:
    old_cells = _table_cells(table, only_user=True)
    return any(
        old_cells <= _table_cells(new)
        for new in _walk(after)
        if new.type == "table" and new.id not in before_ids
    )


def user_block_violations(before: list, after: list, *, widen_tables: set) -> list:
    """Why `after` may not replace `before`, as messages naming block ids and types only —
    never block text, which can hold a secret. Empty means the user's blocks are intact.

    A user block must survive, with its text changed only by appending after it, under the
    same parent and in the same order among its user siblings."""
    old, new = _index(before), _index(after)
    after_ids = set(new)
    before_ids = set(old)
    problems: list = []
    exempt: set = set()

    def siblings_of(parent_id, tree, index):
        return tree if parent_id is None else index[parent_id][0].children

    for node_id, (node, parent_id, _) in old.items():
        if node_id in exempt or node.provenance != "user" or node_id in after_ids:
            continue
        if node_id in widen_tables and node.type == "table":
            if _widened_ok(node, after, before_ids):
                exempt.update(n.id for n in _walk([node]) if n.id)
                continue
        elif node.type in _HEADING_LEVELS and _emptied_by_isa_removal(
            node, siblings_of(parent_id, before, old), after_ids
        ):
            continue
        problems.append(f"user block {node_id} ({node.type}) was removed")

    for node_id, (node, parent_id, _) in old.items():
        if node.provenance != "user" or node_id not in after_ids:
            continue
        live, live_parent, _ = new[node_id]
        if live.type != node.type:
            problems.append(f"user block {node_id} changed type {node.type} -> {live.type}")
        if live_parent != parent_id:
            problems.append(f"user block {node_id} ({node.type}) moved to a different parent")
        protected = _protected_text(node)
        if not plain_text(live).startswith(protected):
            problems.append(f"user block {node_id} ({node.type}) had its text changed")
        elif not _hrefs(node, protected_only=True) <= _hrefs(live):
            problems.append(f"user block {node_id} ({node.type}) lost a link")

    for parent_id in {pid for _, pid, _ in old.values()}:
        if parent_id is not None and (parent_id not in after_ids):
            continue
        kept = {i for i, (n, p, _) in old.items() if p == parent_id and n.provenance == "user"}
        before_order = [
            n.id for n in siblings_of(parent_id, before, old) if n.id in kept & after_ids
        ]
        after_order = [
            n.id
            for n in siblings_of(parent_id, after, new)
            if n.id in kept and new[n.id][1] == parent_id
        ]
        if before_order != after_order:
            problems.append(f"user blocks under {parent_id or 'the page'} were reordered")
    return problems


_URL = re.compile(r"https?://[^\s)\]>]+")
_CODE = re.compile(r"`[^`]+`")
_NUMBER = re.compile(r"\d[\d.,:/%]*")
_CAPITALISED = re.compile(r"\b[A-Z][A-Za-z0-9]*")
_SENTENCE_START = re.compile(r"(?:^|[.!?]\s+|\n)\s*([A-Z][A-Za-z0-9]*)")


def _scan(text: str) -> tuple:
    urls = {u.rstrip(".,;:") for u in _URL.findall(text)}
    rest = _URL.sub(" ", text)
    code = set(_CODE.findall(rest))
    rest = _CODE.sub(" ", rest)
    numbers = {n.rstrip(".,:/") for n in _NUMBER.findall(rest)} - {""}
    initial = {m.group(1) for m in _SENTENCE_START.finditer(rest)}
    names = {w for w in _CAPITALISED.findall(rest)} - initial
    return urls, numbers, names, code


def fact_tokens(text: str) -> set:
    """What a rewrite must not lose: numbers, URLs, capitalised names that are not merely
    sentence-initial, and code spans."""
    urls, numbers, names, code = _scan(text)
    return urls | numbers | names | code


def _present(token: str, text: str) -> bool:
    """Whole-token match; a number may carry a unit (`24` in `24h`) but not more digits."""
    before, after = (r"(?<!\d)", r"(?!\d)") if token[0].isdigit() else (r"(?<!\w)", r"(?!\w)")
    return re.search(f"{before}{re.escape(token)}{after}", text) is not None


def fact_loss(old: Node, new_texts: list) -> set:
    """Fact tokens of `old` and its descendants that appear nowhere in `new_texts`."""
    old_text = "\n".join(plain_text(n) for n in _walk([old]))
    joined = "\n".join(new_texts)
    return {t for t in fact_tokens(old_text) if not _present(t, joined)}


def ungrounded(text: str, source: str) -> set:
    """Numbers and URLs in `text` that the source never states — invented detail."""
    urls, numbers, _, _ = _scan(text)
    return {t for t in urls | numbers if not _stated(t, source)}


def _stated(token: str, source: str) -> bool:
    """A source can give a ratio as two percentages ("30% water: 70% paint") that an entry
    restates as `30:70`; such a ratio counts as stated when every number in it is."""
    if _present(token, source):
        return True
    parts = token.split(":")
    return len(parts) > 1 and all(p and p[0].isdigit() and _present(p, source) for p in parts)
