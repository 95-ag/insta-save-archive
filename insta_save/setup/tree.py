"""The plan and finish text of `isa build-notion`: a tree of what is made, and the next steps."""

from pathlib import Path

from insta_save.setup.workspace import Section

PARENT_PAGE_KEY = "NOTION_PARENT_PAGE_ID"
SAMPLE_TOPIC_COUNT = 3
_NOTE_GAP = 4
_GUARD_NOTE = "(keeps ISA off your own text on topic pages; starts empty)"

Node = tuple[str, str, list[tuple[str, str]]]


def _tree_lines(page_title: str, nodes: list[Node]) -> list[str]:
    """`nodes` are (name, note, children) under the page."""
    rows: list[tuple[str, str, str]] = []
    for position, (name, note, children) in enumerate(nodes):
        last = position == len(nodes) - 1
        rows.append((f"  {'└─' if last else '├─'} ", name, note))
        for child_position, (child, child_note) in enumerate(children):
            child_last = child_position == len(children) - 1
            trunk = "    " if last else "│   "
            rows.append((f"  {trunk}{'└─' if child_last else '├─'} ", child, child_note))
    column = max((len(prefix + name) for prefix, name, _ in rows), default=0) + _NOTE_GAP
    lines = [f"  {page_title}"]
    for prefix, name, note in rows:
        text = prefix + name
        lines.append(f"{text.ljust(column)}{note}".rstrip())
    return lines


def _env_text(keys: list[str]) -> str:
    database_ids = [key for key in keys if key != PARENT_PAGE_KEY]
    parts = []
    if PARENT_PAGE_KEY in keys:
        parts.append("your page link")
    if database_ids:
        count = len(database_ids)
        parts.append(f"{count} database id{'' if count == 1 else 's'}")
    return " and ".join(parts) + " added"


def _computer_lines(
    env_keys: list[str], configs: list[str], guard: str | None, mark: str, after_notion: bool
) -> list[str]:
    if not (env_keys or configs or guard):
        return []
    lines = ["On your computer — in the project folder:"]
    if after_notion:
        lines.insert(0, "")
    if env_keys:
        lines.append(f"  {mark}.env      {_env_text(env_keys)}")
    if configs:
        names = ", ".join(f"{name}.json" for name in configs)
        lines.append(f"  {mark}config/   {names}   (copied from the examples)")
    if guard:
        folder = f"{Path(guard).parent}/"
        lines.append(f"  {mark}{folder.ljust(9)} {Path(guard).name}   {_GUARD_NOTE}")
    return lines


def _notion_lines(page_title: str, nodes: list[Node]) -> list[str]:
    if not nodes:
        return []
    return [f'In Notion — inside "{page_title}":', *_tree_lines(page_title, nodes)]


def plan_lines(
    page_title: str,
    plan: dict,
    sections: list[Section],
    copies: list[str],
    env_keys: list[str],
    new_topics: bool,
    guard_path: str | None = None,
) -> list[str]:
    """What this run will add. Parts that are already in place are not listed.

    `guard_path` is the file of the user's own text, given only when this run will write it."""
    nodes: list[Node] = []
    if plan["intro"]:
        nodes.append(("ISA Help", "(how-to page)", []))
    elif plan.get("help_gaps"):
        nodes.append(("ISA Help", "(gains how-to for your new parts)", []))
    for section in sections:
        children = []
        for spec in section.databases:
            if spec.env_key not in plan["databases"]:
                continue
            sample = new_topics and spec.env_key == "NOTION_KNOWLEDGE_DATABASE_ID"
            note = f"(database, {SAMPLE_TOPIC_COUNT} sample topics)" if sample else "(database)"
            children.append((spec.title, note))
        if children:
            nodes.append((section.heading, "", children))
    notion = _notion_lines(page_title, nodes)
    return [*notion, *_computer_lines(env_keys, copies, guard_path, "", bool(notion))]


def result_lines(
    page_title: str,
    created: dict[str, str],
    help_created: bool,
    sample_topics: list[str],
    written: list[str],
    copied: list[str],
    sections: list[Section],
    guard_path: str | None = None,
) -> list[str]:
    """The same tree as the plan, with a tick against each thing that was made."""
    mark = "✓ "
    nodes: list[Node] = []
    if help_created:
        nodes.append((f"{mark}ISA Help", "(how-to page)", []))
    for section in sections:
        children = []
        for spec in section.databases:
            if spec.env_key not in created:
                continue
            sample = sample_topics and spec.env_key == "NOTION_KNOWLEDGE_DATABASE_ID"
            note = f"(database, {len(sample_topics)} sample topics)" if sample else "(database)"
            children.append((f"{mark}{spec.title}", note))
        if children:
            nodes.append((section.heading, "", children))
    notion = _notion_lines(page_title, nodes)
    return [*notion, *_computer_lines(written, copied, guard_path, mark, bool(notion))]


def next_steps(names: list[str], research_business_empty: bool) -> list[str]:
    """Numbered next steps, each saying where it happens."""
    steps = [
        "In the terminal: isa discover            (find your Instagram collections)",
        "In the terminal: isa run --mode first-time",
    ]
    if "research" in names and research_business_empty:
        steps.append(
            "In an editor: open config/research.json "
            'and write one line about your business in "business"'
        )
    if names:
        steps.append(
            "In an editor: after your first calibration, add a rule for each of your own tags "
            "to config/routes.json"
        )
    return [f"{number}. {step}" for number, step in enumerate(steps, start=1)]
