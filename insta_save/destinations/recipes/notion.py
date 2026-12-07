"""Notion calls for the Recipes destination: the recipe and grocery databases, ingredient name
matching keys, and the item's recipe relation."""

import re
import unicodedata

from notion_client import Client

from insta_save.adapters.notion import (
    _get_data_source_id,
    _rich_text,
    _select,
    _title,
)
from insta_save.config.env import EnvConfig, validate_notion
from insta_save.destinations.recipes.config import DEFAULT_LINK_COLUMN
from insta_save.destinations.shared import (
    _DISTRIBUTE_WRITE_ERRORS,
    DEFAULT_RECIPES_RELATION,
    relation_name,
    relation_property,
)

INGREDIENTS_RELATION = "Ingredients"

RECIPE_DESCRIPTIONS = {
    "Effort": (
        "How much work the dish is, judged by the recipe step from the method. Edit freely; "
        "your edit is kept."
    ),
    "link": (
        "Link to the post the recipe came from. Written by the recipe step; edit it by hand if "
        "it is wrong."
    ),
    INGREDIENTS_RELATION: (
        "Grocery items this recipe uses. Written by the recipe step by matching ingredient "
        "names; add or remove links by hand."
    ),
    DEFAULT_RECIPES_RELATION: (
        "The recipes made from this save. Written by the recipe step when it adds a row; edit "
        "by hand only to correct a mix-up."
    ),
}


def describe_recipe_column(name: str) -> str:
    """The description for a recipe column; a column from the user's config has no fixed text, so
    it gets one built from its name."""
    return RECIPE_DESCRIPTIONS.get(name) or (
        f"{name} for this recipe, picked by the recipe step from the options listed here. "
        "Edit freely; add options in Notion or in config/meals.json."
    )


def write_misrouted(env: EnvConfig, page_id: str, reason: str | None, version: str) -> None:
    """Item -> Misrouted: dropped as off-topic for its target page. Its tags need fixing,
    so it is deliberately NOT a Failed item and NOT retryable through the pipeline.

    `distribute_notes` is written only for a non-empty reason — a missing reason stays
    unset rather than becoming an empty note."""
    validate_notion(env)
    client = Client(auth=env.notion_token)
    props = {"status": _select("Misrouted"), "distribute_version": _rich_text(version)}
    if reason:
        props["distribute_notes"] = _rich_text(reason)
    try:
        client.pages.update(page_id=page_id, properties=props)
    except _DISTRIBUTE_WRITE_ERRORS as e:
        raise RuntimeError(f"notion: failed to mark {page_id} Misrouted: {e}") from e


# "Salt  + Extra" is the user's "buy extra" note, not part of the item's name — the bare name
# must still be addressable.
_GROCERY_QUALIFIER_RE = re.compile(r"\s*\+.*$")


# Below this length a stem over-matches: "oat" sits inside "oatmeal", "ice" inside "ice cream".
_MIN_STEM_FOR_VARIANT = 4


def _fold_accents(text: str) -> str:
    """Drop combining marks so one spelling matches all of them. Recipe lines write the same
    item as `jalapeno`, `jalapenos`, `jalapeño`, `jalapeños`; enumerating those in the alias
    list is how the fourth gets missed."""
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


def normalise_grocery_name(name: str) -> str:
    """Grocery rows use the same `Family - Item` convention as recipes (`Spices - Rasam Powder`),
    so matching an ingredient line against the bare item needs the prefix gone. Accents are
    folded so a line's spelling does not decide whether it matches."""
    return _fold_accents(name.split(" - ")[-1].strip().lower())


def _plural_variants(key: str) -> set:
    """The other of the singular/plural pair, when the stem is long enough to be safe.
    A grocery row may be named `Onions` while a recipe line says `onion`."""
    if len(key) < _MIN_STEM_FOR_VARIANT:
        return set()
    out = set()
    if key.endswith("ies") and len(key) > 4:
        out.add(key[:-3] + "y")
    elif key.endswith("es") and len(key) > 4:
        # Both strippings are needed and only one is ever real: potatoes -> potato (-2) but
        # olives -> olive (-1). The other is an alias no ingredient line contains, so harmless.
        out.add(key[:-2])
        out.add(key[:-1])
    elif key.endswith("s"):
        out.add(key[:-1])
    elif key.endswith("y"):
        out.add(key[:-1] + "ies")
    elif key.endswith("i"):
        # A name ending in `i` pluralises both ways and neither is predictable from the word:
        # chilli -> chillies, but roti -> rotis. Emitting both costs an unused key, while
        # emitting only `+s` lost every `green chillies` line to a `Green chilli` row.
        out.add(key + "s")
        out.add(key + "es")
    else:
        out.add(key + "s")
    return {v for v in out if len(v) >= _MIN_STEM_FOR_VARIANT}


