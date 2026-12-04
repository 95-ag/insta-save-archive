"""Intel reply parsing and the rules for which Intelligence Database cells ISA may write.

Pure logic, no Notion client. A malformed field costs that field, never the save.
"""

from dataclasses import dataclass, replace
from typing import Literal

from insta_save.destinations.biz_research_log.match import IdbRow

WRITABLE: dict[str, str] = {
    "Name": "title",
    "Brand Type": "multi_select",
    "Saved Coz": "multi_select",
    "Instagram URL": "url",
    "Shop/Website": "url",
    "Country": "select",
    "City": "rich_text",
    "Technique": "multi_select",
    "Product Categories": "multi_select",
    "Research Status": "select",
    "Discovery Source": "multi_select",
}

# Name comes from the entity, Research Status from `research_status_write` and Discovery Source from
# `DISCOVERY` — never the model.
_MODEL_COLUMNS = frozenset(WRITABLE) - {"Name", "Research Status", "Discovery Source"}
_SOURCES = frozenset({"caption", "transcript", "ocr", "summary", "title"})
_TRUSTS = frozenset({"stated", "inferred", "default"})
_OPTION_TYPES = frozenset({"select", "multi_select"})
_LEARNING = "Learning"
# A brand row is Learning only when its save teaches: by format, or by stating a method at length.
# The model's own Learning on a brand is ignored — "shows its process" put it on promos and on
# brands that state no step, and it drifted from run to run.
_TEACHING_TYPES = frozenset({"tutorial", "tips-hacks"})
_MIN_TAUGHT_STEPS = 3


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


# Every row ISA makes comes from an Instagram save; the owner files those as "IG Reels".
DISCOVERY = FieldValue("Discovery Source", ["IG Reels"], "title", "stated")


def _text(value) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _clean_value(column: str, value):
    """The value in the shape its column type takes, or None when it cannot be used."""
    column_type = WRITABLE[column]
    if column_type == "multi_select":
        items = [value] if isinstance(value, str) else value
        if not isinstance(items, list):
            return None
        texts = [_text(item) for item in items]
        return texts if texts and all(texts) else None
    return _text(value)


def _parse_field(raw, dropped: list[str]) -> FieldValue | None:
    column = raw.get("column") if isinstance(raw, dict) else None
    if column not in _MODEL_COLUMNS:
        dropped.append(f"column {column!r} is not writable")
        return None
    value = _clean_value(column, raw.get("value"))
    if value is None:
        dropped.append(f"{column}: malformed value")
        return None
    if raw.get("source") not in _SOURCES or raw.get("trust") not in _TRUSTS:
        dropped.append(f"{column}: unknown source or trust")
        return None
    return FieldValue(column, value, raw["source"], raw["trust"])


def _parse_fields(raw_fields, dropped: list[str]) -> list[FieldValue]:
    if not isinstance(raw_fields, list):
        return []
    parsed = (_parse_field(raw, dropped) for raw in raw_fields)
    return [field for field in parsed if field is not None]


def _with_learning(fields: list[FieldValue], source: str, trust: str) -> list[FieldValue]:
    """Brand Type always names Learning when the entity carries steps; an existing value keeps
    its own source and trust."""
    for index, field in enumerate(fields):
        if field.column == "Brand Type":
            if _LEARNING not in field.value:
                fields[index] = FieldValue(
                    "Brand Type", [*field.value, _LEARNING], field.source, field.trust
                )
            return fields
    return [*fields, FieldValue("Brand Type", [_LEARNING], source, trust)]


def brand_teaches(tags, steps) -> bool:
    tags = set(tags or ())
    if tags & _TEACHING_TYPES:
        return True
    return len(steps) >= _MIN_TAUGHT_STEPS and "promo" not in tags


def _without_learning(fields: list[FieldValue]) -> list[FieldValue]:
    out = []
    for field in fields:
        if field.column == "Brand Type":
            kept = [value for value in field.value if value != _LEARNING]
            if not kept:
                continue
            field = FieldValue("Brand Type", kept, field.source, field.trust)
        out.append(field)
    return out


