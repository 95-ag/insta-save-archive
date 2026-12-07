"""No value private to this machine may appear in a tracked file.

The private values are read from the owner's gitignored config at run time; a failure names only
`<source>#<index> in <path>:<line>`, never the value. A clone without private config skips the
repo-wide scan, and the unit tests of `scan` still run.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from insta_save.config import env as _env  # noqa: F401  (loads .env into os.environ)
from insta_save.config.collections import load_collections
from insta_save.config.renamed import RENAMED_CONFIG, refuse_renamed_env
from insta_save.destinations.biz_research_log.config import load_intel_config
from insta_save.destinations.recipes.config import load_recipes
from insta_save.routing.config import load_routes

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "config"
ALLOW_LIST = CONFIG / "tests" / "leak-allow.txt"
MIN_VALUE_LENGTH = 5
MIN_PROMPT_LINE_LENGTH = 40
PRIVATE_FILES = ("collections", "routes", "meals", "research")
DATABASE_ID_VARS = (
    "NOTION_DATABASE_ID",
    "NOTION_KNOWLEDGE_DATABASE_ID",
    "NOTION_RECIPE_DATABASE_ID",
    "NOTION_GROCERY_DATABASE_ID",
    "NOTION_RESEARCH_DATABASE_ID",
)
# Prompt lines public before the tier split. A later copy of an owner line into prompts/ must not
# exempt itself, so the exemption is read from this fixed commit, not the working tree.
PUBLIC_PROMPT_BASELINE = "fafb04c"


def _listed(label: str, values) -> list[tuple[str, str]]:
    return [(f"{label}#{index}", str(value)) for index, value in enumerate(values)]


def _flat(cells: dict) -> list[str]:
    flat = []
    for value in cells.values():
        flat.extend(value if isinstance(value, list) else [value])
    return flat


def _json_path(name: str) -> Path:
    return CONFIG / f"{name}.json"


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, check=True).stdout.decode(
        "utf-8"
    )


def _shipped_lines() -> set[str]:
    """Lines of the baseline's public prompts: an override line found inside one is not private."""
    names = _git("ls-tree", "--name-only", PUBLIC_PROMPT_BASELINE, "prompts/").split()
    return {
        ln.strip()
        for name in names
        if name.endswith(".txt")
        for ln in _git("show", f"{PUBLIC_PROMPT_BASELINE}:{name}").splitlines()
    }


def _load(label: str, loader, path: Path):
    """A loader error can quote a value; re-raise with the label only."""
    try:
        return loader(path)
    except Exception:
        raise RuntimeError(f"{label}: private config failed to load") from None


def gather_private_values() -> list[tuple[str, str]]:
    """(label, value) pairs from the private config present on this machine."""
    found: list[tuple[str, str]] = []
    if _json_path("collections").exists():
        collections = _load("collections", load_collections, _json_path("collections"))
        found += _listed("collections.groups", collections.groups)
        found += _listed("collections.names", collections.collections)
        found += _listed(
            "collections.ids",
            [
                str(meta[key])
                for meta in collections.collections.values()
                for key in ("slug", "numeric_id")
                if meta.get(key)
            ],
        )
    if _json_path("routes").exists():
        routes = _load("routes", load_routes, _json_path("routes"))
        targets = [t for _tag, t in routes.by_tag]
        for mapping in (routes.by_primary_topic, routes.by_collection, routes.by_group):
            targets += mapping.values()
        found += _listed("routes.targets", targets)
    if _json_path("meals").exists():
        meals = _load("meals", load_recipes, _json_path("meals"))
        found += _listed("meals.target", [meals.target])
        found += _listed("meals.families", meals.families)
    if _json_path("research").exists():
        research = _load("research", load_intel_config, _json_path("research"))
        found += _listed("research.target", [research.target])
        found += _listed("research.business", [research.business or ""])
        found += _listed("research.cells", _flat(research.constant_cells))
        found += _listed("research.derived", [cell.then_value for cell in research.derived_cells])
    shipped = _shipped_lines()
    for prompt in sorted((CONFIG / "prompts").glob("*")) if (CONFIG / "prompts").is_dir() else []:
        lines = [ln.strip() for ln in prompt.read_text(encoding="utf-8").splitlines()]
        found += _listed(
            f"prompts:{prompt.name}",
            [
                ln
                for ln in lines
                if len(ln) >= MIN_PROMPT_LINE_LENGTH and not any(ln in s for s in shipped)
            ],
        )
    found += _listed("env:IG_USERNAME", [os.environ.get("IG_USERNAME", "").strip()])
    found += _listed(
        "env:database ids",
        [os.environ.get(name, "").strip() for name in DATABASE_ID_VARS],
    )
    return found


