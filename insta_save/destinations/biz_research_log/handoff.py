"""The Cowork handoff file: the latest state of every value ISA wrote to the Biz Research Log.

One-way, rebuilt after every apply from all run records plus a live read of the research log, so a
cell the user edited since ISA wrote it is shown as `changed since ISA` with no trust level
to lean on. A queue entry the live research log or archive has since settled is left out.
"""

import json
from pathlib import Path

from notion_client import Client

from insta_save.destinations.biz_research_log import notion as idb
from insta_save.destinations.biz_research_log.config import IntelConfig, resolve
from insta_save.destinations.biz_research_log.stage import NONE_NOTE


def load_run_records(runs_dir: Path) -> list[dict]:
    """Every run record, the latest `written_at` winning per (row, column)."""
    latest: dict[tuple[str, str], dict] = {}
    for path in sorted(Path(runs_dir).glob("*.jsonl")) if Path(runs_dir).is_dir() else []:
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            record = json.loads(line)
            key = (record["page_id"], record["column"])
            if key not in latest or record["written_at"] > latest[key]["written_at"]:
                latest[key] = record
    return list(latest.values())


def load_queue(queue_dir: Path) -> dict:
    """Every apply's queue merged, so an earlier apply's entries survive the next one — except
    `on_reviewed`, which only the latest apply's queue supplies: no live signal says the user
    has read a reviewed row's new save, so an older entry would never leave."""
    merged = {"missing_options": [], "disagreements": [], "on_reviewed": [], "none": []}
    paths = sorted(Path(queue_dir).glob("*.json")) if Path(queue_dir).is_dir() else []
    for path in paths:
        queue = json.loads(path.read_text(encoding="utf-8"))
        for key, entries in merged.items():
            if key != "on_reviewed":
                entries.extend(e for e in queue.get(key, []) if e not in entries)
        merged["on_reviewed"] = list(queue.get("on_reviewed", []))
    return merged


def _live_value(column: str, prop: dict, config: IntelConfig):
    column_type = config.columns[column]
    if column_type == "title":
        return "".join(s.get("plain_text", "") for s in prop.get("title", [])).strip() or None
    if column_type == "rich_text":
        return "".join(s.get("plain_text", "") for s in prop.get("rich_text", [])).strip() or None
    if column_type == "select":
        return (prop.get("select") or {}).get("name")
    if column_type == "multi_select":
        return [o["name"] for o in prop.get("multi_select", [])] or None
    return prop.get("url")


def live_values_from_pages(
    pages: list[dict], title_name: str, config: IntelConfig
) -> dict[str, dict]:
    """page_id -> {column: live value} for the writable columns, empty cells left out."""
    out = {}
    for page in pages:
        props = page.get("properties", {})
        cells = {}
        for column in config.columns:
            prop = props.get(title_name if column == "Name" else column)
            value = _live_value(column, prop, config) if prop else None
            if value is not None:
                cells[column] = value
        out[page["id"]] = cells
    return out


def live_options(props: dict, config: IntelConfig) -> dict[str, set[str]]:
    """column -> the option names the research log holds now, for the select columns ISA writes."""
    return {
        column: {o["name"] for o in props[column][props[column]["type"]]["options"]}
        for column, column_type in config.columns.items()
        if column_type in ("select", "multi_select") and column in props
    }


def read_live_values(env, config: IntelConfig) -> tuple[dict[str, dict], dict[str, set[str]]]:
    """One query of the whole research log, for comparing against what ISA recorded, and the live
    option sets."""
    client = Client(auth=env.notion_token)
    idb_ds, props, _ = idb._idb_schema(client, env)
    title_name, _ = idb._title_property(props)
    pages, cursor = [], None
    while True:
        kwargs = {"page_size": 100}
        if cursor:
            kwargs["start_cursor"] = cursor
        resp = client.data_sources.query(idb_ds, **kwargs)
        pages.extend(resp.get("results", []))
        if not resp.get("has_more"):
            return live_values_from_pages(pages, title_name, config), live_options(props, config)
        cursor = resp.get("next_cursor")


def _same(recorded, live) -> bool:
    if isinstance(recorded, list) and isinstance(live, list):
        return sorted(recorded) == sorted(live)
    return recorded == live


def _shown(value) -> str:
    return ", ".join(value) if isinstance(value, list) else str(value)


def _section(title: str, lines: list[str]) -> list[str]:
    return [f"### {title}", *(lines or ["- none"]), ""]


def _brand_types(records: list[dict], config: IntelConfig) -> dict[str, dict]:
    return {r["page_id"]: r for r in records if r["column"] == config.type_column}


def _priority(brand_type: dict | None, config: IntelConfig) -> int:
    value = (brand_type or {}).get("value") or []
    values = value if isinstance(value, list) else [value]
    return 0 if any(t in values for t in config.priority_values) else 1


def _needs_shop_pass(
    pid: str, brand_types: dict[str, dict], live_values: dict[str, dict], config: IntelConfig
) -> bool:
    """A lesson row is no brand, so it has no shop; a row whose shop is known needs no pass."""
    rule = config.teach_rule
    is_lesson = rule is not None and (brand_types.get(pid) or {}).get("value") == [rule.value]
    return not is_lesson and config.website_column not in live_values.get(pid, {})


