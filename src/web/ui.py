"""Serve one cached document while keeping the browser sources separate."""
from functools import lru_cache
import gzip
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SCRIPTS = ("navigation", "player", "creators", "discussion", "feed", "maintenance")
FILES = (ROOT / "ui.html", ROOT / "assets/styles.css",
         *(ROOT / "assets" / f"{name}.js" for name in SCRIPTS))


def document():
    return _render(tuple(path.stat().st_mtime_ns for path in FILES))


@lru_cache(maxsize=1)
def _render(version):
    template, css, *scripts = (path.read_text(encoding="utf-8") for path in FILES)
    html = template.replace("/* styles */", css).replace("/* application */", "\n".join(scripts))
    raw = html.encode()
    return raw, gzip.compress(raw, compresslevel=9)
