"""Local-file helpers for `isa build-notion`: `.env` ids, example configs, the guard file."""

import io
import os
import re
import shutil
import tempfile
from pathlib import Path

from dotenv.parser import Binding, parse_stream

_FILL_TARGET = re.compile(
    r"(?P<prefix>\s*(?:export[^\S\r\n]+)?(?:'[^']+'|[^=#\s]+)[^\S\r\n]*=)"
    r"[ \t]*(?:\"\"|'')?(?P<rest>.*)",
    re.DOTALL,
)


def _bindings(text: str) -> list[Binding]:
    return list(parse_stream(io.StringIO(text)))


def _last_binding(bindings: list[Binding], key: str) -> int | None:
    found = None
    for index, binding in enumerate(bindings):
        if binding.key == key:
            found = index
    return found


def _is_set(binding: Binding) -> bool:
    return bool(binding.value)


def _read_text(path: Path) -> str:
    if not path.exists():
        return ""
    with path.open(encoding="utf-8", newline="") as handle:
        return handle.read()


def _write_atomically(path: Path, text: str) -> None:
    path = path.resolve()
    descriptor, temp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
        if path.exists():
            shutil.copymode(path, temp_name)
        else:
            umask = os.umask(0)
            os.umask(umask)
            os.chmod(temp_name, 0o666 & ~umask)
        os.replace(temp_name, path)
    except BaseException:
        Path(temp_name).unlink(missing_ok=True)
        raise


def env_value_is_set(path: Path, key: str) -> bool:
    """Whether `key` has a non-empty value, as python-dotenv reads it (variables not expanded)."""
    bindings = _bindings(_read_text(path))
    index = _last_binding(bindings, key)
    return index is not None and _is_set(bindings[index])


def fill_env_values(path: Path, values: dict[str, str]) -> list[str]:
    """Write each key that is absent or empty; never change a set value."""
    text = _read_text(path)
    bindings = _bindings(text)
    pieces = [binding.original.string for binding in bindings]
    appended = []
    written = []
    for key, value in values.items():
        index = _last_binding(bindings, key)
        if index is not None and _is_set(bindings[index]):
            continue
        target = _FILL_TARGET.match(pieces[index]) if index is not None else None
        if target is None:
            appended.append(f"{key}={value}\n")
        else:
            rest = target.group("rest")
            glue = " " if rest.startswith("#") else ""
            pieces[index] = f"{target.group('prefix')}{value}{glue}{rest}"
        written.append(key)
    if appended:
        body = "".join(pieces)
        if body and not body.endswith(("\n", "\r")):
            body += "\n"
        pieces = [body, *appended]
    if written:
        _write_atomically(path, "".join(pieces))
    return written


def copy_examples(config_dir: Path, names: list[str]) -> list[str]:
    """Copy `<name>.example.json` to `<name>.json` where the live file is absent.

    Every example is checked before any copy, so a missing one changes nothing.
    """
    unique = list(dict.fromkeys(names))
    for name in unique:
        example = config_dir / f"{name}.example.json"
        if not example.exists():
            raise FileNotFoundError(f"missing example config: {example.name}")
    copied = []
    for name in unique:
        live = config_dir / f"{name}.json"
        if not live.exists():
            shutil.copyfile(config_dir / f"{name}.example.json", live)
            copied.append(name)
    return copied


def ensure_guard_file(path: Path) -> bool:
    if path.exists():
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{}\n", encoding="utf-8")
    return True