def _url_key(url: str) -> str:
    """Two spellings of one link — scheme, www., trailing slash, a tracking query — share a key."""
    bare = url.strip().lower().split("?", 1)[0].split("#", 1)[0]
    for prefix in ("https://", "http://", "www."):
        bare = bare.removeprefix(prefix)
    return bare.rstrip("/")


def _already_held(proposed, live) -> bool:
    if live is None:
        return False
    if isinstance(proposed, list) and isinstance(live, list):
        return set(proposed) <= set(live)
    if isinstance(proposed, str) and isinstance(live, str):
        return proposed == live or _url_key(proposed) == _url_key(live)
    return proposed == live


def _real_disagreements(entries: list[dict], live_values: dict[str, dict]) -> list[dict]:
    """Drop a disagreement the live cell already agrees with; queue entries name rows, not ids."""
    by_name = {cells.get("Name"): cells for cells in live_values.values()}
    return [
        d
        for d in entries
        if not _already_held(d["value"], by_name.get(d["row"], {}).get(d["column"]))
    ]


def none_save_ids(routed_items: list[dict]) -> set[str]:
    """The saves still noted `intel: none`; a later fill or the user's own edit clears it."""
    return {
        it["source_id"]
        for it in routed_items
        if (it.get("distribute_notes") or "").startswith(NONE_NOTE)
    }


def render_handoff(
    records: list[dict],
    live_values: dict[str, dict],
    queue: dict,
    *,
    live_options: dict[str, set[str]],
    none_ids: set[str],
    config: IntelConfig | None = None,
) -> str:
    config = resolve(config)
    names: dict[str, str] = {}
    for record in records:
        names[record["page_id"]] = record["row_name"]
    brand_types = _brand_types(records, config)
    order = sorted(
        names, key=lambda pid: (_priority(brand_types.get(pid), config), names[pid].lower())
    )

    shop = [
        (
            f"- {names[pid]} · {_shown(brand_types[pid]['value'])}"
            if pid in brand_types
            else f"- {names[pid]}"
        )
        for pid in order
        if _needs_shop_pass(pid, brand_types, live_values, config)
    ]
    marks = list(dict.fromkeys(cell.when_value for cell in config.derived_cells))
    defaults = [
        f"- {names[pid]}"
        for pid in order
        if pid in brand_types
        and brand_types[pid]["trust"] == "default"
        and any(
            mark in brand_types[pid]["value"]
            and mark in (live_values.get(pid, {}).get(config.type_column) or [])
            for mark in marks
        )
    ]
    missing = [
        f"- {m['column']} · {m['value']} · {m['source_id']}"
        for m in queue["missing_options"]
        if m["value"] not in live_options.get(m["column"], set())
    ]
    disagreements = [
        f"- {d['row']} · {d['column']} · {_shown(d['value'])} · {d['source_id']}"
        for d in _real_disagreements(queue["disagreements"], live_values)
    ]
    reviewed = [f"- {r['row']} · {r['source_id']}" for r in queue["on_reviewed"]]
    nones = [
        f"- {n['source_id']} · {n['reason']}" for n in queue["none"] if n["source_id"] in none_ids
    ]

    priority_note = (
        f" ({' and '.join(config.priority_values)} first)" if config.priority_values else ""
    )
    lines = [
        f"# {config.target} — Cowork handoff",
        "",
        "Written by ISA's `research` stage and rebuilt after every apply. Each value reads",
        "`column · value · source · trust`; trust is `stated`, `inferred` or `default`.",
        "",
        "## Queue for Cowork",
        "",
        *_section(f"Rows needing the shop pass{priority_note}", shop),
        *(_section(f"{' and '.join(marks)} marks set by default", defaults) if marks else []),
        *_section("Options the research log lacks (values ISA dropped)", missing),
        *_section(
            "Values that disagree with a filled cell (row · column · proposed · save)",
            disagreements,
        ),
        *_section("New saves on rows already Enriched or Reviewed", reviewed),
        *_section("Saves that are neither brand nor lesson (stay Routed)", nones),
        "## Rows",
        "",
    ]
    for pid in order:
        lines.append(f"### {names[pid]}")
        live = live_values.get(pid, {})
        for record in sorted(
            (r for r in records if r["page_id"] == pid), key=lambda r: r["column"]
        ):
            column = record["column"]
            if column in live and _same(record["value"], live[column]):
                lines.append(
                    f"- {column} · {_shown(record['value'])} · {record['source']} · {record['trust']}"
                )
            else:
                lines.append(f"- {column} · changed since ISA")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def write_handoff(env, text: str) -> Path:
    path = Path(env.data_dir) / "idb" / "cowork-handoff.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def build_handoff(env, config: IntelConfig | None = None) -> Path:
    """Rebuild the handoff from every run record, every apply's queue and a live
    research log read."""
    config = resolve(config)
    records = load_run_records(Path(env.data_dir) / "idb" / "runs")
    queue = load_queue(Path(env.data_dir) / "idb" / "queue")
    live_values, options = read_live_values(env, config)
    text = render_handoff(
        records,
        live_values,
        queue,
        live_options=options,
        none_ids=none_save_ids(idb.query_routed_intel(env, config)),
        config=config,
    )
    return write_handoff(env, text)
