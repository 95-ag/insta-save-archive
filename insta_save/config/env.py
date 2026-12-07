"""Secrets + machine-specific runtime knobs from environment / .env.

run.json carries run *behavior* (mode, backend, ocr.mode); this carries
*secrets and machine knobs* (Notion creds, tmp dir, delays, display strategy,
extract version). Notion creds are loaded but validated lazily via validate_notion()."""

import os
from dataclasses import dataclass

from dotenv import load_dotenv

from insta_save.config.renamed import refuse_renamed_env

load_dotenv()

VALID_DISPLAY_MODES = {"auto", "native", "wsl-vcxsrv", "none"}


@dataclass(frozen=True)
class EnvConfig:
    notion_token: str
    notion_database_id: str
    tmp_dir: str
    extract_version: str
    enrich_version: str
    notion_write_delay: float
    extract_delay_min: float
    extract_delay_max: float
    display_mode: str
    cookies_file: str
    ig_username: str = ""
    anthropic_api_key: str = ""
    notion_knowledge_database_id: str = ""
    notion_recipe_database_id: str = ""
    notion_grocery_database_id: str = ""
    recipe_version: str = "v1.0-recipe"
    notion_intel_database_id: str = ""
    intel_version: str = "v1.3-intel"
    distribute_version: str = "v3.0-distribute"
    data_dir: str = "data"
    kb_user_blocks: str = "data/kb-user-blocks.json"


def _env_float(key: str, default: float) -> float:
    raw = os.getenv(key, str(default)).strip()
    try:
        return float(raw)
    except ValueError as e:
        raise ValueError(f"env: {key} must be a float, got {raw!r}") from e


def load_env() -> EnvConfig:
    refuse_renamed_env(os.environ)
    display_mode = os.getenv("DISPLAY_MODE", "auto").strip()
    if display_mode not in VALID_DISPLAY_MODES:
        raise ValueError(
            f"env: invalid DISPLAY_MODE {display_mode!r}; expected one of {sorted(VALID_DISPLAY_MODES)}"
        )
    extract_delay_min = _env_float("EXTRACT_DELAY_MIN", 3.0)
    extract_delay_max = _env_float("EXTRACT_DELAY_MAX", 7.0)
    if extract_delay_min > extract_delay_max:
        raise ValueError(
            f"env: EXTRACT_DELAY_MIN ({extract_delay_min}) must not exceed "
            f"EXTRACT_DELAY_MAX ({extract_delay_max})"
        )
    return EnvConfig(
        notion_token=os.getenv("NOTION_TOKEN", "").strip(),
        notion_database_id=os.getenv("NOTION_DATABASE_ID", "").strip(),
        tmp_dir=os.getenv("TMP_DIR", "tmp").strip(),
        extract_version=os.getenv("EXTRACT_VERSION", "v2.0-base-tuned").strip(),
        enrich_version=os.getenv("ENRICH_VERSION", "v2.1-enrich").strip(),
        notion_write_delay=_env_float("NOTION_WRITE_DELAY", 0.4),
        extract_delay_min=extract_delay_min,
        extract_delay_max=extract_delay_max,
        display_mode=display_mode,
        cookies_file=os.getenv("COOKIES_FILE", "session_cookies.json").strip(),
        ig_username=os.getenv("IG_USERNAME", "").strip(),
        anthropic_api_key=os.getenv("ANTHROPIC_API_KEY", "").strip(),
        notion_knowledge_database_id=os.getenv("NOTION_KNOWLEDGE_DATABASE_ID", "").strip(),
        notion_recipe_database_id=os.getenv("NOTION_RECIPE_DATABASE_ID", "").strip(),
        notion_grocery_database_id=os.getenv("NOTION_GROCERY_DATABASE_ID", "").strip(),
        recipe_version=os.getenv("MEALS_VERSION", "v1.0-recipe").strip(),
        notion_intel_database_id=os.getenv("NOTION_RESEARCH_DATABASE_ID", "").strip(),
        intel_version=os.getenv("RESEARCH_VERSION", "v1.3-intel").strip(),
        distribute_version=os.getenv("KNOWLEDGE_VERSION", "v3.0-distribute").strip(),
        data_dir=os.getenv("DATA_DIR", "data").strip(),
        kb_user_blocks=os.getenv("KNOWLEDGE_USER_BLOCKS", "data/kb-user-blocks.json").strip(),
    )


def validate_notion(cfg: EnvConfig) -> None:
    """Raise RuntimeError if Notion credentials are missing. Call at client init, not startup."""
    missing = [k for k, v in [("NOTION_TOKEN", cfg.notion_token),
                               ("NOTION_DATABASE_ID", cfg.notion_database_id)] if not v]
    if missing:
        raise RuntimeError("Missing Notion configuration:\n" + "\n".join(f"  - {k}" for k in missing))
