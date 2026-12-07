import pytest
from insta_save.config import env as envcfg
from insta_save.config.renamed import RENAMED_ENV


def _set(monkeypatch, **kw):
    for k in ["NOTION_TOKEN", "NOTION_DATABASE_ID", "TMP_DIR", "EXTRACT_VERSION",
              "ENRICH_VERSION", "NOTION_WRITE_DELAY", "EXTRACT_DELAY_MIN", "EXTRACT_DELAY_MAX",
              "DISPLAY_MODE", "COOKIES_FILE", "NOTION_KNOWLEDGE_DATABASE_ID", "KNOWLEDGE_VERSION",
              "NOTION_RECIPE_DATABASE_ID", "NOTION_GROCERY_DATABASE_ID", "MEALS_VERSION",
              "DATA_DIR", "NOTION_RESEARCH_DATABASE_ID", "RESEARCH_VERSION"]:
        monkeypatch.delenv(k, raising=False)
    for k in RENAMED_ENV:
        monkeypatch.delenv(k, raising=False)
    for k, v in kw.items():
        monkeypatch.setenv(k, v)


def test_defaults(monkeypatch):
    _set(monkeypatch)
    cfg = envcfg.load_env()
    assert cfg.tmp_dir == "tmp"
    assert cfg.extract_version == "v2.0-base-tuned"
    assert cfg.notion_write_delay == 0.4
    assert cfg.extract_delay_min == 3.0 and cfg.extract_delay_max == 7.0
    assert cfg.display_mode == "auto"
    assert cfg.cookies_file == "session_cookies.json"


def test_overrides(monkeypatch):
    _set(monkeypatch, NOTION_TOKEN="t", NOTION_DATABASE_ID="d",
         EXTRACT_VERSION="v2.1", DISPLAY_MODE="native", NOTION_WRITE_DELAY="1.0")
    cfg = envcfg.load_env()
    assert cfg.notion_token == "t" and cfg.notion_database_id == "d"
    assert cfg.extract_version == "v2.1" and cfg.display_mode == "native"
    assert cfg.notion_write_delay == 1.0


def test_invalid_display_mode(monkeypatch):
    _set(monkeypatch, DISPLAY_MODE="hologram")
    with pytest.raises(ValueError):
        envcfg.load_env()


def test_validate_notion_raises_when_missing(monkeypatch):
    _set(monkeypatch)
    cfg = envcfg.load_env()
    with pytest.raises(RuntimeError):
        envcfg.validate_notion(cfg)


def test_invalid_float_raises(monkeypatch):
    _set(monkeypatch, NOTION_WRITE_DELAY="abc")
    with pytest.raises(ValueError):
        envcfg.load_env()


def test_delay_min_exceeding_max_raises(monkeypatch):
    _set(monkeypatch, EXTRACT_DELAY_MIN="9.0", EXTRACT_DELAY_MAX="2.0")
    with pytest.raises(ValueError):
        envcfg.load_env()


def test_enrich_version_default(monkeypatch):
    _set(monkeypatch)
    cfg = envcfg.load_env()
    assert cfg.enrich_version == "v2.1-enrich"


def test_enrich_version_override(monkeypatch):
    _set(monkeypatch, ENRICH_VERSION="v9.9-custom")
    cfg = envcfg.load_env()
    assert cfg.enrich_version == "v9.9-custom"


def test_load_env_reads_knowledge_database_id(monkeypatch):
    _set(monkeypatch, NOTION_KNOWLEDGE_DATABASE_ID="kdb-123")
    assert envcfg.load_env().notion_knowledge_database_id == "kdb-123"


def test_load_env_distribute_version_defaults(monkeypatch):
    _set(monkeypatch)
    assert envcfg.load_env().distribute_version == "v3.0-distribute"


def test_env_carries_the_recipe_and_grocery_database_ids(monkeypatch):
    _set(monkeypatch, NOTION_RECIPE_DATABASE_ID="r", NOTION_GROCERY_DATABASE_ID="g")
    cfg = envcfg.load_env()
    assert cfg.notion_recipe_database_id == "r"
    assert cfg.notion_grocery_database_id == "g"
    assert cfg.recipe_version == "v1.0-recipe"


def test_env_recipe_ids_default_to_empty(monkeypatch):
    """Absent means the recipe stage is unavailable, not that it writes somewhere wrong."""
    _set(monkeypatch)
    cfg = envcfg.load_env()
    assert cfg.notion_recipe_database_id == ""
    assert cfg.notion_grocery_database_id == ""


def test_data_dir_defaults_to_data(monkeypatch):
    _set(monkeypatch)
    assert envcfg.load_env().data_dir == "data"


def test_data_dir_reads_env(monkeypatch):
    _set(monkeypatch, DATA_DIR="/x/d")
    assert envcfg.load_env().data_dir == "/x/d"


def test_data_dir_independent_of_tmp_dir(monkeypatch):
    _set(monkeypatch, TMP_DIR="/t")
    cfg = envcfg.load_env()
    assert cfg.tmp_dir == "/t" and cfg.data_dir == "data"


def test_kb_user_blocks_defaults_and_reads_env(monkeypatch):
    _set(monkeypatch)
    monkeypatch.delenv("KNOWLEDGE_USER_BLOCKS", raising=False)
    assert envcfg.load_env().kb_user_blocks == "data/kb-user-blocks.json"
    monkeypatch.setenv("KNOWLEDGE_USER_BLOCKS", "/x/g.json")
    assert envcfg.load_env().kb_user_blocks == "/x/g.json"


def test_env_carries_the_intel_database_id(monkeypatch):
    _set(monkeypatch, NOTION_RESEARCH_DATABASE_ID="abc")
    assert envcfg.load_env().notion_intel_database_id == "abc"


def test_env_intel_defaults(monkeypatch):
    _set(monkeypatch)
    cfg = envcfg.load_env()
    assert cfg.notion_intel_database_id == ""
    assert cfg.intel_version == "v1.3-intel"


def test_an_old_env_key_is_refused_naming_its_replacement(monkeypatch):
    _set(monkeypatch, DISTRIBUTE_VERSION="v9")
    with pytest.raises(ValueError, match="KNOWLEDGE_VERSION"):
        envcfg.load_env()
