import pytest

from insta_save.helpers.prompts import load_prompt


def _dirs(tmp_path):
    override, shipped = tmp_path / "override", tmp_path / "shipped"
    override.mkdir()
    shipped.mkdir()
    return override, shipped


def test_override_wins_when_present(tmp_path):
    override, shipped = _dirs(tmp_path)
    (shipped / "p.txt").write_text("shipped", encoding="utf-8")
    (override / "p.txt").write_text("owner é", encoding="utf-8")
    assert load_prompt("p.txt", override_dir=override, shipped_dir=shipped) == "owner é"


def test_shipped_prompt_when_no_override(tmp_path):
    override, shipped = _dirs(tmp_path)
    (shipped / "p.txt").write_text("shipped", encoding="utf-8")
    assert load_prompt("p.txt", override_dir=override, shipped_dir=shipped) == "shipped"


def test_missing_prompt_names_both_paths(tmp_path):
    override, shipped = _dirs(tmp_path)
    with pytest.raises(FileNotFoundError) as err:
        load_prompt("p.txt", override_dir=override, shipped_dir=shipped)
    assert str(override / "p.txt") in str(err.value)
    assert str(shipped / "p.txt") in str(err.value)