def _example_texts() -> list[str]:
    return [path.read_text(encoding="utf-8").lower() for path in CONFIG.glob("*.example.json")]


def _allow_list() -> set[str]:
    if not ALLOW_LIST.exists():
        return set()
    lines = (ln.strip() for ln in ALLOW_LIST.read_text(encoding="utf-8").splitlines())
    return {ln.lower() for ln in lines if ln and not ln.startswith("#")}


def usable(values: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Drop values too short to be telling, shown in an example config, or allowed by the user."""
    examples = _example_texts()
    allow = _allow_list()
    return [
        (label, value)
        for label, value in values
        if len(value) >= MIN_VALUE_LENGTH
        and value.lower() not in allow
        and not any(value.lower() in text for text in examples)
    ]


def tracked_paths() -> list[str]:
    out = subprocess.run(
        ["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True
    ).stdout
    return [p for p in out.decode().split("\0") if p]


def scan(paths, values, root: Path = ROOT) -> list[str]:
    """Hits as `<label> in <path>:<line>`; binary files and this file are skipped."""
    self_path = Path(__file__).resolve()
    lowered = [(label, value.lower()) for label, value in values]
    hits = []
    for rel in paths:
        path = root / rel
        if path.resolve() == self_path:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for number, line in enumerate(text.lower().splitlines(), start=1):
            hits += [f"{label} in {rel}:{number}" for label, value in lowered if value in line]
    return hits


def _private_values_or_skip() -> list[tuple[str, str]]:
    try:
        refuse_renamed_env(os.environ)
    except ValueError as exc:
        pytest.fail(str(exc))
    for old in RENAMED_CONFIG:
        if (CONFIG / old).exists():
            pytest.fail(f"config/{old} still has its old name — the private scan would miss it")
    if not any(_json_path(name).exists() for name in PRIVATE_FILES):
        pytest.skip("no private config on this machine")
    return usable(gather_private_values())


def test_no_private_value_appears_in_a_tracked_file():
    paths = tracked_paths()
    assert "README.md" in paths, "git ls-files returned no tracked files"
    hits = scan(paths, _private_values_or_skip())
    if hits:
        pytest.fail(f"{len(hits)} private-value hit(s):\n" + "\n".join(hits))


def test_scan_bites_on_a_gathered_label_without_writing_a_real_value(tmp_path):
    values = _private_values_or_skip()
    assert values, "private config present but no value survived the filters"
    label = values[0][0]
    stand_in = "synthetic-private-stand-in"
    (tmp_path / "planted.txt").write_text(f"a line carrying {stand_in} in the middle\n")
    hits = scan(["planted.txt"], [(label, stand_in)], root=tmp_path)
    assert hits == [f"{label} in planted.txt:1"]


def test_scan_reports_label_path_and_line_but_never_the_value(tmp_path):
    (tmp_path / "a.txt").write_text("clean\nthe SECRET-thing sits here\n")
    hits = scan(["a.txt"], [("fake.source#2", "secret-thing")], root=tmp_path)
    assert hits == ["fake.source#2 in a.txt:2"]
    assert "secret" not in hits[0].lower()


def test_scan_skips_binary_files_and_clean_files(tmp_path):
    (tmp_path / "b.bin").write_bytes(b"\xff\xfe\x00secret-thing")
    (tmp_path / "c.txt").write_text("nothing to see\n")
    assert scan(["b.bin", "c.txt"], [("x#0", "secret-thing")], root=tmp_path) == []


def test_usable_drops_short_example_and_allowed_values(monkeypatch, tmp_path):
    allow = tmp_path / "allow.txt"
    allow.write_text("# header\n\nAllowed Value\n")
    this = sys.modules[__name__]
    monkeypatch.setattr(this, "ALLOW_LIST", allow)
    monkeypatch.setattr(this, "_example_texts", lambda: ['{"a": "example target"}'])
    values = [
        ("s#0", "abcd"),
        ("s#1", "Example Target"),
        ("s#2", "allowed value"),
        ("s#3", "kept value"),
    ]
    assert usable(values) == [("s#3", "kept value")]
