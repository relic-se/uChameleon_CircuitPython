# SPDX-FileCopyrightText: Copyright 2026 Cooper Dalrymple (@relic-se)
#
# SPDX-License-Identifier: GPL-3.0-only
"""Makes the WordPress plugin "μChameleon Connect" (dist/uchameleon-connect.zip) from connect/index.html, so that the
Connect page has one copy: what is between the EMBED lines of that page is split into the markup, the style and the
script of the plugin, next to the files of wordpress/uchameleon-connect. It needs nothing but Python.

    python wordpress/build_plugin.py [--version 1.2.3] [--out dist]
"""
import argparse
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parent.parent
PLUGIN = "uchameleon-connect"
EMBED = re.compile(r"<!-- EMBED START -->\n(.*?)<!-- EMBED END -->", re.S)
STYLE = re.compile(r"<style>\n?(.*?)</style>", re.S)
SCRIPT = re.compile(r"<script>\n?(.*?)</script>", re.S)


def split_embed(page: str) -> tuple:
    """Returns the markup, the style and the script that the page has between its EMBED lines."""
    found = EMBED.search(page)
    if not found:
        raise ValueError("connect/index.html has no EMBED START and EMBED END lines")
    embed = found.group(1)
    styles = STYLE.findall(embed)
    scripts = SCRIPT.findall(embed)
    if len(styles) != 1 or len(scripts) != 1:
        raise ValueError("the EMBED lines need one style and one script")
    markup = SCRIPT.sub("", STYLE.sub("", embed)).strip() + "\n"
    return markup, styles[0].strip() + "\n", scripts[0].strip() + "\n"


def git_version() -> str:
    try:
        text = subprocess.run(
            ["git", "describe", "--tags", "--always"], cwd=ROOT, capture_output=True, text=True, check=True
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        text = ""
    return clean_version(text)


def clean_version(text: str) -> str:
    """The version as the header of a plugin wants it: letters, numbers, dots and hyphens."""
    text = re.sub(r"[^0-9A-Za-z.\-]", "-", text.strip().lstrip("v"))
    return text or "0.0.0"


def build(out: Path, version: str) -> Path:
    """Writes out/uchameleon-connect.zip (only the zip, so that a folder of assets can be uploaded as is)."""
    markup, style, script = split_embed((ROOT / "connect" / "index.html").read_text(encoding="utf-8"))
    archive = out / (PLUGIN + ".zip")
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp) / PLUGIN
        folder.mkdir()
        for path in (ROOT / "wordpress" / PLUGIN).iterdir():
            if path.is_file():
                text = path.read_text(encoding="utf-8").replace("@VERSION@", version)
                (folder / path.name).write_text(text, encoding="utf-8", newline="\n")
        (folder / "connect.html").write_text(markup, encoding="utf-8", newline="\n")
        (folder / "connect.css").write_text(style, encoding="utf-8", newline="\n")
        (folder / "connect.js").write_text(script, encoding="utf-8", newline="\n")
        if (ROOT / "LICENSE").exists():
            shutil.copyfile(ROOT / "LICENSE", folder / "LICENSE")
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as z:
            for path in sorted(folder.iterdir()):
                z.write(path, PLUGIN + "/" + path.name)
    return archive


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--version", default=None, help="the version of the plugin (default: from git)")
    parser.add_argument("--out", default="dist", help="the folder to write to (default: dist)")
    args = parser.parse_args()
    version = clean_version(args.version) if args.version else git_version()
    out = Path(args.out)
    if not out.is_absolute():
        out = ROOT / out
    out.mkdir(parents=True, exist_ok=True)
    print("Wrote", build(out, version), "version", version)


if __name__ == "__main__":
    main()
