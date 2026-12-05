"""Route evaluation — the frozen answer key that boundary routing is scored against.

The key is every Routed/Distributed item whose page differs from what tag routing alone
proposes (the hand placements: `answer`), plus a seeded sample of items where they agree
(`control`, so a change that fixes answers by breaking agreements shows). Read-only: nothing
here writes to Notion."""

import json
import logging
import random
from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

from insta_save.routing.boundary import Decision

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class KeyItem:
    page_id: str
    source_id: str | None
    title: str | None
    summary: str | None
    tags: list[str]
    collections: list[str]
    primary_topic: str | None
    expected: str
    tag_route: str | None
    kind: Literal["answer", "control"]


def _expected(item: dict, titles: dict[str, str], relation: str) -> str | None:
    """Where the item actually sits: the page in its `relation` property, else its route_target."""
    for page_id in item.get("relations", {}).get(relation, []):
        if page_id in titles:
            return titles[page_id]
    return item.get("route_target")


def build_answer_key(
    items,
    pages,
    routes,
    collections_cfg,
    *,
    knowledge_relation: str,
    not_boundary_targets: frozenset[str],
    control_size: int = 200,
    seed: int = 0,
) -> list[KeyItem]:
    """`knowledge_relation` names the archive property that relates an item to its Knowledge
    Extract page. `not_boundary_targets` names the pages another stage owns (the recipe and
    research-log destinations); their items are neither answers nor controls."""
    titles = {p.page_id: p.title for p in pages}
    if any(i.get("relations") for i in items) and not any(
        knowledge_relation in i.get("relations", {}) for i in items
    ):
        log.warning(
            "route evaluate: no item carries a %r relation, so every item's expected page is "
            "its route_target — check the topic pages relation name",
            knowledge_relation,
        )
    answers, agreeing = [], []
    for item in items:
        expected = _expected(item, titles, knowledge_relation)
        if expected is None or expected in not_boundary_targets:
            continue
        tags, collections = item.get("tags", []), item.get("collections", [])
        groups = [collections_cfg.group_of(c) for c in collections]
        primary = item.get("primary_topic")
        tag_route = routes.route_for(tags, collections, groups, primary_topic=primary)
        entry = dict(
            page_id=item["page_id"],
            source_id=item.get("source_id"),
            title=item.get("title"),
            summary=item.get("summary"),
            tags=list(tags),
            collections=list(collections),
            primary_topic=primary,
            expected=expected,
            tag_route=tag_route,
        )
        if expected != tag_route:
            answers.append(KeyItem(**entry, kind="answer"))
        else:
            agreeing.append(KeyItem(**entry, kind="control"))
    agreeing.sort(key=lambda k: k.page_id)
    controls = random.Random(seed).sample(agreeing, min(control_size, len(agreeing)))
    return sorted(answers + controls, key=lambda k: k.page_id)


def write_answer_key(path: Path, key: list[KeyItem]) -> None:
    """Refuses to overwrite: a key rebuilt after a live route would read the new placements
    as the answers. The user deletes the file to authorise a rebuild."""
    path = Path(path)
    if path.exists():
        raise FileExistsError(f"{path} exists — the answer key is frozen; delete it to rebuild")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps([asdict(k) for k in key], indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )


def load_answer_key(path: Path) -> list[KeyItem]:
    return [KeyItem(**row) for row in json.loads(Path(path).read_text(encoding="utf-8"))]


def key_report(key: list[KeyItem]) -> list[str]:
    """Printable summary: counts and answers per expected page."""
    answers = [k for k in key if k.kind == "answer"]
    per_page = Counter(k.expected for k in answers)
    lines = [
        f"answers: {len(answers)}",
        f"controls: {len(key) - len(answers)}",
        "answers per page:",
    ]
    lines += [
        f"  {n:4d}  {page}" for page, n in sorted(per_page.items(), key=lambda t: (-t[1], t[0]))
    ]
    return lines


@dataclass(frozen=True)
class PageScore:
    tag_hits: int
    new_hits: int
    total: int


@dataclass(frozen=True)
class Miss:
    page_id: str
    title: str | None
    expected: str
    tag_route: str | None
    new_route: str | None
    reason: str | None
    kind: str


@dataclass(frozen=True)
class EvalReport:
    answer_tag: int
    answer_new: int
    control_tag: int
    control_new: int
    answer_total: int
    control_total: int
    per_page: dict[str, PageScore]
    misses: list[Miss]


def score(key: list[KeyItem], decisions: dict[str, Decision]) -> EvalReport:
    """Tag routing against boundary routing on the key. Both are scored against `expected`."""
    totals = {"answer": [0, 0, 0], "control": [0, 0, 0]}  # tag hits, new hits, total
    pages: dict[str, list[int]] = {}
    misses: list[Miss] = []
    for item in key:
        decision = decisions[item.page_id]
        tag_hit = item.tag_route == item.expected
        new_hit = decision.target == item.expected
        for row in (totals[item.kind], pages.setdefault(item.expected, [0, 0, 0])):
            row[0] += tag_hit
            row[1] += new_hit
            row[2] += 1
        if not new_hit:
            misses.append(
                Miss(
                    item.page_id,
                    item.title,
                    item.expected,
                    item.tag_route,
                    decision.target,
                    decision.reason,
                    item.kind,
                )
            )
    a, c = totals["answer"], totals["control"]
    return EvalReport(
        a[0],
        a[1],
        c[0],
        c[1],
        a[2],
        c[2],
        {page: PageScore(*row) for page, row in pages.items()},
        misses,
    )


def ships(report: EvalReport) -> bool:
    """The ship bar: the boundary check must gain on the answers without losing a control."""
    return report.answer_new > report.answer_tag and report.control_new >= report.control_tag


def format_report(report: EvalReport) -> list[str]:
    verdict = "SHIP" if ships(report) else "NO SHIP"
    lines = [
        f"answers:  tag {report.answer_tag}/{report.answer_total} -> "
        f"boundary {report.answer_new}/{report.answer_total}",
        f"controls: tag {report.control_tag}/{report.control_total} -> "
        f"boundary {report.control_new}/{report.control_total}",
        verdict,
        "per page (expected page: tag -> boundary of total):",
    ]
    for page, ps in sorted(report.per_page.items(), key=lambda t: (-t[1].total, t[0])):
        lines.append(f"  {page}: {ps.tag_hits} -> {ps.new_hits} of {ps.total}")
    lines.append(f"misses ({len(report.misses)}):")
    for m in report.misses:
        lines.append(
            f"  [{m.kind}] {m.title or m.page_id}: expected {m.expected}, "
            f"boundary said {m.new_route}, tags said {m.tag_route} — {m.reason}"
        )
    return lines
