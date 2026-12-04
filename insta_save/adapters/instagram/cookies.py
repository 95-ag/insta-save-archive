"""JSON session cookies → Netscape format (yt-dlp's --cookies requires Netscape)."""

import json
import os
from pathlib import Path


def write_private(path: Path, text: str) -> None:
    """Write `text` owner-only. fchmod narrows a file that already exists at a wider mode,
    which os.open's mode argument alone would leave untouched."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        os.fchmod(f.fileno(), 0o600)
        f.write(text)


def json_cookies_to_netscape(json_path, out_path) -> str:
    src = json.loads(Path(json_path).read_text(encoding="utf-8"))
    lines = ["# Netscape HTTP Cookie File"]
    for c in src:
        if "name" not in c or "value" not in c:
            raise RuntimeError(f"cookies: malformed entry missing name/value in {json_path}")
        domain = c.get("domain", ".instagram.com")
        expires = c.get("expires", 0)
        expires = 0 if expires in (-1, None) else int(expires)
        lines.append("\t".join([
            domain, "TRUE" if domain.startswith(".") else "FALSE",
            c.get("path", "/"), "TRUE" if c.get("secure") else "FALSE",
            str(expires), c["name"], c["value"],
        ]))
    out = Path(out_path)
    write_private(out, "\n".join(lines))
    return str(out)
