# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Convert a chord sheet in the style of the tab websites (chords printed above
every lyric line) into the Markdown song format.

    uv run chordsheet2md.py "originals/Some Song.txt" --title "Some Song" --artist "Someone"
    uv run chordsheet2md.py --clipboard --title "Some Song" --artist "Someone"

Repeating chord lines are written once: a chord line stays in force for the lyric
lines below it and appears again only where the chords change or a new section starts.
An existing .md file is never overwritten unless you add --force.
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

from songbook import is_chord_line, save_song

JUNK_RE = re.compile(r"```.*|Page\s+\d+\s*/\s*\d+", re.I)       # code fences, "Page 1/2"
META_RE = re.compile(r"(key|capo|tuning|tempo|bpm|time)\b.*", re.I)
CREDIT_RE = re.compile(r"(title|song|artist|by)\s*:\s*(.+)", re.I)


def clean(text: str) -> list[str]:
    """Drop page markers and code fences, with the blank lines that surround them."""
    lines = [line.rstrip() for line in text.replace("\t", "    ").replace(" ", " ").splitlines()]
    junk = [bool(JUNK_RE.fullmatch(line.strip())) for line in lines]
    changed = True
    while changed:
        changed = False
        for i, line in enumerate(lines):
            beside_junk = (i > 0 and junk[i - 1]) or (i + 1 < len(lines) and junk[i + 1])
            if not junk[i] and not line.strip() and beside_junk:
                junk[i] = changed = True
    return [line for line, is_junk in zip(lines, junk) if not is_junk]


def section_name(line: str) -> str | None:
    m = re.fullmatch(r"\[(.+)\]", line)
    return m.group(1).strip() if m and not is_chord_line(m.group(1)) else None


def convert(text: str, title: str | None, artist: str | None, fallback: str = "Untitled") -> tuple[str, str]:
    lines = [line.strip() for line in clean(text)]

    # First pass: pair every chord line with the lyric line under it.
    entries: list[tuple] = []
    meta: list[str] = []
    in_song = False
    i = 0
    while i < len(lines):
        s = lines[i]
        i += 1
        if not s:
            entries.append(("blank",))
        elif (name := section_name(s)) is not None:
            entries.append(("head", name))
            in_song = True
        elif is_chord_line(s):
            chords = "  ".join(s.split())
            below = lines[i] if i < len(lines) else ""
            if below and not is_chord_line(below) and section_name(below) is None:
                entries.append(("pair", chords, re.sub(r"\s+", " ", below)))
                i += 1
            else:
                entries.append(("chords", chords))
            in_song = True
        elif not in_song and (m := CREDIT_RE.fullmatch(s)):
            if m.group(1).lower() in ("artist", "by"):
                artist = artist or m.group(2).strip()
            else:
                title = title or m.group(2).strip()
        elif not in_song and META_RE.fullmatch(s):
            meta.append(s)
        else:
            entries.append(("lyric", re.sub(r"\s+", " ", s)))
            in_song = True

    # Second pass: write each chord line once, until the chords change.
    out: list[str] = []
    active = None           # the chords in force for the lyric lines that follow

    def blank() -> None:
        if out and out[-1] != "":
            out.append("")

    def lyric(text: str) -> str:
        return "\\" + text if text[0] in "#>\\" or re.fullmatch(r"-{3,}", text) else text

    i = 0
    while i < len(entries):
        kind, *rest = entries[i]
        i += 1
        if kind == "blank":
            blank()
        elif kind == "head":
            blank()
            out.append("## " + rest[0])
            active = None                   # every section shows its chords again
        elif kind == "chords":              # chords on their own: fold repeats into (2x)
            count = 1
            while i < len(entries) and entries[i] == ("chords", rest[0]):
                count += 1
                i += 1
            out.append(rest[0] + (f"  ({count}x)" if count > 1 else ""))
            active = rest[0]
        elif kind == "pair":
            if rest[0] != active:
                out.append(rest[0])
                active = rest[0]
            out.append(lyric(rest[1]))
        else:
            out.append(lyric(rest[0]))
    while out and out[-1] == "":
        out.pop()

    title = title or fallback
    head =[f"# {title}"] + ([f"*{artist}*"] if artist else [])
    head += [" · ".join(meta)] if meta else []
    return title, "\n".join(head + [""] + out) + "\n"


def read_clipboard() -> str:
    if sys.platform == "win32":
        cmd = ["powershell", "-NoProfile", "-Command",
               "[Console]::OutputEncoding = [Text.Encoding]::UTF8; Get-Clipboard -Raw"]
    elif sys.platform == "darwin":
        cmd = ["pbpaste"]
    else:
        cmd = ["xclip", "-selection", "clipboard", "-o"]
    return subprocess.run(cmd, capture_output=True, check=True).stdout.decode("utf-8", "replace")


def main() -> None:
    ap = argparse.ArgumentParser(description="Convert chord-over-lyrics sheets to Markdown in songs/.")
    ap.add_argument("files", nargs="*", type=Path, help="text files holding one chord sheet each")
    ap.add_argument("--clipboard", action="store_true", help="convert the sheet you just copied")
    ap.add_argument("--title", help="song title (default: the file name)")
    ap.add_argument("--artist")
    ap.add_argument("--force", action="store_true", help="overwrite an existing .md file")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if not args.files and not args.clipboard:
        ap.error("give a text file, or --clipboard")
    sources = [(path.name, path.read_text(encoding="utf-8-sig"), path.stem) for path in args.files]
    if args.clipboard:
        sources.append(("clipboard", read_clipboard(), "Untitled"))
    for source, text, fallback in sources:
        title, markdown = convert(text, args.title, args.artist, fallback)
        save_song(title, markdown, args.force, source)


if __name__ == "__main__":
    main()
