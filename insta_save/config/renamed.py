"""Names that were renamed. An old name is refused, never read as the new one."""

from collections.abc import Mapping
from pathlib import Path

RENAMED_ENV = {
    "NOTION_TOPICS_DATABASE_ID": "NOTION_KNOWLEDGE_DATABASE_ID",
    "DISTRIBUTE_VERSION": "KNOWLEDGE_VERSION",
    "RECIPE_VERSION": "MEALS_VERSION",
    "KB_USER_BLOCKS": "KNOWLEDGE_USER_BLOCKS",
}

RENAMED_CONFIG = {"recipes.json": "meals.json", "intel.json": "research.json"}


def refuse_renamed_env(environ: Mapping[str, str]) -> None:
    for old, new in RENAMED_ENV.items():
        if environ.get(old, "").strip():
            raise ValueError(f"{old} in .env was renamed {new} — rename that line")


def refuse_renamed_config(config_dir: Path) -> None:
    for old, new in RENAMED_CONFIG.items():
        if (config_dir / old).exists():
            raise ValueError(f"config/{old} was renamed config/{new} — rename the file")
