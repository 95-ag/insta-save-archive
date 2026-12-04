"""Intel reply parsing and the rules for which research-database cells ISA may write.

Pure logic, no Notion client. A malformed field costs that field, never the save.
"""

from dataclasses import dataclass, replace
from typing import Literal

from insta_save.destinations.biz_research_log.config import (
    IntelConfig,
    TeachRule,
    resolve,
)
from insta_save.destinations.biz_research_log.match import IdbRow

_SOURCES = frozenset({"caption", "transcript", "ocr", "summary", "title"})
_TRUSTS = frozenset({"stated", "inferred", "default"})
_OPTION_TYPES = frozenset({"select", "multi_select"})


@dataclass(frozen=True)
class FieldValue:
    column: str
    value: str | list[str]
    source: str
    trust: str
    # Set on a value ISA derived from another cell, not read from the save.
    derived: bool = False


@dataclass(frozen=True)
class Entity:
    kind: Literal["brand", "lesson"]
    name: str
    handle: str | None
    shop_url: str | None
    fields: tuple[FieldValue, ...]
    steps: tuple[str, ...]
    lead: str | None = None
    points: tuple[tuple[str, str], ...] = ()
    watch: bool = False


@dataclass(frozen=True)
class SaveReply:
    source_id: str
    kind: Literal["brand", "lesson", "none"]
    entities: tuple[Entity, ...]
    reason: str | None
    dropped: tuple[str, ...]


@dataclass(frozen=True)
class CellPlan:
    writes: dict[str, FieldValue]
    disagreements: list[FieldValue]


def model_columns(config: IntelConfig) -> frozenset[str]:
    """Name comes from the entity, Research Status from `research_status_write`, the constant cells
    from `constant_fields` and the kind column from the entity's kind — never the model."""
    reserved = {"Name", "Research Status", *config.constant_cells}
    if config.kind_column:
        reserved.add(config.kind_column)
    return frozenset(config.columns) - reserved


def constant_fields(config: IntelConfig) -> tuple[FieldValue, ...]:
    """The cells ISA sets the same on every row it creates."""
    return tuple(
        FieldValue(column, list(value) if isinstance(value, list) else value, "title", "stated")
        for column, value in config.constant_cells.items()
    )


def _text(value) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _clean_value(column: str, value, config: IntelConfig):
    """The value in the shape its column type takes, or None when it cannot be used."""
    column_type = config.columns[column]
    if column_type == "multi_select":
        items = [value] if isinstance(value, str) else value
        if not isinstance(items, list):
            return None
        texts = [_text(item) for item in items]
        return texts if texts and all(texts) else None
    return _text(value)


def _parse_field(raw, dropped: list[str], config: IntelConfig) -> FieldValue | None:
    column = raw.get("column") if isinstance(raw, dict) else None
    if column not in model_columns(config):
        dropped.append(f"column {column!r} is not writable")
        return None
    value = _clean_value(column, raw.get("value"), config)
    if value is None:
        dropped.append(f"{column}: malformed value")
        return None
    if raw.get("source") not in _SOURCES or raw.get("trust") not in _TRUSTS:
        dropped.append(f"{column}: unknown source or trust")
        return None
    return FieldValue(column, value, raw["source"], raw["trust"])


def _parse_fields(raw_fields, dropped: list[str], config: IntelConfig) -> list[FieldValue]:
    if not isinstance(raw_fields, list):
        return []
    parsed = (_parse_field(raw, dropped, config) for raw in raw_fields)
    return [field for field in parsed if field is not None]


def _with_learning(
    fields: list[FieldValue], source: str, trust: str, rule: TeachRule
) -> list[FieldValue]:
    """The rule's column always names the rule's value when the entity carries steps; an existing
    value keeps its own source and trust."""
    for index, field in enumerate(fields):
        if field.column == rule.column:
            if rule.value not in field.value:
                fields[index] = FieldValue(
                    rule.column, [*field.value, rule.value], field.source, field.trust
                )
            return fields
    return [*fields, FieldValue(rule.column, [rule.value], source, trust)]


def brand_teaches(tags, steps, rule: TeachRule) -> bool:
    """A brand row teaches only when its save does: by format, or by stating a method at length.
    The model's own value on a brand is ignored — "shows its process" put it on promos and on
    brands that state no step, and it drifted from run to run."""
    tags = set(tags or ())
    if tags & set(rule.content_types):
        return True
    return len(steps) >= rule.min_steps and "promo" not in tags


def _without_learning(fields: list[FieldValue], rule: TeachRule) -> list[FieldValue]:
    out = []
    for field in fields:
        if field.column == rule.column:
            kept = [value for value in field.value if value != rule.value]
            if not kept:
                continue
            field = FieldValue(rule.column, kept, field.source, field.trust)
        out.append(field)
    return out


def _with_derived(fields: list[FieldValue], config: IntelConfig) -> list[FieldValue]:
    """A derived cell is filled from the type column when the save states nothing for it, judged
    as the type was; `plan_cells` keeps it only on a row of that type."""
    type_field = next((f for f in fields if f.column == config.type_column), None)
    if type_field is None:
        return fields
    out = list(fields)
    for cell in config.derived_cells:
        if cell.when_value in type_field.value and all(f.column != cell.then_column for f in out):
            out.append(
                FieldValue(
                    cell.then_column, cell.then_value, type_field.source, cell.trust, derived=True
                )
            )
    return out


def _steps(raw) -> tuple[str, ...]:
    if not isinstance(raw, list):
        return ()
    return tuple(step for step in (_text(item) for item in raw) if step)


