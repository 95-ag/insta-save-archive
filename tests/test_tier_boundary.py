import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TIER_TWO_PREFIXES = ("insta_save.routing", "insta_save.destinations", "cli.destinations")
SHARED = "shared"

ALLOWED_TIER_ONE_IMPORTS = {
    # the sequencer's automatic route step
    ("insta_save.orchestrator.sequence", "insta_save.routing.stage"),
    # the CLI loads the tier-2 handlers lazily, per command
    ("cli.isa", "cli.destinations"),
    # the CLI hands the loaded routes to the sequencer
    ("cli.isa", "insta_save.routing.config"),
}


def _source_files():
    for folder in ("insta_save", "cli"):
        yield from sorted((ROOT / folder).rglob("*.py"))


def _module_name(path):
    parts = path.relative_to(ROOT).with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def _is_module(name):
    base = ROOT.joinpath(*name.split("."))
    return base.with_suffix(".py").is_file() or (base / "__init__.py").is_file()


def _imported_modules(path):
    package = _module_name(path)
    if path.name != "__init__.py":
        package = package.rpartition(".")[0]
    found = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                anchor = package.split(".")[: len(package.split(".")) - (node.level - 1)]
                base = ".".join(anchor + ([node.module] if node.module else []))
            for alias in node.names:
                candidate = f"{base}.{alias.name}"
                found.append(candidate if _is_module(candidate) else base)
    return found


def _is_tier_two(module):
    return any(module == p or module.startswith(p + ".") for p in TIER_TWO_PREFIXES)


def test_tier_one_never_imports_tier_two():
    offenders = []
    for path in _source_files():
        importer = _module_name(path)
        if _is_tier_two(importer):
            continue
        for imported in _imported_modules(path):
            if _is_tier_two(imported) and (importer, imported) not in ALLOWED_TIER_ONE_IMPORTS:
                offenders.append(f"{path.relative_to(ROOT)} imports {imported}")
    assert not offenders, "\n".join(offenders)


def test_destinations_do_not_import_each_other():
    prefix = "insta_save.destinations."
    offenders = []
    for path in sorted((ROOT / "insta_save" / "destinations").rglob("*.py")):
        owner = (
            _module_name(path)[len(prefix) :].split(".")[0]
            if path.name != "__init__.py" or path.parent.name != "destinations"
            else None
        )
        if owner is None:
            continue
        for imported in _imported_modules(path):
            if not imported.startswith(prefix):
                continue
            target = imported[len(prefix) :].split(".")[0]
            if target not in (owner, SHARED):
                offenders.append(f"{path.relative_to(ROOT)} imports {imported}")
    assert not offenders, "\n".join(offenders)


def test_package_root_holds_only_folders():
    loose = sorted(p.name for p in (ROOT / "insta_save").glob("*.py"))
    assert loose == ["__init__.py"], loose
