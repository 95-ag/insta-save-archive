import pytest

from cli import isa
from insta_save.config.renamed import (
    RENAMED_CONFIG,
    RENAMED_ENV,
    refuse_renamed_config,
    refuse_renamed_env,
)


@pytest.mark.parametrize("old,new", list(RENAMED_ENV.items()))
def test_an_old_env_key_with_a_value_is_refused(old, new):
    with pytest.raises(ValueError, match=f"{old} in .env was renamed {new}"):
        refuse_renamed_env({old: "x"})


def test_an_empty_old_env_key_is_ignored():
    refuse_renamed_env({"NOTION_TOPICS_DATABASE_ID": ""})


def test_the_new_env_keys_alone_are_accepted():
    refuse_renamed_env({new: "x" for new in RENAMED_ENV.values()})


@pytest.mark.parametrize("old,new", list(RENAMED_CONFIG.items()))
def test_an_old_config_file_is_refused_even_beside_the_new_one(tmp_path, old, new):
    (tmp_path / old).write_text("{}")
    (tmp_path / new).write_text("{}")
    with pytest.raises(ValueError, match=f"config/{old} was renamed config/{new}"):
        refuse_renamed_config(tmp_path)


def test_new_config_files_alone_are_accepted(tmp_path):
    for new in RENAMED_CONFIG.values():
        (tmp_path / new).write_text("{}")
    refuse_renamed_config(tmp_path)


def test_main_refuses_before_any_command(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "intel.json").write_text("{}")
    with pytest.raises(SystemExit, match="config/intel.json was renamed"):
        isa.main(["status"])


def test_a_mode_run_refuses_an_old_env_key_in_one_line(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "config").mkdir()
    monkeypatch.setenv("NOTION_TOPICS_DATABASE_ID", "x")
    with pytest.raises(SystemExit, match="in .env was renamed NOTION_KNOWLEDGE_DATABASE_ID"):
        isa.main(["run", "--mode", "incremental"])


def test_a_mode_run_refuses_an_old_run_block_in_one_line(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "run.json").write_text('{"distribute": {}}')
    with pytest.raises(SystemExit, match="'distribute' block was renamed 'knowledge'"):
        isa.main(["run", "--mode", "incremental"])


def test_run_refuses_the_old_setup_flag(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit, match="--setup was renamed --add-columns"):
        isa.main(["run", "--stage", "knowledge", "--setup"])