def grocery_keys(name: str) -> set:
    """Every lookup key a grocery row answers to: its full name, its bare item name, each with
    the `+ extra` qualifier removed, plus the singular/plural counterpart of the bare name."""
    full = _fold_accents(name.strip().lower())
    bare = normalise_grocery_name(name)
    plain_full = _GROCERY_QUALIFIER_RE.sub("", full).strip()
    plain_bare = _GROCERY_QUALIFIER_RE.sub("", bare).strip()
    base = {k for k in (full, plain_full, bare, plain_bare) if k}
    # Vary ONLY the qualifier-free item name: varying the prefixed form or the `+ extra` form
    # just manufactures keys ("spice - salts", "salt + extras") no ingredient line can contain.
    return base | _plural_variants(plain_bare)


def query_recipe_rows(env: EnvConfig, link_column: str = DEFAULT_LINK_COLUMN) -> list:
    """Every row in the recipe DB, for dedupe and family lookup. Names and URLs only — the page
    bodies are never read, because nothing in this stage rewrites one. `link_column` is the url
    column holding the post link."""
    validate_notion(env)
    if not env.notion_recipe_database_id:
        raise RuntimeError("Missing NOTION_RECIPE_DATABASE_ID — set it to the recipe DB")
    client = Client(auth=env.notion_token)
    ds_id = _get_data_source_id(client, env.notion_recipe_database_id)
    rows, cursor = [], None
    while True:
        kwargs = {"page_size": 100}
        if cursor:
            kwargs["start_cursor"] = cursor
        resp = client.data_sources.query(ds_id, **kwargs)
        for page in resp.get("results", []):
            props = page.get("properties", {})
            spans = props.get("Name", {}).get("title", [])
            name = "".join(b.get("plain_text", "") for b in spans).strip()
            row = {
                "page_id": page["id"],
                "name": name,
                "family": name.split(" - ")[0] if " - " in name else None,
                "video_link": props.get(link_column, {}).get("url"),
            }
            rows.append(row)
        if not resp.get("has_more"):
            return rows
        cursor = resp.get("next_cursor")


def query_grocery_rows(env: EnvConfig) -> dict:
    """Lookup name -> grocery page id, keyed on BOTH the full title and the bare item.

    Stripping the `Family - Item` prefix can conflate distinct items: `Garlic`
    and `Pickle - Garlic` both reduce to "garlic", and a garlic pickle is not garlic. So a
    contested bare name is owned by the row whose full title IS that name, and dropped when no
    row claims it outright — the ingredient is then reported as unmatched. A missed link is
    recoverable; a wrong one silently rewrites a shopping list."""
    validate_notion(env)
    if not env.notion_grocery_database_id:
        raise RuntimeError("Missing NOTION_GROCERY_DATABASE_ID — set it to the Grocery DB")
    client = Client(auth=env.notion_token)
    ds_id = _get_data_source_id(client, env.notion_grocery_database_id)
    claims, cursor = {}, None
    while True:
        kwargs = {"page_size": 100}
        if cursor:
            kwargs["start_cursor"] = cursor
        resp = client.data_sources.query(ds_id, **kwargs)
        for page in resp.get("results", []):
            spans = page.get("properties", {}).get("Name", {}).get("title", [])
            raw = "".join(b.get("plain_text", "") for b in spans).strip()
            full = raw.lower()
            if not full:
                continue
            for key in grocery_keys(raw):
                claims.setdefault(key, []).append((page["id"], full))
        if not resp.get("has_more"):
            break
        cursor = resp.get("next_cursor")

    out = {}
    for key, rows in claims.items():
        if len(rows) == 1:
            out[key] = rows[0][0]
            continue
        exact = [pid for pid, full in rows if full == key]
        if len(exact) == 1:
            out[key] = exact[0]
    return out


