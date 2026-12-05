import pytest

from insta_save.setup.files import (
    copy_examples,
    ensure_guard_file,
    env_value_is_set,
    fill_env_values,
)


def _write(path, text):
    path.write_text(text, encoding="utf-8", newline="")
    return path


@pytest.mark.parametrize(
    "line",
    ["KEY=value", "KEY = value", "export KEY=value", 'KEY="value"', "  KEY='value'"],
)
def test_set_forms_stay_byte_identical(tmp_path, line):
    env = _write(tmp_path / ".env", f"A=1\n{line}\nB=2\n")
    assert env_value_is_set(env, "KEY")
    assert fill_env_values(env, {"KEY": "new"}) == []
    assert env.read_text() == f"A=1\n{line}\nB=2\n"


@pytest.mark.parametrize("line", ["KEY=", "KEY=   ", 'KEY=""', "KEY=''", "export KEY="])
def test_empty_forms_are_filled_in_place(tmp_path, line):
    env = _write(tmp_path / ".env", f"A=1\n{line}\nB=2\n")
    assert not env_value_is_set(env, "KEY")
    assert fill_env_values(env, {"KEY": "new"}) == ["KEY"]
    assert env.read_text() == "A=1\nKEY=new\nB=2\n"


def test_absent_key_appended(tmp_path):
    env = _write(tmp_path / ".env", "A=1\n")
    assert fill_env_values(env, {"KEY": "new"}) == ["KEY"]
    assert env.read_text() == "A=1\nKEY=new\n"


def test_missing_trailing_newline_is_added_before_append(tmp_path):
    env = _write(tmp_path / ".env", "A=1")
    fill_env_values(env, {"KEY": "new"})
    assert env.read_text() == "A=1\nKEY=new\n"


def test_missing_file_is_created(tmp_path):
    env = tmp_path / ".env"
    assert not env_value_is_set(env, "KEY")
    assert fill_env_values(env, {"KEY": "new"}) == ["KEY"]
    assert env.read_text() == "KEY=new\n"


def test_comments_and_other_lines_kept(tmp_path):
    text = "# KEY=old\n\nA = 1  # note\nKEY=\n# tail\n"
    env = _write(tmp_path / ".env", text)
    fill_env_values(env, {"KEY": "new"})
    assert env.read_text() == text.replace("KEY=\n", "KEY=new\n")


def test_commented_assignment_is_not_set(tmp_path):
    env = _write(tmp_path / ".env", "# KEY=x\n")
    assert not env_value_is_set(env, "KEY")
    assert fill_env_values(env, {"KEY": "new"}) == ["KEY"]
    assert env.read_text() == "# KEY=x\nKEY=new\n"


def test_last_assignment_decides(tmp_path):
    env = _write(tmp_path / ".env", "KEY=\nKEY=kept\n")
    assert env_value_is_set(env, "KEY")
    assert fill_env_values(env, {"KEY": "new"}) == []
    assert env.read_text() == "KEY=\nKEY=kept\n"

    env = _write(tmp_path / ".env2", "KEY=old\nKEY=\n")
    assert fill_env_values(env, {"KEY": "new"}) == ["KEY"]
    assert env.read_text() == "KEY=old\nKEY=new\n"


def test_crlf_lines_keep_their_endings(tmp_path):
    env = _write(tmp_path / ".env", "A=1\r\nKEY=\r\nB=2\r\n")
    fill_env_values(env, {"KEY": "new", "OTHER": "x"})
    assert env.read_bytes() == b"A=1\r\nKEY=new\r\nB=2\r\nOTHER=x\n"


def test_prefix_key_is_not_a_match(tmp_path):
    env = _write(tmp_path / ".env", "KEY_2=v\n")
    assert not env_value_is_set(env, "KEY")


def test_returns_only_keys_written_in_input_order(tmp_path):
    env = _write(tmp_path / ".env", "B=set\n")
    assert fill_env_values(env, {"A": "1", "B": "2", "C": "3"}) == ["A", "C"]
    assert env.read_text() == "B=set\nA=1\nC=3\n"


def test_nothing_to_write_leaves_file_untouched(tmp_path):
    env = _write(tmp_path / ".env", "B=set")
    fill_env_values(env, {"B": "2"})
    assert env.read_text() == "B=set"


def test_copy_examples_copies_only_absent(tmp_path):
    (tmp_path / "run.example.json").write_text('{"a": 1}')
    (tmp_path / "tags.example.json").write_text('{"t": 1}')
    (tmp_path / "tags.json").write_text("mine")
    assert copy_examples(tmp_path, ["run", "tags", "run"]) == ["run"]
    assert (tmp_path / "run.json").read_text() == '{"a": 1}'
    assert (tmp_path / "tags.json").read_text() == "mine"


def test_copy_examples_missing_example_names_it(tmp_path):
    with pytest.raises(FileNotFoundError, match="nope.example.json"):
        copy_examples(tmp_path, ["nope"])


def test_ensure_guard_file_writes_only_when_absent(tmp_path):
    guard = tmp_path / "sub" / "guard.json"
    assert ensure_guard_file(guard) is True
    assert guard.read_text() == "{}\n"
    guard.write_text('{"keep": 1}')
    assert ensure_guard_file(guard) is False
    assert guard.read_text() == '{"keep": 1}'
