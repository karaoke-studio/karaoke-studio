"""Compile the catalogs that Qt loads itself with Qt Linguist's lrelease.

These are the standalone updater's and the English supplement for SUG. The workbench
reads its own JSON catalogs directly (``krok_helper.localization.load_catalog``).
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path


CATALOG_DIR = Path(__file__).resolve().parents[1] / "krok_helper/assets/i18n"
UPDATER_CATALOG_DIR = Path(__file__).resolve().parents[1] / "krok_helper/updater_app/i18n"


def load_sources(directory: Path = CATALOG_DIR) -> dict[str, dict[str, list[str]]]:
    catalog = {}
    for path in sorted(directory.glob("*.json")):
        for context, entries in json.loads(path.read_text(encoding="utf-8")).items():
            if context in catalog:
                raise ValueError(f"Duplicate catalog context {context!r} in {path}")
            for source, targets in entries.items():
                if not (source and isinstance(targets, list) and len(targets) == 2
                        and all(isinstance(text, str) and text.strip() for text in targets)):
                    raise ValueError(f"Incomplete translation in {context}: {source}")
            catalog[context] = entries
    return catalog


def compile_catalogs(directory: Path, basename: str, lrelease: str) -> None:
    catalog = load_sources(directory)
    with tempfile.TemporaryDirectory() as temporary:
        for index, code in enumerate(("en_US", "ja_JP")):
            ts = ET.Element("TS", version="2.1", language=code, sourcelanguage="zh_CN")
            for name, entries in catalog.items():
                context = ET.SubElement(ts, "context")
                ET.SubElement(context, "name").text = name
                for source, targets in entries.items():
                    message = ET.SubElement(context, "message")
                    ET.SubElement(message, "source").text = source
                    ET.SubElement(message, "translation").text = targets[index]
            source_path = Path(temporary) / f"{basename}.{code}.ts"
            ET.ElementTree(ts).write(source_path, encoding="utf-8", xml_declaration=True)
            subprocess.run([lrelease, str(source_path), "-qm",
                            str(directory / f"{basename}.{code}.qm")], check=True)


def embedded_english_supplement() -> ET.ElementTree:
    """Let the pinned SUG catalog take over entries it now translates."""
    upstream = (CATALOG_DIR.parents[1] / "lyrics_timing/src/strange_uta_game/frontend"
                / "localization/translations/app.en_US.ts")
    exact = {}
    by_source = {}
    for context in ET.parse(upstream).findall("context"):
        for message in context.findall("message"):
            target = message.find("translation")
            if target is None or not target.text or target.get("type") == "unfinished":
                continue
            source = message.findtext("source")
            exact[context.findtext("name"), source] = target.text
            by_source.setdefault(source, set()).add(target.text)

    supplement = ET.parse(CATALOG_DIR / "embedded_sug.en_US.ts")
    for context in supplement.findall("context"):
        for message in context.findall("message"):
            source = message.findtext("source")
            # SUG also finds a translation from another context if it is unique.
            upstream_text = exact.get((context.findtext("name"), source))
            candidates = by_source.get(source, ())
            if not upstream_text and len(candidates) == 1:
                upstream_text = next(iter(candidates))
            # A pinned SUG version shipped a Japanese caption in the English
            # catalog. Retire that correction when upstream changes the text.
            if upstream_text and upstream_text != message.findtext("extra-replaces-translation"):
                context.remove(message)
    return supplement


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lrelease", default=shutil.which("lrelease") or shutil.which("pyside6-lrelease"))
    args = parser.parse_args()
    if not args.lrelease:
        parser.error("Pass the path to the Qt Linguist lrelease executable with --lrelease")
    compile_catalogs(UPDATER_CATALOG_DIR, "updater", args.lrelease)
    with tempfile.TemporaryDirectory() as directory:
        source_path = Path(directory) / "embedded_sug.en_US.ts"
        embedded_english_supplement().write(source_path, encoding="utf-8", xml_declaration=True)
        subprocess.run([args.lrelease, str(source_path), "-qm", str(CATALOG_DIR / "embedded_sug.en_US.qm")],
                       check=True)


if __name__ == "__main__":
    main()
