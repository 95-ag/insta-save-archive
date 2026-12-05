"""Recipe-mode vocabulary: the destination DB's name, the controlled family list, the property
axes the model fills, and the deterministic tag -> property-axis map. Private, so it lives in
gitignored config rather than in code (no tag or page name is committed). An absent file is not
"disabled" as with routes: the stage cannot run without a target, so loading raises."""

import json
from dataclasses import dataclass, field
from pathlib import Path

_DEFAULT_RECIPES = Path("config") / "recipes.json"
DEFAULT_LINK_COLUMN = "Video Link"

# Reply keys the model already uses; an axis lowercasing to one of them would collide with it.
_RESERVED_REPLY_KEYS = frozenset(
    {
        "source_id",
        "is_recipe",
        "reason",
        "family",
        "variant",
        "ingredients",
        "steps",
        "tips",
        "effort",
    }
)


@dataclass(frozen=True)
class RecipeConfig:
    # route_target value AND the recipe DB's title - routing and resolution key on one string.
    target: str
    # family -> one-line definition. A family is OPTIONAL: a dish with no siblings takes a bare
    # title rather than a category invented to hold a single row.
    families: dict = field(default_factory=dict)
    # archive tag -> {recipe property: [values]}. The deterministic first layer; the model fills
    # only what no tag can state (Effort, Spicy, Course for a drink).
    tag_axes: dict = field(default_factory=dict)
    # ingredient word -> the grocery row it should resolve to. Curated, because neither half is
    # inferable: lime juice is what you get FROM a lime, and Sonamasoori is the default rice.
    ingredient_aliases: dict = field(default_factory=dict)
    # Ingredient words that are not groceries and never will be ("water"). Reporting them as
    # unmatched every run is noise, not a finding — 22 of 200 lines were water.
    ingredient_ignore: list = field(default_factory=list)
    # multi-select column -> its allowed values, or None to read them from the database's live
    # options. Only these columns are asked of the model and written.
    axes: dict[str, tuple[str, ...] | None] = field(default_factory=lambda: {"Cuisine": None})
    # Allowed values of the `Effort` select; None means Effort is neither asked nor written.
    effort: tuple[str, ...] | None = None
    link_column: str = DEFAULT_LINK_COLUMN

    def axes_for(self, tags) -> dict:
        merged = {}
        for tag in tags:
            for prop, values in self.tag_axes.get(tag, {}).items():
                merged.setdefault(prop, set()).update(values)
        return {prop: sorted(values) for prop, values in merged.items()}


def _texts(data, key, path):
    """`data[key]` as a tuple of non-empty strings."""
    value = data[key]
    if (
        not isinstance(value, list)
        or not value
        or not all(isinstance(v, str) and v.strip() for v in value)
    ):
        raise ValueError(f"{path}: {key!r} must be a non-empty list of text")
    return tuple(value)


def _load_axes(raw, path) -> dict:
    if not isinstance(raw, dict):
        raise ValueError(f"{path}: 'axes' must be an object of column name to values or null")
    axes = {}
    for name, values in raw.items():
        if not name.strip():
            raise ValueError(f"{path}: 'axes' has an empty column name")
        if name.lower() in _RESERVED_REPLY_KEYS:
            raise ValueError(f"{path}: 'axes' column {name!r} clashes with a reply field")
        if values is None:
            axes[name] = None
        elif (
            isinstance(values, list)
            and values
            and all(isinstance(v, str) and v.strip() for v in values)
        ):
            axes[name] = tuple(values)
        else:
            raise ValueError(
                f"{path}: axes[{name!r}] must be a non-empty list of text, or null to read the "
                "database's live options"
            )
    if len({name.lower() for name in axes}) != len(axes):
        raise ValueError(f"{path}: 'axes' has two columns that differ only in case")
    return axes


def load_recipes(path=_DEFAULT_RECIPES) -> RecipeConfig:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    target = (data.get("target") or "").strip()
    if not target:
        raise ValueError(f"{path}: 'target' is required — it names the recipe database")
    families = data.get("families", {})
    tag_axes = data.get("tag_axes", {})
    if not isinstance(families, dict) or not isinstance(tag_axes, dict):
        raise ValueError(f"{path}: 'families' and 'tag_axes' must both be objects")
    aliases = data.get("ingredient_aliases", {})
    if not isinstance(aliases, dict):
        raise ValueError(f"{path}: 'ingredient_aliases' must be an object")
    ignore = data.get("ingredient_ignore", [])
    if not isinstance(ignore, list):
        raise ValueError(f"{path}: 'ingredient_ignore' must be a list")
    extra = {}
    if "axes" in data:
        extra["axes"] = _load_axes(data["axes"], path)
    if data.get("effort") is not None:
        extra["effort"] = _texts(data, "effort", path)
    if "link_column" in data:
        link = data["link_column"]
        if not isinstance(link, str) or not link.strip():
            raise ValueError(f"{path}: 'link_column' must be the name of a url column")
        extra["link_column"] = link
    return RecipeConfig(
        **extra,
        target=target,
        families=families,
        tag_axes=tag_axes,
        ingredient_aliases=aliases,
        ingredient_ignore=ignore,
    )