def _points(raw) -> tuple[tuple[str, str], ...]:
    """(label, text) pairs; a point missing either is dropped, and steps never ride here."""
    if not isinstance(raw, list):
        return ()
    out = []
    for point in raw:
        if not isinstance(point, dict):
            continue
        label, text = _text(point.get("label")), _text(point.get("text"))
        if label and text and label.lower() != "steps":
            out.append((label, text))
    return tuple(out)


def _entry(raw) -> dict:
    return {
        "lead": _text(raw.get("lead")),
        "points": _points(raw.get("points")),
        "watch": raw.get("watch") is True,
    }


def _parse_brand(raw, dropped: list[str], tags, config: IntelConfig) -> Entity | None:
    name = _text(raw.get("name")) if isinstance(raw, dict) else None
    if name is None:
        dropped.append("brand without a name")
        return None
    fields = _parse_fields(raw.get("fields"), dropped, config)
    steps = _steps(raw.get("process_steps"))
    rule = config.teach_rule
    if rule:
        fields = _without_learning(fields, rule)
        if brand_teaches(tags, steps, rule):
            fields = _with_learning(fields, "title", "inferred", rule)
    fields = _with_derived(fields, config)
    return Entity(
        "brand",
        name,
        _text(raw.get("instagram_handle")),
        _text(raw.get("shop_url")),
        tuple(fields),
        steps,
        **_entry(raw),
    )


def _parse_lesson(raw, dropped: list[str], config: IntelConfig) -> Entity | None:
    title = _text(raw.get("title")) if isinstance(raw, dict) else None
    if title is None:
        dropped.append("lesson without a title")
        return None
    fields = _parse_fields(raw.get("fields"), dropped, config)
    if config.teach_rule:
        # No evidence sets the rule's value on a lesson row — the row kind does, so trust is `default`.
        fields = _with_learning(fields, "title", "default", config.teach_rule)
    steps = _steps(raw.get("steps"))
    return Entity("lesson", title, None, None, tuple(fields), steps, **_entry(raw))


def parse_reply_line(
    obj: dict, known_ids, tags_by_id: dict | None = None, config: IntelConfig | None = None
) -> SaveReply | None:
    """`tags_by_id` carries each save's tags, which decide whether a brand row teaches."""
    config = resolve(config)
    source_id = obj.get("source_id") if isinstance(obj, dict) else None
    kind = obj.get("kind") if isinstance(obj, dict) else None
    if source_id not in known_ids or kind not in ("brand", "lesson", "none"):
        return None
    dropped: list[str] = []
    entities: list[Entity] = []
    if kind in ("brand", "lesson"):
        key = "brands" if kind == "brand" else "lessons"
        tags = (tags_by_id or {}).get(source_id, ())
        raw_entities = obj.get(key)
        for raw in raw_entities if isinstance(raw_entities, list) else []:
            if kind == "brand":
                entity = _parse_brand(raw, dropped, tags, config)
            else:
                entity = _parse_lesson(raw, dropped, config)
            if entity is not None:
                entities.append(entity)
        if not entities:
            dropped.append(f"no usable {key}")
    return SaveReply(source_id, kind, tuple(entities), _text(obj.get("reason")), tuple(dropped))


def validate_options(
    fields: tuple[FieldValue, ...],
    options: dict[str, set[str]],
    config: IntelConfig | None = None,
) -> tuple[tuple[FieldValue, ...], list[tuple[str, str]]]:
    """Drop values with no live option; a select column with no live list keeps nothing."""
    config = resolve(config)
    kept: list[FieldValue] = []
    missing: list[tuple[str, str]] = []
    for field in fields:
        if config.columns[field.column] not in _OPTION_TYPES:
            kept.append(field)
            continue
        live = options.get(field.column, set())
        values = field.value if isinstance(field.value, list) else [field.value]
        good = [value for value in values if value in live]
        missing.extend((field.column, value) for value in values if value not in live)
        if good:
            value = good if isinstance(field.value, list) else good[0]
            kept.append(replace(field, value=value))
    return tuple(kept), missing


def _plan_type(row: IdbRow, field: FieldValue, plan: CellPlan, rule: TeachRule) -> None:
    """Only a row ISA made gains the rule's value in a filled type column; on the owner's row it is
    listed."""
    proposed = field.value
    if row.isa_made and rule.value in proposed and rule.value not in row.brand_type:
        plan.writes[rule.column] = FieldValue(
            rule.column, [*row.brand_type, rule.value], field.source, field.trust
        )
    added = (rule.value,) if row.isa_made else ()
    others = [value for value in proposed if value not in (*row.brand_type, *added)]
    if others:
        plan.disagreements.append(FieldValue(rule.column, others, field.source, field.trust))


def _derivation_holds(
    row: IdbRow, fields: tuple[FieldValue, ...], config: IntelConfig, field: FieldValue
) -> bool:
    """A filled type column is the row's; an empty one takes the save's."""
    if config.type_column in row.filled:
        values = row.brand_type
    else:
        values = next((f.value for f in fields if f.column == config.type_column), ())
    return any(
        cell.then_column == field.column and cell.when_value in values
        for cell in config.derived_cells
    )


def plan_cells(
    row: IdbRow | None, fields: tuple[FieldValue, ...], config: IntelConfig | None = None
) -> CellPlan:
    config = resolve(config)
    rule = config.teach_rule
    plan = CellPlan(writes={}, disagreements=[])
    for field in fields:
        if field.derived and row is not None and not _derivation_holds(row, fields, config, field):
            continue
        if row is None or field.column not in row.filled:
            plan.writes.setdefault(field.column, field)
        elif rule and field.column == rule.column:
            _plan_type(row, field, plan, rule)
        else:
            plan.disagreements.append(field)
    return plan


def research_status_write(row: IdbRow | None) -> str | None:
    return "Imported" if row is None or not row.research_status else None
