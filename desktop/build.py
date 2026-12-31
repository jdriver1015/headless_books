"""Puts the desktop tab together: python desktop/build.py writes plugin.js, the one file Hermes loads."""
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
WEB = HERE.parent / "books" / "web"


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def build() -> str:
    css = read(WEB / "style.css").replace(":root{", ":scope{").replace("body{", ":scope{")
    # The tab's own width decides the narrow layout, and @scope keeps the styles off the rest of Hermes.
    css = css.replace("@media (max-width:760px)", "@container (max-width:760px)")
    css = "@scope (.headless-books) {\n" + css + read(HERE / "tab.css") + "}\n"
    out = read(HERE / "tab.js")
    for mark, text in (("/* SCREENS */", read(WEB / "ui.js")), ("/* STYLES */ ''", json.dumps(css))):
        assert out.count(mark) == 1
        out = out.replace(mark, text)
    return "// Made by desktop/build.py. Do not edit.\n" + out


if __name__ == "__main__":
    (HERE / "plugin.js").write_text(build(), encoding="utf-8", newline="\n")
