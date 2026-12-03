import json
import stat

from insta_save.adapters.instagram import session
from insta_save.adapters.instagram.cookies import json_cookies_to_netscape, write_private


def _mode(path):
    return stat.S_IMODE(path.stat().st_mode)


def test_write_private_creates_owner_only(tmp_path):
    p = tmp_path / "a" / "c.txt"
    write_private(p, "x")
    assert _mode(p) == 0o600 and p.read_text() == "x"


def test_write_private_narrows_existing_file(tmp_path):
    p = tmp_path / "c.txt"
    p.write_text("old")
    p.chmod(0o644)
    write_private(p, "new")
    assert _mode(p) == 0o600 and p.read_text() == "new"


def test_netscape_cookie_file_is_owner_only(tmp_path):
    src = tmp_path / "in.json"
    src.write_text(json.dumps([{"name": "n", "value": "v"}]))
    out = tmp_path / "out" / "cookies.txt"
    json_cookies_to_netscape(src, out)
    assert _mode(out) == 0o600
    assert out.read_text().startswith("# Netscape HTTP Cookie File")


def test_save_cookies_is_owner_only(tmp_path):
    class _Ctx:
        def cookies(self):
            return [{"name": "n", "value": "v"}]

    f = tmp_path / "session_cookies.json"
    f.write_text("[]")
    f.chmod(0o644)
    session._save_cookies(_Ctx(), f)
    assert _mode(f) == 0o600
    assert json.loads(f.read_text()) == [{"name": "n", "value": "v"}]
