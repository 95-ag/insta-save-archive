"""The `intel` stage: file each save routed to the Biz Research Log into a row.

Sibling of `recipe`: prepare (reads, no model) -> fill (model, staged, nothing written to the IDB)
-> apply (write, re-read, relate, then Distributed). The IDB is the user's own database, so a row
they filled is never changed — only empty cells are written — and a save is related and marked
Distributed only after every one of its rows has been read back with the save's link on the page.
"""

import json
import logging
import time
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

from insta_save.adapters import notion
from insta_save.destinations import shared
from insta_save.destinations.biz_research_log import notion as idb
from insta_save.backends import claude_p
from insta_save.backends.base import parse_results_jsonl
from insta_save.helpers.model_call import call_checked
from insta_save.destinations.biz_research_log.blocks import FROM_SAVES, from_saves_heading, save_entry
from insta_save.destinations.biz_research_log.cells import (
    Entity,
    FieldValue,
    SaveReply,
    constant_fields,
    parse_reply_line,
    plan_cells,
    research_status_write,
    validate_options,
)
from insta_save.destinations.biz_research_log.config import KIND_VALUES, IntelConfig, resolve
from insta_save.destinations.biz_research_log.match import (
    IdbRow,
    brand_keys,
    match_brand,
    normalise_handle,
    normalise_name,
)

log = logging.getLogger(__name__)

NONE_NOTE = "intel: none"
_REVIEWED = ("Enriched", "Reviewed")
_SUMMARY_LABEL = "summary (English distillation of this post, by an earlier stage):"


def staging_dir(env) -> Path:
    d = Path(env.tmp_dir) / "intel"
    d.mkdir(parents=True, exist_ok=True)
    return d


# A previous cycle's replies would otherwise be applied against this cycle's batch.
_STAGED_FILES = ("replies.json", "preview.json", "failed-reply.txt")


def _clear_staging(env) -> None:
    d = staging_dir(env)
    for name in _STAGED_FILES:
        (d / name).unlink(missing_ok=True)


def _row_to_json(row: IdbRow) -> dict:
    data = asdict(row)
    data["filled"] = sorted(row.filled)
    data["body_links"] = sorted(row.body_links)
    return data


def _row_from_json(data: dict) -> IdbRow:
    return IdbRow(
        **{
            **data,
            "brand_type": tuple(data["brand_type"]),
            "filled": frozenset(data["filled"]),
            "body_links": frozenset(data["body_links"]),
        }
    )


