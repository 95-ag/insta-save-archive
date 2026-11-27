"""The Cowork handoff file: the latest state of every value ISA wrote to the Intelligence Database.

One-way, rebuilt after every apply from all run records plus a live read of the IDB, so a cell the
user edited since ISA wrote it is shown as `changed since ISA` with no trust level to lean on.
"""

import json
from pathlib import Path

from notion_client import Client

from insta_save.adapters import notion_intel as idb
from insta_save.intel_cells import WRITABLE

_PRIORITY_TYPES = ("Competitor", "Supplier")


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
    """Every apply's queue merged, so a pilot's entries survive the run after it."""
    merged = {"missing_options": [], "disagreements": [], "on_reviewed": [], "none": []}
    paths = sorted(Path(queue_dir).glob("*.json")) if Path(queue_dir).is_dir() else []
    for path in paths:
        queue = json.loads(path.read_text(encoding="utf-8"))
        for key, entries in merged.items():
            entries.extend(e for e in queue.get(key, []) if e not in entries)
    return merged


def _live_value(column: str, prop: dict):
    column_type = WRITABLE[column]
    if column_type == "title":
        return "".join(s.get("plain_text", "") for s in prop.get("title", [])).strip() or None
    if column_type == "rich_text":
        return "".join(s.get("plain_text", "") for s in prop.get("rich_text", [])).strip() or None
    if column_type == "select":
        return (prop.get("select") or {}).get("name")
    if column_type == "multi_select":
        return [o["name"] for o in prop.get("multi_select", [])] or None
    return prop.get("url")


def live_values_from_pages(pages: list[dict], title_name: str) -> dict[str, dict]:
    """page_id -> {column: live value} for the writable columns, empty cells left out."""
    out = {}
    for page in pages:
        props = page.get("properties", {})
        cells = {}
        for column in WRITABLE:
            prop = props.get(title_name if column == "Name" else column)
            value = _live_value(column, prop) if prop else None
            if value is not None:
                cells[column] = value
        out[page["id"]] = cells
    return out


def read_live_values(env) -> dict[str, dict]:
    """One query of the whole IDB, for comparing against what ISA recorded."""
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
            return live_values_from_pages(pages, title_name)
        cursor = resp.get("next_cursor")


def _same(recorded, live) -> bool:
    if isinstance(recorded, list) and isinstance(live, list):
        return sorted(recorded) == sorted(live)
    return recorded == live


def _shown(value) -> str:
    return ", ".join(value) if isinstance(value, list) else str(value)


def _section(title: str, lines: list[str]) -> list[str]:
    return [f"### {title}", *(lines or ["- none"]), ""]


def _brand_types(records: list[dict]) -> dict[str, dict]:
    return {r["page_id"]: r for r in records if r["column"] == "Brand Type"}


def _priority(brand_type: dict | None) -> int:
    value = (brand_type or {}).get("value") or []
    return 0 if any(t in value for t in _PRIORITY_TYPES) else 1


def render_handoff(records: list[dict], live_values: dict[str, dict], queue: dict) -> str:
    names: dict[str, str] = {}
    for record in records:
        names[record["page_id"]] = record["row_name"]
    brand_types = _brand_types(records)
    order = sorted(names, key=lambda pid: (_priority(brand_types.get(pid)), names[pid].lower()))

    shop = [
        (
            f"- {names[pid]} · {_shown(brand_types[pid]['value'])}"
            if pid in brand_types
            else f"- {names[pid]}"
        )
        for pid in order
    ]
    defaults = [
        f"- {names[pid]}"
        for pid in order
        if pid in brand_types
        and brand_types[pid]["trust"] == "default"
        and "Competitor" in brand_types[pid]["value"]
    ]
    missing = [
        f"- {m['column']} · {m['value']} · {m['source_id']}" for m in queue["missing_options"]
    ]
    disagreements = [
        f"- {d['row']} · {d['column']} · {_shown(d['value'])} · {d['source_id']}"
        for d in queue["disagreements"]
    ]
    reviewed = [f"- {r['row']} · {r['source_id']}" for r in queue["on_reviewed"]]
    nones = [f"- {n['source_id']} · {n['reason']}" for n in queue["none"]]

    lines = [
        "# Intelligence Database — Cowork handoff",
        "",
        "Written by ISA's `intel` stage and rebuilt after every apply. Each value reads",
        "`column · value · source · trust`; trust is `stated`, `inferred` or `default`.",
        "",
        "## Queue for Cowork",
        "",
        *_section("Rows needing the shop pass (Competitor and Supplier first)", shop),
        *_section("Competitor marks set by default", defaults),
        *_section("Options the IDB lacks (values ISA dropped)", missing),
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


def build_handoff(env) -> Path:
    """Rebuild the handoff from every run record, every apply's queue and a live IDB read."""
    records = load_run_records(Path(env.data_dir) / "idb" / "runs")
    queue = load_queue(Path(env.data_dir) / "idb" / "queue")
    return write_handoff(env, render_handoff(records, read_live_values(env), queue))
