"""Local-file helpers for `isa setup`: `.env` ids, example configs, the guard file."""

import re
import shutil
from pathlib import Path

_ASSIGNMENT = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=(.*?)(\r?\n)?$", re.DOTALL)


def _is_empty(raw_value: str) -> bool:
    return raw_value.strip() in ("", '""', "''")


def _last_assignment(lines: list[str], key: str) -> tuple[int, bool] | None:
    """Index of the last line assigning `key`, and whether that value is empty."""
    found = None
    for index, line in enumerate(lines):
        match = _ASSIGNMENT.match(line)
        if match and match.group(1) == key:
            found = (index, _is_empty(match.group(2)))
    return found


def _read_lines(path: Path) -> list[str]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8", newline="") as handle:
        return handle.read().splitlines(keepends=True)


def env_value_is_set(path: Path, key: str) -> bool:
    found = _last_assignment(_read_lines(path), key)
    return found is not None and not found[1]


def fill_env_values(path: Path, values: dict[str, str]) -> list[str]:
    """Write each key that is absent or empty; never change a set value."""
    lines = _read_lines(path)
    written = []
    for key, value in values.items():
        found = _last_assignment(lines, key)
        if found is not None and not found[1]:
            continue
        if found is None:
            if lines and not lines[-1].endswith(("\n", "\r")):
                lines[-1] += "\n"
            lines.append(f"{key}={value}\n")
        else:
            index = found[0]
            ending = _ASSIGNMENT.match(lines[index]).group(3) or ""
            lines[index] = f"{key}={value}{ending}"
        written.append(key)
    if written:
        with path.open("w", encoding="utf-8", newline="") as handle:
            handle.write("".join(lines))
    return written


def copy_examples(config_dir: Path, names: list[str]) -> list[str]:
    """Copy `<name>.example.json` to `<name>.json` where the live file is absent."""
    copied = []
    for name in dict.fromkeys(names):
        example = config_dir / f"{name}.example.json"
        if not example.exists():
            raise FileNotFoundError(f"missing example config: {example.name}")
        live = config_dir / f"{name}.json"
        if not live.exists():
            shutil.copyfile(example, live)
            copied.append(name)
    return copied


def ensure_guard_file(path: Path) -> bool:
    if path.exists():
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{}\n", encoding="utf-8")
    return True