def set_recipe_relation(env: EnvConfig, page_id: str, recipe_row_id: str) -> bool:
    """Idempotently link an archive item to its recipe row. True when it added the link, False
    when it was already there. Notion mirrors the recipe side."""
    validate_notion(env)
    client = Client(auth=env.notion_token)
    try:
        relation = relation_property(env, env.notion_recipe_database_id, DEFAULT_RECIPES_RELATION)
        props = client.pages.retrieve(page_id=page_id)["properties"]
        current = props.get(relation, {}).get("relation", [])
        if any(r["id"] == recipe_row_id for r in current):
            return False
        linked = current + [{"id": recipe_row_id}]
        client.pages.update(page_id=page_id, properties={relation: {"relation": linked}})
        return True
    except _DISTRIBUTE_WRITE_ERRORS as e:
        raise RuntimeError(f"notion: failed to relate {page_id} -> {recipe_row_id}: {e}") from e


def create_recipe_row(env: EnvConfig, *, title, properties, children) -> str:
    """Create one recipe row with its body in a single call. Notion requires a column_list's
    `column` children inline at creation, so the body cannot be appended afterwards."""
    validate_notion(env)
    client = Client(auth=env.notion_token)
    ds_id = _get_data_source_id(client, env.notion_recipe_database_id)
    props = {"Name": _title(title), **properties}
    parent = {"type": "data_source_id", "data_source_id": ds_id}
    try:
        page = client.pages.create(parent=parent, properties=props, children=children)
        return page["id"]
    except _DISTRIBUTE_WRITE_ERRORS as e:
        raise RuntimeError(f"notion: failed to create recipe row {title!r}: {e}") from e


def _require_recipe_database(env: EnvConfig) -> None:
    validate_notion(env)
    if not env.notion_recipe_database_id:
        raise RuntimeError("Missing NOTION_RECIPE_DATABASE_ID — set it to the recipe DB")


def _recipe_properties(client: Client, env: EnvConfig) -> dict:
    ds_id = _get_data_source_id(client, env.notion_recipe_database_id)
    return client.data_sources.retrieve(data_source_id=ds_id)["properties"]


def select_options(env: EnvConfig, columns) -> dict[str, tuple[str, ...]]:
    """The live option names of each named select or multi-select column, in column order.

    A missing column, one of another type, or one with no options is an error: the stage would
    otherwise ask the model for a vocabulary that is empty or does not exist."""
    _require_recipe_database(env)
    props = _recipe_properties(Client(auth=env.notion_token), env)
    options = {}
    for name in columns:
        prop = props.get(name)
        if prop is None:
            raise RuntimeError(
                f"notion: the recipe database has no {name!r} column — run "
                "`isa run --stage meals --add-columns`, or add it in Notion"
            )
        kind = prop.get("type")
        if kind not in ("select", "multi_select"):
            raise RuntimeError(
                f"notion: the recipe database's {name!r} is a {kind} property, "
                "not a select or multi-select"
            )
        names = tuple(option["name"] for option in prop[kind]["options"])
        if not names:
            raise RuntimeError(
                f"notion: the recipe database's {name!r} column has no options — add some in "
                "Notion, or list the values under 'axes' in config/meals.json"
            )
        options[name] = names
    return options


def _wanted_columns(cfg) -> dict[str, tuple[str, tuple[str, ...] | None]]:
    """Column name -> (type, configured values) for every column the stage writes."""
    wanted = {name: ("multi_select", values) for name, values in cfg.axes.items()}
    if cfg.effort is not None:
        wanted["Effort"] = ("select", cfg.effort)
    wanted[cfg.link_column] = ("url", None)
    return wanted