def _with_competitor_country(fields: list[FieldValue]) -> list[FieldValue]:
    """A Competitor is in India or sells into it by the Brand Type rule, so its empty Country is
    India, judged as the Brand Type was; `plan_cells` keeps it only on a Competitor row."""
    brand_type = next((f for f in fields if f.column == "Brand Type"), None)
    if brand_type is None or "Competitor" not in brand_type.value:
        return fields
    if any(f.column == "Country" for f in fields):
        return fields
    return [*fields, FieldValue("Country", "India", brand_type.source, "inferred", derived=True)]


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


def _parse_brand(raw, dropped: list[str], tags=()) -> Entity | None:
    name = _text(raw.get("name")) if isinstance(raw, dict) else None
    if name is None:
        dropped.append("brand without a name")
        return None
    fields = _without_learning(_parse_fields(raw.get("fields"), dropped))
    steps = _steps(raw.get("process_steps"))
    if brand_teaches(tags, steps):
        fields = _with_learning(fields, "title", "inferred")
    fields = _with_competitor_country(fields)
    return Entity(
        "brand",
        name,
        _text(raw.get("instagram_handle")),
        _text(raw.get("shop_url")),
        tuple(fields),
        steps,
        **_entry(raw),
    )


def _parse_lesson(raw, dropped: list[str]) -> Entity | None:
    title = _text(raw.get("title")) if isinstance(raw, dict) else None
    if title is None:
        dropped.append("lesson without a title")
        return None
    # No evidence sets Learning on a lesson row — the row kind does, so trust is `default`.
    fields = _with_learning(_parse_fields(raw.get("fields"), dropped), "title", "default")
    steps = _steps(raw.get("steps"))
    return Entity("lesson", title, None, None, tuple(fields), steps, **_entry(raw))


def parse_reply_line(obj: dict, known_ids, tags_by_id: dict | None = None) -> SaveReply | None:
    """`tags_by_id` carries each save's tags, which decide whether a brand row is Learning."""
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
                entity = _parse_brand(raw, dropped, tags)
            else:
                entity = _parse_lesson(raw, dropped)
            if entity is not None:
                entities.append(entity)
        if not entities:
            dropped.append(f"no usable {key}")
    return SaveReply(source_id, kind, tuple(entities), _text(obj.get("reason")), tuple(dropped))


def validate_options(
    fields: tuple[FieldValue, ...], options: dict[str, set[str]]
) -> tuple[tuple[FieldValue, ...], list[tuple[str, str]]]:
    """Drop values with no live option; a select column with no live list keeps nothing."""
    kept: list[FieldValue] = []
    missing: list[tuple[str, str]] = []
    for field in fields:
        if WRITABLE[field.column] not in _OPTION_TYPES:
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


def _plan_brand_type(row: IdbRow, field: FieldValue, plan: CellPlan) -> None:
    """Only a row ISA made gains Learning in a filled Brand Type; on the owner's row it is listed."""
    proposed = field.value
    if row.isa_made and _LEARNING in proposed and _LEARNING not in row.brand_type:
        plan.writes["Brand Type"] = FieldValue(
            "Brand Type", [*row.brand_type, _LEARNING], field.source, field.trust
        )
    added = (_LEARNING,) if row.isa_made else ()
    others = [value for value in proposed if value not in (*row.brand_type, *added)]
    if others:
        plan.disagreements.append(FieldValue("Brand Type", others, field.source, field.trust))


def _is_competitor(row: IdbRow, fields: tuple[FieldValue, ...]) -> bool:
    """A filled Brand Type is the row's; an empty one takes the save's."""
    if "Brand Type" in row.filled:
        return "Competitor" in row.brand_type
    return any(f.column == "Brand Type" and "Competitor" in f.value for f in fields)


def plan_cells(row: IdbRow | None, fields: tuple[FieldValue, ...]) -> CellPlan:
    plan = CellPlan(writes={}, disagreements=[])
    for field in fields:
        if field.derived and row is not None and not _is_competitor(row, fields):
            continue
        if row is None or field.column not in row.filled:
            plan.writes.setdefault(field.column, field)
        elif field.column == "Brand Type":
            _plan_brand_type(row, field, plan)
        else:
            plan.disagreements.append(field)
    return plan


def research_status_write(row: IdbRow | None) -> str | None:
    return "Imported" if row is None or not row.research_status else None
