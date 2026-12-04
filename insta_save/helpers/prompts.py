from pathlib import Path


def load_prompt(
    name: str,
    *,
    override_dir: Path = Path("config/prompts"),
    shipped_dir: Path = Path("prompts"),
) -> str:
    override = override_dir / name
    shipped = shipped_dir / name
    if override.is_file():
        return override.read_text(encoding="utf-8")
    if shipped.is_file():
        return shipped.read_text(encoding="utf-8")
    raise FileNotFoundError(f"prompt {name!r} not found at {override} or {shipped}")
