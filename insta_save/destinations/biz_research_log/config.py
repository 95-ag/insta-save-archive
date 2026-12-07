"""The research database's shape and rules, read from gitignored config.

Everything that names the user's own database — its title, columns, constant and derived cells,
what makes a row a lesson — lives in `config/research.json`. An absent file is the generic Biz
Research Log, which `--add-columns` can create, so the stage never needs the user's names in code.
"""

import json
from dataclasses import dataclass, field
from pathlib import Path

GENERIC_COLUMNS = {
    "Name": "title",
    "Kind": "select",
    "Sells": "rich_text",
    "Price": "rich_text",
    "Saved because": "multi_select",
    "Instagram URL": "url",
    "Website": "url",
    "Research Status": "select",
}

KIND_VALUES = {"brand": "Brand", "lesson": "Lesson"}

_COLUMN_TYPES = frozenset({"select", "multi_select", "title", "rich_text", "url"})
_DEFAULT_INTEL = Path("config") / "research.json"


@dataclass(frozen=True)
class DerivedCell:
    """`then_column` takes `then_value` when `when_column` holds `when_value` and the save states
    nothing for `then_column`. `when_column` is the type column."""

    when_column: str
    when_value: str
    then_column: str
    then_value: str
    trust: str = "inferred"


@dataclass(frozen=True)
class TeachRule:
    """A brand row names `value` in `column` when its save teaches: by format, or by stating at
    least `min_steps` steps unless it is a promo."""

    column: str
    value: str
    content_types: tuple[str, ...] = ("tutorial", "tips-hacks")
    min_steps: int = 3


@dataclass(frozen=True)
class IntelConfig:
    target: str = "Biz Research Log"
    business: str | None = None
    columns: dict[str, str] = field(default_factory=lambda: dict(GENERIC_COLUMNS))
    kind_column: str | None = "Kind"
    # The column whose values classify a row; the derived and teach rules read it, so it must be a
    # multi_select when either is set.
    type_column: str = "Kind"
    website_column: str = "Website"
    url_column: str = "Instagram URL"
    constant_cells: dict[str, str | list[str]] = field(default_factory=dict)
    derived_cells: tuple[DerivedCell, ...] = ()
    teach_rule: TeachRule | None = None
    # Type values the handoff lists first.
    priority_values: tuple[str, ...] = ()


def _build(cls, raw, where: str, label: str):
    if not isinstance(raw, dict):
        raise ValueError(f"{where}: {label} must be an object")
    try:
        return cls(**raw)
    except TypeError as exc:
        known = ", ".join(cls.__dataclass_fields__)
        unknown = sorted(set(raw) - set(cls.__dataclass_fields__))
        detail = f"unknown key {unknown[0]!r} in {label}" if unknown else str(exc)
        raise ValueError(f"{where}: {detail} (known: {known})") from exc


def resolve(config: IntelConfig | None) -> IntelConfig:
    return config if config is not None else load_intel_config()


def load_intel_config(path: Path | str = _DEFAULT_INTEL) -> IntelConfig:
    path = Path(path)
    if not path.exists():
        return IntelConfig()
    where = str(path)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"{where}: not valid JSON ({exc})") from exc
    if not isinstance(raw, dict):
        raise ValueError(f"{where}: expected a JSON object")
    unknown = sorted(set(raw) - set(IntelConfig.__dataclass_fields__))
    if unknown:
        raise ValueError(f"{where}: unknown key {unknown[0]!r}")
    if "columns" in raw and not isinstance(raw["columns"], dict):
        raise ValueError(f"{where}: columns must be an object of column name to type")
    _check_shapes(raw, where)
    if "derived_cells" in raw:
        raw["derived_cells"] = tuple(
            _build(DerivedCell, cell, where, "derived_cells") for cell in raw["derived_cells"]
        )
    if raw.get("teach_rule") is not None:
        rule = dict(raw["teach_rule"]) if isinstance(raw["teach_rule"], dict) else raw["teach_rule"]
        if isinstance(rule, dict) and "content_types" in rule:
            rule["content_types"] = tuple(rule["content_types"])
        raw["teach_rule"] = _build(TeachRule, rule, where, "teach_rule")
    if "priority_values" in raw:
        raw["priority_values"] = tuple(raw["priority_values"])
    config = IntelConfig(**raw)
    _check(config, where)
    return config


def _is_texts(value) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _check_shapes(raw: dict, where: str) -> None:
    columns = raw.get("columns", {})
    if not all(isinstance(column_type, str) for column_type in columns.values()):
        raise ValueError(f"{where}: columns must map each column name to a type name")
    constants = raw.get("constant_cells", {})
    if not isinstance(constants, dict) or not all(
        isinstance(value, str) or _is_texts(value) for value in constants.values()
    ):
        raise ValueError(
            f"{where}: constant_cells must be an object of column name to text or list of text"
        )
    if not isinstance(raw.get("derived_cells", []), list):
        raise ValueError(f"{where}: derived_cells must be a list of objects")
    if "priority_values" in raw and not _is_texts(raw["priority_values"]):
        raise ValueError(f"{where}: priority_values must be a list of text")
    rule = raw.get("teach_rule")
    if isinstance(rule, dict) and "content_types" in rule and not _is_texts(rule["content_types"]):
        raise ValueError(f"{where}: teach_rule.content_types must be a list of text")


def _check(config: IntelConfig, where: str) -> None:
    for column, column_type in config.columns.items():
        if column_type not in _COLUMN_TYPES:
            raise ValueError(
                f"{where}: column {column!r} has type {column_type!r}, "
                f"not one of {', '.join(sorted(_COLUMN_TYPES))}"
            )
    titles = [column for column, column_type in config.columns.items() if column_type == "title"]
    if titles != ["Name"]:
        raise ValueError(
            f"{where}: columns must hold exactly one title column, named 'Name' (the research "
            f"database's title column must be called Name); found {titles or 'none'}"
        )
    references = {
        "type_column": config.type_column,
        "website_column": config.website_column,
        "url_column": config.url_column,
        **({"kind_column": config.kind_column} if config.kind_column else {}),
        **{f"constant_cells.{column}": column for column in config.constant_cells},
        **{
            f"derived_cells[{index}].then_column": cell.then_column
            for index, cell in enumerate(config.derived_cells)
        },
        **({"teach_rule.column": config.teach_rule.column} if config.teach_rule else {}),
    }
    for key, column in references.items():
        if column not in config.columns:
            raise ValueError(f"{where}: {key} names {column!r}, which is not in columns")
    for cell in config.derived_cells:
        if cell.when_column != config.type_column:
            raise ValueError(
                f"{where}: a derived cell reads {cell.when_column!r}, "
                f"but only the type column {config.type_column!r} can be read"
            )
    if config.teach_rule and config.teach_rule.column != config.type_column:
        raise ValueError(
            f"{where}: teach_rule.column {config.teach_rule.column!r} "
            f"is not the type column {config.type_column!r}"
        )
    if config.columns[config.type_column] not in ("select", "multi_select"):
        raise ValueError(
            f"{where}: type_column {config.type_column!r} must be a select or multi_select"
        )
    if (config.teach_rule or config.derived_cells) and (
        config.columns[config.type_column] != "multi_select"
    ):
        raise ValueError(
            f"{where}: the type column {config.type_column!r} must be a multi_select "
            f"for teach_rule and derived_cells"
        )