def plan_setup(env: EnvConfig, cfg) -> dict:
    """What `setup` would add. Reads only.

    `add_columns` maps each missing column to its type, `add_options` each existing column to the
    configured values it lacks, `add_recipes_relation` is True when no archive property points at
    the recipe database, and `add_ingredients` when a grocery database is set and the recipe
    database has no relation to it.

    A same-named property of another type, or a relation pointing elsewhere, is refused: the
    update would convert or repoint it and lose its values."""
    _require_recipe_database(env)
    client = Client(auth=env.notion_token)
    recipes_ds = _get_data_source_id(client, env.notion_recipe_database_id)
    recipes = _recipe_properties(client, env)
    archive = client.data_sources.retrieve(
        data_source_id=_get_data_source_id(client, env.notion_database_id)
    )["properties"]

    add_columns, add_options = {}, {}
    for name, (kind, values) in _wanted_columns(cfg).items():
        prop = recipes.get(name)
        if prop is None:
            add_columns[name] = kind
        elif prop.get("type") != kind:
            raise RuntimeError(
                f"notion: the recipe database's {name!r} is a {prop.get('type')} property, "
                f"not a {kind} — change it in Notion or rename it, then re-run"
            )
        elif values:
            have = {option["name"] for option in prop[kind]["options"]}
            lacking = [value for value in values if value not in have]
            if lacking:
                add_options[name] = lacking

    add_recipes_relation = relation_name(archive, recipes_ds) is None
    taken = archive.get(DEFAULT_RECIPES_RELATION)
    if add_recipes_relation and taken is not None:
        raise RuntimeError(
            f"notion: the archive already has a {taken.get('type')} property named "
            f"{DEFAULT_RECIPES_RELATION!r} that does not point at the recipe database — "
            "rename or remove it in Notion, then re-run"
        )

    add_ingredients = False
    if env.notion_grocery_database_id:
        grocery_ds = _get_data_source_id(client, env.notion_grocery_database_id)
        add_ingredients = relation_name(recipes, grocery_ds) is None
        taken = recipes.get(INGREDIENTS_RELATION)
        if add_ingredients and taken is not None:
            raise RuntimeError(
                f"notion: the recipe database already has a {taken.get('type')} property named "
                f"{INGREDIENTS_RELATION!r} that does not point at the grocery database — "
                "rename or remove it in Notion, then re-run"
            )
    return {
        "add_columns": add_columns,
        "add_options": add_options,
        "add_recipes_relation": add_recipes_relation,
        "add_ingredients": add_ingredients,
    }


def _dual_relation(data_source_id: str) -> dict:
    return {
        "relation": {
            "data_source_id": data_source_id,
            "type": "dual_property",
            "dual_property": {},
        }
    }


def setup(env: EnvConfig, cfg) -> dict:
    """Create what the recipe stage writes and the schema lacks, then report what was added.

    Additive only (planning refuses rather than touch a clashing property); a complete schema
    sends no write. Notion replaces a select's whole option set on update, so a column gaining
    options resends its existing options exactly as read."""
    plan = plan_setup(env, cfg)
    client = Client(auth=env.notion_token)
    recipes_ds = _get_data_source_id(client, env.notion_recipe_database_id)
    wanted = _wanted_columns(cfg)
    properties = {}
    for name, kind in plan["add_columns"].items():
        values = wanted[name][1]
        if kind == "url":
            properties[name] = {"url": {}, "description": RECIPE_DESCRIPTIONS["link"]}
        else:
            options = [{"name": value} for value in values or ()]
            properties[name] = {
                kind: {"options": options},
                "description": describe_recipe_column(name),
            }
    if plan["add_options"]:
        live = _recipe_properties(client, env)
        for name, lacking in plan["add_options"].items():
            kind = wanted[name][0]
            existing = live[name][kind]["options"]
            properties[name] = {kind: {"options": existing + [{"name": v} for v in lacking]}}
    if plan["add_ingredients"]:
        grocery_ds = _get_data_source_id(client, env.notion_grocery_database_id)
        properties[INGREDIENTS_RELATION] = {
            **_dual_relation(grocery_ds),
            "description": RECIPE_DESCRIPTIONS[INGREDIENTS_RELATION],
        }
    try:
        if properties:
            client.data_sources.update(data_source_id=recipes_ds, properties=properties)
        if plan["add_recipes_relation"]:
            client.data_sources.update(
                data_source_id=_get_data_source_id(client, env.notion_database_id),
                properties={
                    DEFAULT_RECIPES_RELATION: {
                        **_dual_relation(recipes_ds),
                        "description": RECIPE_DESCRIPTIONS[DEFAULT_RECIPES_RELATION],
                    }
                },
            )
    except _DISTRIBUTE_WRITE_ERRORS as e:
        raise RuntimeError(f"notion: recipe column add failed: {e}") from e
    return plan
