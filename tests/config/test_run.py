import json
import pytest
from insta_save.config import run as runcfg


def _write(tmp_path, data):
    p = tmp_path / "run.json"
    p.write_text(json.dumps(data), encoding="utf-8")
    return p


def test_loads_full_config(tmp_path):
    cfg = runcfg.load_run_config(_write(tmp_path, {
        "mode": "first-time",
        "enrich": {"backend": "cowork", "model": "claude-sonnet", "effort": "medium"},
        "extract": {"transcript": {"model": "base", "vad": True},
                    "ocr": {"mode": "rapidocr"}},
        "batch": {"max_items": 15, "max_char_budget": 80000, "max_image_tokens": 150000},
        "guardrails": {"max_items_per_run": 500, "max_spend_usd": 5.0},
    }))
    assert cfg.mode == "first-time"
    assert cfg.enrich.backend == "cowork"
    assert cfg.extract.transcript_model == "base"
    assert cfg.extract.ocr_mode == "rapidocr"
    assert cfg.max_items == 15
    assert cfg.guardrails_max_spend_usd == 5.0
    assert cfg.image_token_budget == 150000


def test_defaults_when_minimal(tmp_path):
    cfg = runcfg.load_run_config(_write(tmp_path, {}))
    assert cfg.mode == "incremental"
    assert cfg.enrich.backend == "local"
    assert cfg.extract.transcript_model == "base"
    assert cfg.extract.transcript_vad is True
    assert cfg.extract.ocr_mode == "rapidocr"
    assert cfg.max_items is None
    assert cfg.image_token_budget == 120000


@pytest.mark.parametrize("bad", [
    {"mode": "nope"},
    {"enrich": {"backend": "telepathy"}},
    {"extract": {"ocr": {"mode": "magic"}}},
])
def test_invalid_enum_raises(tmp_path, bad):
    with pytest.raises(ValueError):
        runcfg.load_run_config(_write(tmp_path, bad))


def test_deterministic_and_language_defaults(tmp_path):
    cfg = runcfg.load_run_config(_write(tmp_path, {}))
    assert cfg.deterministic_title_mode == "template"
    assert cfg.output_language == "english"


def test_deterministic_title_mode_llm(tmp_path):
    cfg = runcfg.load_run_config(_write(tmp_path, {
        "deterministic": {"title_mode": "llm"}, "output_language": "english"}))
    assert cfg.deterministic_title_mode == "llm"


def test_invalid_title_mode_rejected(tmp_path):
    with pytest.raises(ValueError):
        runcfg.load_run_config(_write(tmp_path, {"deterministic": {"title_mode": "bogus"}}))


def test_api_mode_defaults_to_sync(tmp_path):
    cfg = runcfg.load_run_config(_write(tmp_path, {}))
    assert cfg.enrich.api_mode == "sync"


def test_invalid_api_mode_rejected(tmp_path):
    with pytest.raises(ValueError):
        runcfg.load_run_config(_write(tmp_path, {"enrich": {"api_mode": "telegram"}}))


def test_claude_p_is_a_valid_backend():
    from insta_save.config.run import VALID_BACKENDS
    assert "claude-p" in VALID_BACKENDS


def test_load_run_config_missing_file_has_actionable_message(tmp_path):
    with pytest.raises(FileNotFoundError) as ei:
        runcfg.load_run_config(path=str(tmp_path / "nope.json"))
    assert "isa run" in str(ei.value)


def test_distribute_block_defaults_to_claude_p(tmp_path):
    p = _write(tmp_path, {"mode": "incremental"})
    cfg = runcfg.load_run_config(p)
    assert cfg.distribute.backend == "claude-p"
    assert cfg.distribute.model == "claude-sonnet"


def test_distribute_block_rejects_unknown_backend(tmp_path):
    p = _write(tmp_path, {"mode": "incremental", "knowledge": {"backend": "nope"}})
    with pytest.raises(ValueError):
        runcfg.load_run_config(p)


def test_distribute_refuse_pages_and_widen_tables_default_to_empty(tmp_path):
    cfg = runcfg.load_run_config(_write(tmp_path, {"mode": "incremental"}))
    assert cfg.distribute.refuse_pages == () and cfg.distribute.widen_tables == ()


def test_distribute_reads_refuse_pages_and_widen_tables(tmp_path):
    body = {"knowledge": {"refuse_pages": ["Own Notes"], "widen_tables": ["blk1"]}}
    cfg = runcfg.load_run_config(_write(tmp_path, {"mode": "incremental", **body}))
    assert cfg.distribute.refuse_pages == ("Own Notes",)
    assert cfg.distribute.widen_tables == ("blk1",)


def test_route_section_defaults(tmp_path):
    cfg = runcfg.load_run_config(_write(tmp_path, {"knowledge": {"model": "claude-opus"}}))
    assert cfg.route == runcfg.RouteConfig(model="claude-opus", batch_size=25)


def test_route_section_reads_its_own_values(tmp_path):
    cfg = runcfg.load_run_config(_write(tmp_path, {"route": {"model": "m2", "batch_size": 10}}))
    assert cfg.route == runcfg.RouteConfig(model="m2", batch_size=10)


def test_an_old_route_boundary_check_key_is_ignored_with_a_warning(tmp_path, capsys):
    cfg = runcfg.load_run_config(_write(tmp_path, {
        "route": {"boundary_check": True, "model": "m2"}}))
    assert cfg.route == runcfg.RouteConfig(model="m2", batch_size=25)
    assert not hasattr(cfg.route, "boundary_check")
    err = capsys.readouterr().err
    assert "route.boundary_check" in err and "--boundary-check" in err


def test_run_intel_falls_back_to_distribute(tmp_path):
    cfg = runcfg.load_run_config(_write(tmp_path, {"knowledge": {"model": "claude-opus"}}))
    assert cfg.intel.model == cfg.distribute.model == "claude-opus"


def test_run_intel_reads_its_block(tmp_path):
    cfg = runcfg.load_run_config(_write(tmp_path, {"research": {"model": "claude-haiku"}}))
    assert cfg.intel.model == "claude-haiku"


def test_a_partial_intel_block_inherits_distributes_backend(tmp_path):
    cfg = runcfg.load_run_config(_write(tmp_path, {
        "knowledge": {"backend": "api"}, "research": {"model": "x"}}))
    assert cfg.intel == runcfg.DistributeConfig("api", "x")


def test_a_partial_recipe_block_inherits_distributes_backend(tmp_path):
    cfg = runcfg.load_run_config(_write(tmp_path, {
        "knowledge": {"backend": "api"}, "meals": {"model": "x"}}))
    assert cfg.recipe == runcfg.DistributeConfig("api", "x")


@pytest.mark.parametrize(
    "old,new", [("distribute", "knowledge"), ("recipe", "meals"), ("intel", "research")]
)
def test_an_old_run_block_name_is_refused(tmp_path, old, new):
    with pytest.raises(ValueError, match=f"'{old}' block was renamed '{new}'"):
        runcfg.load_run_config(_write(tmp_path, {old: {"model": "x"}}))


def test_meals_and_research_fall_back_to_the_knowledge_block(tmp_path):
    cfg = runcfg.load_run_config(_write(tmp_path, {"knowledge": {"model": "m"}}))
    assert cfg.recipe.model == "m" and cfg.intel.model == "m"
