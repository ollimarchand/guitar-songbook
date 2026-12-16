# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Convert song sheets saved as Word files (Google Docs: File > Download > .docx)
into the Markdown song format, one file per song in songs/.

    uv run docx2md.py "Some Song.docx" ...     convert these files
    uv run docx2md.py                          convert every .docx next to this script

An existing .md file is never overwritten unless you add --force.
"""
from __future__ import annotations

import argparse
import re
import sys
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

from songbook import is_chord_line, save_song

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"

SECTION_RE = re.compile(
    r"(?:(?:repeat|extra|final|last|first|second|pre|post|outro|intro)[\s-]+)*"
    r"(?:verse|chorus|bridge|intro|outro|interlude|break|solo|pre-?chorus|refrain|coda|instrumental|riff|hook|ending)s?"
    r"\b[\s\d&,+xX().:-]*", re.I)


def is_on(rpr, tag: str) -> bool:
    el = rpr.find(W + tag) if rpr is not None else None
    return el is not None and el.get(W + "val") not in ("0", "false")


def read_docx(path: Path):
    """Return (columns, paragraphs); a paragraph is (style, lines), a line is [(text, italic)]."""
    root = ET.fromstring(zipfile.ZipFile(path).read("word/document.xml"))
    paragraphs = []
    for p in root.iter(W + "p"):
        style = p.find(f"{W}pPr/{W}pStyle")
        lines: list[list[tuple[str, bool]]] = [[]]
        for run in p.iter(W + "r"):
            italic = is_on(run.find(W + "rPr"), "i")
            for child in run:
                if child.tag == W + "t":
                    lines[-1].append((child.text or "", italic))
                elif child.tag == W + "tab":
                    lines[-1].append(("    ", italic))
                elif child.tag in (W + "br", W + "cr"):
                    lines.append([])
        paragraphs.append((style.get(W + "val") if style is not None else "", lines))
    cols = root.find(f".//{W}sectPr/{W}cols")
    return int(cols.get(W + "num", "1")) if cols is not None else 1, paragraphs


def classify(line: list[tuple[str, bool]]) -> tuple:
    raw = "".join(t for t, _ in line).replace(" ", " ").strip()
    text = re.sub(r"\s+", " ", raw)
    if not text:
        return ("blank",)
    if all(italic for t, italic in line if t.strip()):
        return ("note", text)
    bracketed = re.fullmatch(r"\[(.+)\]", text)
    if bracketed and not is_chord_line(bracketed.group(1)):
        return ("head", bracketed.group(1).strip())
    if is_chord_line(text):
        return ("chords", raw)      # keep the spacing between chords as typed
    if SECTION_RE.fullmatch(text):
        return ("head", text)
    return ("lyric", text)


def convert(path: Path) -> tuple[str, str]:
    columns, paragraphs = read_docx(path)
    title, artist, items = path.stem, "", []
    for style, lines in paragraphs:
        text = "".join(t for line in lines for t, _ in line).strip()
        if style == "Title" and text:
            title = text
        elif style == "Subtitle" and text:
            artist = text
        elif not text:
            items.append(("empty",))
        else:
            items += [classify(line) for line in lines] + [("blank",)]

    # A run of empty paragraphs in the middle was a hand-made column break.
    merged: list[tuple] = []
    i = 0
    while i < len(items):
        j = i
        while j < len(items) and items[j][0] == "empty":
            j += 1
        if j == i:
            merged.append(items[i])
            j = i + 1
        else:
            has_before = any(k[0] not in ("blank", "break") for k in merged)
            has_after = any(k[0] not in ("blank", "empty") for k in items[j:])
            merged.append(("break",) if j - i >= 2 and has_before and has_after else ("blank",))
        i = j
    items = merged

    # Chords written above a section name belong below it.
    i = 0
    while i < len(items):
        if items[i][0] == "chords":
            prev = next((k[0] for k in reversed(items[:i]) if k[0] != "blank"), None)
            j = i
            while j < len(items) and items[j][0] == "chords":
                j += 1
            k = j
            while k < len(items) and items[k][0] == "blank":
                k += 1
            if prev not in ("head", "chords") and k < len(items) and items[k][0] == "head":
                items = items[:i] + items[j:k + 1] + items[i:j] + items[k + 1:]
                i = k + 1
                continue
            i = j
            continue
        i += 1

    out: list[str] = []
    after_head = False      # no blank line between a section name and its first lyrics

    def blank() -> None:
        if out and out[-1] != "":
            out.append("")

    for kind, *rest in items:
        if kind == "blank":
            if not after_head:
                blank()
        elif kind == "break":
            blank()
            out += ["---", ""]
            after_head = False
        elif kind == "head":
            blank()
            out.append("## " + rest[0])
            after_head = True
        elif kind == "chords":
            out.append(rest[0])
        elif kind == "note":
            out.append(f"*{rest[0]}*")
        else:
            text = rest[0]
            out.append("\\" + text if text[0] in "#>\\" or re.fullmatch(r"-{3,}", text) else text)
            after_head = False
    while out and out[-1] in ("", "---"):
        out.pop()

    head = ["---", "columns: 1", "---"] if columns == 1 else []
    head += [f"# {title}"] + ([f"*{artist}*"] if artist else []) + [""]
    return title, "\n".join(head + out) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser(description="Convert .docx song sheets to Markdown in songs/.")
    ap.add_argument("files", nargs="*", type=Path)
    ap.add_argument("--force", action="store_true", help="overwrite existing .md files")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    files = args.files or sorted(p for p in Path(__file__).resolve().parent.glob("*.docx")
                                 if not p.name.startswith(("_", "~")))
    for path in files:
        title, text = convert(path)
        save_song(title, text, args.force, path.name)


if __name__ == "__main__":
    main()