def prepare(env, *, only: set[str] | None = None, config: IntelConfig | None = None) -> dict:
    """Resolve each routed save to done, or stage it for the model.

    Only a save already related to a row that holds its link is done: apply relates a row after
    reading it back, so the relation is the proof. A link on an unrelated row is an interrupted
    apply, and it is staged so apply can re-verify that row instead of trusting it."""
    config = resolve(config)
    _clear_staging(env)
    rows, options = idb.read_idb(env, config)
    rows_by_id = {row.page_id: row for row in rows}
    counts = {"staged": 0, "done": 0, "skipped_none": 0}
    staged = []
    for item in idb.query_routed_intel(env, config):
        if only is not None and item["source_id"] not in only:
            continue
        if (item["distribute_notes"] or "").startswith(NONE_NOTE):
            counts["skipped_none"] += 1
            continue
        link = item["ig_link"]
        related = [rid for rid in item["intel"] if rid in rows_by_id]
        if any(link in rows_by_id[rid].body_links for rid in related):
            shared.write_distributed(env, item["page_id"], env.intel_version)
            counts["done"] += 1
            continue
        staged.append({**item, "content": notion.get_page_content(env, item["page_id"])})
    counts["staged"] = len(staged)
    batch = {
        "items": staged,
        "rows": [_row_to_json(row) for row in rows],
        "options": {column: sorted(values) for column, values in options.items()},
    }
    (staging_dir(env) / "batch.json").write_text(
        json.dumps(batch, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    log.info("intel.prepare: %s", counts)
    return counts


def _render_items(items) -> str:
    """One block per save: the raw source first, then enrich's summary, labelled as derived."""
    out = []
    for item in items:
        content = item.get("content") or {}
        parts = [
            f"id: {item['source_id']}",
            f"title: {item.get('title') or ''}",
            f"author: {content.get('author') or ''}",
            f"collections: {', '.join(item.get('collections') or [])}",
        ]
        for key in ("caption", "transcript", "ocr_text"):
            if content.get(key):
                parts.append(f"{key}: {content[key]}")
        if item.get("summary"):
            parts.append(f"{_SUMMARY_LABEL} {item['summary']}")
        out.append("\n".join(parts))
    return "\n\n---\n\n".join(out)


def _render_options(options: dict) -> str:
    return "\n".join(
        f"  - {column}: {', '.join(sorted(options[column]))}" for column in sorted(options)
    )


def _render_prompt(template: str, options: dict, items, business: str | None = None) -> str:
    """Fill the template's slots. A template without `{business}` (an owner copy) renders as it
    always did; one with it needs the business line, or the model would judge relevance blind."""
    if "{business}" in template:
        if not business:
            raise ValueError(
                "intel.json: set 'business' to a line saying what your business makes or sells "
                "— the prompt cannot judge what is relevant without it"
            )
        template = template.replace("{business}", business)
    return template.replace("{options}", _render_options(options)).replace(
        "{items}", _render_items(items)
    )


def _usable(reply: SaveReply | None) -> bool:
    """A brand or lesson reply with no usable row would mark its save done against nothing."""
    return reply is not None and (reply.kind == "none" or bool(reply.entities))


def _lesson_value(config: IntelConfig) -> str | None:
    return config.teach_rule.value if config.teach_rule else None


def _resolve(
    source_id, entity: Entity, rows, new_names, accept_possible, config: IntelConfig
) -> tuple[str, str | None]:
    """("row", page_id), or ("new", key) where key names a row this run already made."""
    if entity.kind == "lesson":
        return "new", None
    match = match_brand(
        entity.name, entity.handle, entity.shop_url, rows, new_names, _lesson_value(config)
    )
    if match.kind == "row":
        return "row", match.page_id
    if match.kind == "possible" and source_id in accept_possible:
        return "row", match.page_id
    return "new", match.page_id if match.kind == "new" else None


def _register(new_names: dict[str, str], entity: Entity, key: str, *, replace=True) -> None:
    """Every key of a brand this run creates points at its row, so a later save that writes the
    brand's name, handle or domain differently still lands on it."""
    for brand_key in brand_keys(entity.name, entity.handle, entity.shop_url):
        if replace or brand_key not in new_names:
            new_names[brand_key] = key


def _constants(options, config: IntelConfig) -> tuple[tuple, list[tuple[str, str]]]:
    """The constant cells for a row ISA creates — checked against the live options like any cell,
    so a database without the column or the option gets no write and the gap is reported."""
    return validate_options(constant_fields(config), options, config)


def _new_row_gaps(options, config: IntelConfig) -> list[tuple[str, str]]:
    """Options a row ISA creates would lack: its constants' and its first status."""
    return [
        *_constants(options, config)[1],
        *_status_to_write(research_status_write(None), options, config)[1],
    ]


def _preview(rows, options, replies: list[SaveReply], config: IntelConfig) -> dict:
    rows_by_id = {row.page_id: row for row in rows}
    out = {
        "new_brand": [],
        "matched": [],
        "possible": [],
        "lessons": [],
        "none": [],
        "missing_options": set(),
        "disagreements": [],
    }
    new_names: dict[str, str] = {}
    for reply in replies:
        if reply.kind == "none":
            out["none"].append({"source_id": reply.source_id, "reason": reply.reason})
            continue
        for entity in reply.entities:
            kept, missing = validate_options(entity.fields, options, config)
            out["missing_options"].update(missing)
            row = None
            if entity.kind == "lesson":
                out["lessons"].append({"source_id": reply.source_id, "title": entity.name})
                out["missing_options"].update(_new_row_gaps(options, config))
            else:
                match = match_brand(
                    entity.name,
                    entity.handle,
                    entity.shop_url,
                    rows,
                    new_names,
                    _lesson_value(config),
                )
                entry = {"source_id": reply.source_id, "name": entity.name}
                if match.kind == "row":
                    row = rows_by_id[match.page_id]
                    out["matched"].append({**entry, "row": row.name})
                elif match.kind == "possible":
                    out["possible"].append({**entry, "row": rows_by_id[match.page_id].name})
                    out["missing_options"].update(_new_row_gaps(options, config))
                    _register(new_names, entity, f"new:{len(new_names)}", replace=False)
                else:
                    out["new_brand"].append({**entry, "merged": match.page_id is not None})
                    if match.page_id is None:
                        out["missing_options"].update(_new_row_gaps(options, config))
                        _register(new_names, entity, f"new:{len(new_names)}")
            out["missing_options"].update(
                validate_options(_kind_fields(entity, config, row), options, config)[1]
            )
            if row is not None:
                for field in plan_cells(row, kept, config).disagreements:
                    out["disagreements"].append(
                        {
                            "source_id": reply.source_id,
                            "row": row.name,
                            "column": field.column,
                            "value": field.value,
                        }
                    )
    out["missing_options"] = sorted([list(pair) for pair in out["missing_options"]])
    return out


def fill(
    env,
    *,
    model,
    template,
    call=None,
    sleep=time.sleep,
    chunk_size=8,
    config: IntelConfig | None = None,
) -> dict:
    """One checked model call per chunk. Stages the raw reply objects and a preview; writes nothing
    to the IDB."""
    config = resolve(config)
    call = call or claude_p.consolidate
    d = staging_dir(env)
    batch = json.loads((d / "batch.json").read_text(encoding="utf-8"))
    items = batch["items"]
    options = {column: set(values) for column, values in batch["options"].items()}
    rows = [_row_from_json(data) for data in batch["rows"]]
    raw_objects: list[dict] = []
    parsed: list[SaveReply] = []
    # Hiding every non-model column would also change the owner's prompt; the kind column is
    # code-written and absent from the owner's schema, so dropping it alone leaves that prompt as is.
    prompt_options = {c: v for c, v in options.items() if c != config.kind_column}
    chunks = [items[start : start + chunk_size] for start in range(0, len(items), chunk_size)]
    failed_chunks, last_error = 0, None
    for number, chunk in enumerate(chunks, start=1):
        known = {item["source_id"] for item in chunk}
        tags = {item["source_id"]: item.get("tags") or [] for item in chunk}

        def check(reply, known=known, tags=tags):
            objects, bad = parse_results_jsonl(reply)
            for raw in bad:
                log.warning("intel.fill: unparseable reply line: %s", raw[:160])
            usable = [(obj, parse_reply_line(obj, known, tags, config)) for obj in objects]
            usable = [(obj, reply_) for obj, reply_ in usable if _usable(reply_)]
            if not usable:
                raise ValueError("the reply holds no usable save")
            return usable

        try:
            answered = call_checked(
                _render_prompt(template, prompt_options, chunk, config.business),
                model,
                call=call,
                sleep=sleep,
                label=f"intel.fill: chunk {number}/{len(chunks)}",
                check=check,
                keep=d / "failed-reply.txt",
            )
        except RuntimeError as exc:
            failed_chunks, last_error = failed_chunks + 1, exc
            log.error("intel.fill: %s — its saves stay Routed", exc)
            continue
        for obj, reply in answered:
            if reply.source_id not in {r.source_id for r in parsed}:
                raw_objects.append(obj)
                parsed.append(reply)
        sleep(1)
    if chunks and failed_chunks == len(chunks):
        raise last_error

    (d / "replies.json").write_text(
        json.dumps(raw_objects, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (d / "preview.json").write_text(
        json.dumps(_preview(rows, options, parsed, config), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    kinds = [reply.kind for reply in parsed]
    return {
        "brand": kinds.count("brand"),
        "lesson": kinds.count("lesson"),
        "none": kinds.count("none"),
        "unanswered": len(items) - len(parsed),
        "none_share": kinds.count("none") / len(items) if items else 0.0,
    }


def _append_brand_body(env, row_id: str, bullet: dict) -> None:
    """Add a save's bullet under the row's `From saves` H2, creating the H2 below the clipping."""
    blocks = shared.get_blocks_deep(env, row_id, max_depth=0)
    last_anchor, in_section = None, False
    for block in blocks:
        kind = block["type"]
        text = "".join(s.get("plain_text", "") for s in block.get(kind, {}).get("rich_text", []))
        if kind == "heading_2" and text.strip() == FROM_SAVES:
            in_section = True
        elif kind.startswith("heading_"):
            in_section = False
        if in_section:
            last_anchor = block["id"]
    if last_anchor is None:
        idb.append_idb_body(env, row_id, [from_saves_heading(), bullet], after=None)
    else:
        idb.append_idb_body(env, row_id, [bullet], after=last_anchor)


def _kind_fields(entity: Entity, config: IntelConfig, live: IdbRow | None) -> tuple:
    """The kind cell, set from the entity and never by the model. A kind the user already filled
    stays theirs."""
    if not config.kind_column or (live is not None and config.kind_column in live.filled):
        return ()
    return (FieldValue(config.kind_column, KIND_VALUES[entity.kind], "title", "stated"),)


def _status_to_write(
    status: str | None, options: dict, config: IntelConfig
) -> tuple[str | None, list[tuple[str, str]]]:
    """The status, unless the live column lacks that option — then nothing is written and the gap
    is reported, as for any other cell. A config with no status column writes none."""
    if status is None or "Research Status" not in config.columns:
        return None, []
    kept, missing = validate_options(
        (FieldValue("Research Status", status, "title", "stated"),), options, config
    )
    return (status if kept else None), missing


def _cell_properties(plan, status, config: IntelConfig | None = None) -> dict:
    config = resolve(config)
    props = {
        column: idb.property_payload(column, f.value, config) for column, f in plan.writes.items()
    }
    if status:
        props["Research Status"] = idb.property_payload("Research Status", status, config)
    return props


def _verified(live: IdbRow, link: str, writes: dict, config: IntelConfig) -> bool:
    if link not in live.body_links:
        return False
    for column, field in writes.items():
        if column == config.type_column:
            values = field.value if isinstance(field.value, list) else [field.value]
            if not set(values) <= set(live.brand_type):
                return False
        elif column not in live.filled:
            return False
    return True


def _holder(
    entity: Entity, holders: list[IdbRow], lessons_in_reply: int, config: IntelConfig
) -> str | None:
    """A row that already holds this save's link: left by an earlier apply that stopped before the
    relation, so it is finished, not duplicated. Such a row is unrelated, so it reads as not ISA's
    and a brand match to it is only `possible` — the link it holds is what makes it this save's."""
    if entity.kind == "brand":
        match = match_brand(
            entity.name, entity.handle, entity.shop_url, holders, {}, _lesson_value(config)
        )
        return match.page_id if match.kind in ("row", "possible") else None
    wanted = normalise_name(entity.name)
    for row in holders:
        if wanted and normalise_name(row.name) == wanted:
            return row.page_id
    learning = [row for row in holders if row.brand_type == (_lesson_value(config),)]
    if lessons_in_reply == 1 and len(learning) == 1:
        return learning[0].page_id
    return None


def _row_title(entity: Entity) -> str:
    """A new brand row is titled by its bare handle, so every model run names it alike; a brand
    whose post shows no handle keeps its own name."""
    if entity.kind == "brand":
        return normalise_handle(entity.handle) or entity.name
    return entity.name


class RowNotVerified(RuntimeError):
    """A row was created or updated but did not read back. Carries the row so the caller can
    still count it and, for a new brand, register it — or a later save would make a second."""

    def __init__(self, message: str, row_id: str, outcome: str):
        super().__init__(message)
        self.row_id, self.outcome = row_id, outcome


def _write_entity(
    env, item, entity: Entity, row_id, options, queue, config: IntelConfig
) -> tuple[str, str, list]:
    """Write one row's body, cells and status, and read it back. Returns (row_id, "created" |
    "updated", records); raises RowNotVerified when the read-back fails or disagrees. The caller
    relates the save only once every row of it verified."""
    live = None if row_id is None else idb.read_idb_row(env, row_id, config)
    kept, missing = validate_options(
        (*entity.fields, *_kind_fields(entity, config, live)), options, config
    )
    if row_id is None:
        constants, constants_missing = _constants(options, config)
        kept, missing = (*kept, *constants), [*missing, *constants_missing]
    status, status_missing = _status_to_write(research_status_write(live), options, config)
    queue["missing_options"].extend(
        {"source_id": item["source_id"], "column": c, "value": v}
        for c, v in [*missing, *status_missing]
    )
    link, title = item["ig_link"], item.get("title") or item["source_id"]
    if row_id is None:
        plan = plan_cells(None, kept, config)
        props = {
            "Name": idb.property_payload("Name", _row_title(entity), config),
            **_cell_properties(plan, status, config),
        }
        if entity.kind == "lesson":
            children = [save_entry(entity, title, link)]
        else:
            children = [
                from_saves_heading(),
                save_entry(entity, title, link),
            ]
        row_id = idb.create_idb_row(env, properties=props, children=children)
        outcome = "created"
    else:
        if link not in live.body_links:
            _append_brand_body(env, row_id, save_entry(entity, title, link))
        plan = plan_cells(live, kept, config)
        props = _cell_properties(plan, status, config)
        if props:
            idb.update_idb_cells(env, row_id, props)
        for field in plan.disagreements:
            queue["disagreements"].append(
                {
                    "source_id": item["source_id"],
                    "row": live.name,
                    "column": field.column,
                    "value": field.value,
                }
            )
        if live.research_status in _REVIEWED:
            queue["on_reviewed"].append({"source_id": item["source_id"], "row": live.name})
        outcome = "updated"
    try:
        live = idb.read_idb_row(env, row_id, config)
    except RuntimeError as exc:
        raise RowNotVerified(str(exc), row_id, outcome) from exc
    stamp = datetime.now(timezone.utc).isoformat()
    records = [
        {
            "source_id": item["source_id"],
            "page_id": row_id,
            "row_name": live.name or entity.name,
            "column": column,
            "value": field.value,
            "source": field.source,
            "trust": field.trust,
            "written_at": stamp,
        }
        for column, field in plan.writes.items()
    ]
    if not _verified(live, link, plan.writes, config):
        raise RowNotVerified(
            f"row {row_id} did not read back with {link} and its written cells", row_id, outcome
        )
    return row_id, outcome, records


def _relate_and_finish(env, item, row_ids: list[str], version: str) -> None:
    """One relation write for all the save's rows, then Distributed. A failure leaves the save
    Routed; a row it holds is found again by its link on the next apply."""
    idb.set_intel_relation(env, item["page_id"], row_ids)
    shared.write_distributed(env, item["page_id"], version)


def apply(
    env,
    *,
    version,
    accept_possible: set[str] | frozenset = frozenset(),
    config: IntelConfig | None = None,
) -> dict:
    """Per save: body -> cells -> status -> read back each row -> relate all -> Distributed."""
    config = resolve(config)
    replies_file = staging_dir(env) / "replies.json"
    if not replies_file.exists():
        raise RuntimeError("nothing staged — run isa run --stage intel first")
    raw = json.loads(replies_file.read_text(encoding="utf-8"))
    known = {obj.get("source_id") for obj in raw}
    items = {item["source_id"]: item for item in idb.query_routed_intel(env, config)}
    tags = {source_id: item.get("tags") or [] for source_id, item in items.items()}
    replies = [r for r in (parse_reply_line(obj, known, tags, config) for obj in raw) if _usable(r)]
    rows, options = idb.read_idb(env, config)
    new_names: dict[str, str] = {}
    counts = {"created": 0, "updated": 0, "distributed": 0, "none": 0, "failed": 0}
    queue = {"missing_options": [], "disagreements": [], "on_reviewed": [], "none": []}
    idb_dir = Path(env.data_dir) / "idb"
    (idb_dir / "runs").mkdir(parents=True, exist_ok=True)
    (idb_dir / "queue").mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    run_file = idb_dir / "runs" / f"{stamp}.jsonl"

    def reread(row_id: str) -> None:
        nonlocal rows
        live = idb.read_idb_row(env, row_id, config)
        rows = [row for row in rows if row.page_id != row_id] + [live]

    try:
        for reply in replies:
            item = items.get(reply.source_id)
            if item is None:
                log.warning("intel.apply: %s is no longer Routed — skipped", reply.source_id)
                continue
            if reply.kind == "none":
                reason = reply.reason or "no reason given"
                idb.write_intel_none(env, item["page_id"], reason)
                queue["none"].append({"source_id": reply.source_id, "reason": reason})
                counts["none"] += 1
                continue
            written: list[str] = []
            holders = [row for row in rows if item["ig_link"] in row.body_links]
            lessons = sum(entity.kind == "lesson" for entity in reply.entities)
            for entity in reply.entities:
                key = _holder(entity, holders, lessons, config)
                if key is None:
                    _, key = _resolve(
                        reply.source_id, entity, rows, new_names, accept_possible, config
                    )
                try:
                    row_id, outcome, records = _write_entity(
                        env, item, entity, key, options, queue, config
                    )
                except RowNotVerified as exc:
                    counts[exc.outcome] += 1
                    if exc.outcome == "created" and entity.kind == "brand":
                        _register(new_names, entity, exc.row_id)
                    log.error("intel.apply: %s stays Routed — %s", reply.source_id, exc)
                    continue
                except RuntimeError as exc:
                    log.error("intel.apply: %s stays Routed — %s", reply.source_id, exc)
                    continue
                counts[outcome] += 1
                with run_file.open("a", encoding="utf-8") as handle:
                    for record in records:
                        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
                if outcome == "created" and entity.kind == "brand":
                    _register(new_names, entity, row_id)
                try:
                    reread(row_id)
                except RuntimeError as exc:
                    log.error("intel.apply: %s stays Routed — %s", reply.source_id, exc)
                    continue
                written.append(row_id)
            if len(written) < len(reply.entities):
                counts["failed"] += 1
                continue
            try:
                _relate_and_finish(env, item, written, version)
            except RuntimeError as exc:
                log.error("intel.apply: %s stays Routed — %s", reply.source_id, exc)
                counts["failed"] += 1
                continue
            counts["distributed"] += 1
            for row_id in dict.fromkeys(written):
                try:
                    reread(row_id)
                except RuntimeError as exc:  # the save is done; only the local copy is stale
                    log.warning("intel.apply: could not re-read row %s — %s", row_id, exc)
    finally:
        (idb_dir / "queue" / f"{stamp}.json").write_text(
            json.dumps(queue, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    return counts
