# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Song sheets: Markdown in songs/ -> one-page PDFs in pdf/.

    uv run songbook.py              build every song that changed, plus pdf/_Songbook.pdf
    uv run songbook.py --watch      keep running and rebuild whenever a song is saved
    uv run songbook.py --force      rebuild everything

Each song is laid out in columns and its font size is chosen so that the song
fills exactly one page. The format is described in README.md.
"""
from __future__ import annotations

import argparse
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SONGS, OUT, BUILD, THEME = ROOT / "songs", ROOT / "pdf", ROOT / "build", ROOT / "theme.css"
BOOK = "_Songbook"

PAGE_W, PAGE_H = 210, 297        # paper size in mm (A4)
MARGIN_V, MARGIN_H = 11, 12      # page margins in mm
BLEED = 4
FONT_MIN, FONT_MAX = 7.5, 13.0   # range the auto-fit may choose from, in pt
AUTHOR = "Oliver Marchand"       # printed small on every sheet; "author:" in a song overrides it


# ---------------------------------------------------------------- chords

CHORD_RE = re.compile(
    r"[A-G][#b♯♭]?"
    r"(?:maj|min|dim|aug|sus|add|m|M|\+|°|ø|[#b♯♭]?\d{1,2})*"
    r"(?:/[A-G][#b♯♭]?)?"
    r"\*{0,2}"                      # tab sites mark a stop or accent as B7*
)
NO_CHORD_RE = re.compile(r"N\.?C\.?", re.I)
FILLER_RE = re.compile(r"\d+x|x\d+|repeat|rpt|%|-+|–|—|→|->|…|\.{3}|/+|\+", re.I)
SEPARATORS = r"\s|,()\[\]:"
TOKEN_RE = re.compile(rf"\s+|->|→|(?:(?!->)[^{SEPARATORS}→])+|.")
POSITION_RE = re.compile(r"\(([IVX]+)\)")      # fret position right after a chord: Bm(VII)


SEMITONE = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
DEGREES = ["I", "♭II", "II", "♭III", "III", "IV", "♭V", "V", "♭VI", "VI", "♭VII", "VII"]
ROOT_RE = re.compile(r"([A-G])([#b♯♭]?)(.*)")


def pitch(letter: str, accidental: str) -> int:
    return (SEMITONE[letter] + {"#": 1, "♯": 1, "b": -1, "♭": -1}.get(accidental, 0)) % 12


def key_root(key: str) -> int | None:
    """The tonic of "Bm", "F# minor" or "Eb" as a pitch number; None if it is not a key."""
    m = ROOT_RE.match(key.strip())
    return pitch(m.group(1), m.group(2)) if m else None


def degree(chord: str, tonic: int) -> str:
    """The function of a chord in a key: Bm7 in B minor is i, A7 is ♭VII, E7 in A is V.

    Degrees count from the tonic of the key, major or minor alike. Minor and diminished chords
    are written in lower case, diminished ones with °; sevenths and other extensions are left
    out, as the chord name above already shows them."""
    m = ROOT_RE.fullmatch(chord.rstrip("*").split("/")[0])
    if not m or not CHORD_RE.fullmatch(chord):
        return ""
    rest = m.group(3)
    numeral = DEGREES[(pitch(m.group(1), m.group(2)) - tonic) % 12]
    if re.match(r"dim|°", rest):
        return numeral.lower() + "°"
    if re.match(r"ø|m7b5|m7♭5|min7b5", rest):
        return numeral.lower() + "ø"
    return numeral.lower() if re.match(r"m(?!aj)|min", rest) else numeral


def is_chord(token: str) -> bool:
    token = re.sub(r"\([IVX]+\)$", "", token)
    return bool(CHORD_RE.fullmatch(token) or NO_CHORD_RE.fullmatch(token))


def is_split(token: str) -> bool:
    """Chords joined by underscores, e.g. B_E: the same as B->E, played quickly one after the other."""
    parts = token.split("_")
    return len(parts) > 1 and all(CHORD_RE.fullmatch(part) for part in parts)


def is_chord_line(line: str) -> bool:
    """True for a line made only of chords, bar lines and repeat marks.

    Remarks in parentheses may say anything, e.g. "Am | F | C (repeat and fade)".
    """
    def only_chords(s: str) -> bool:
        tokens = [t for t in TOKEN_RE.findall(s) if not re.fullmatch(f"[{SEPARATORS}]+", t)]
        chord = lambda t: is_chord(t) or is_split(t)
        return any(chord(t) for t in tokens) and all(chord(t) or FILLER_RE.fullmatch(t) for t in tokens)

    return only_chords(line) or only_chords(re.sub(r"\([^()]*\)", " ", line))


def save_song(title: str, text: str, force: bool = False, source: str = "") -> None:
    """Write a converted song to songs/<title>.md, keeping an existing file unless forced."""
    name = re.sub(r'[<>:"/\\|?*]', "", title.replace("’", "'")).strip() or "Untitled"
    target = SONGS / f"{name}.md"
    SONGS.mkdir(exist_ok=True)
    if target.exists() and not force:
        print(f"  skipped  songs/{target.name}  (already exists; use --force to overwrite)")
        return
    target.write_text(text, encoding="utf-8")
    print(f"  wrote    songs/{target.name}" + (f"   <-  {source}" if source else ""))


# ---------------------------------------------------------------- parsing


@dataclass
class Song:
    title: str = "Untitled"
    artist: str = ""
    author: str = AUTHOR
    version: str = ""
    date: str = ""
    chords: float = 100.0              # chord-line size in percent of the sheet's font size
    lyrics: float = 100.0              # lyric size in percent of the sheet's font size
    meta: list[str] = field(default_factory=list)
    columns: int = 2
    degrees: bool = False              # print I, IV, V ... under the chords of chord lines
    fill: str = "balance"              # "first": fill the left column before starting the next
    size: float | None = None          # fixed font size; None = fit to the page
    min: float = FONT_MIN
    max: float = FONT_MAX
    play: dict[str, int] = field(default_factory=dict)   # playing symbols from the ```play block, in order
    blocks: list[tuple] = field(default_factory=list)


PLAY_BLOCKS = (["play"], ["playing"], ["legend"], ["dynamics"])
PLAY_RE = re.compile(r"([^\[\]\s:]{1,6})\s*:\s*(\S.*)")     # "M: muted, percussive"
ITALIC_LINE_RE = re.compile(r"\*(?!\*)(.+?)(?<!\*)\*|_(.+)_")
META_RE = re.compile(r"[^\W\d_][\w ./-]{0,20}:\s*\S")


def parse_frets(spec: str) -> list[int | None] | None:
    parts = re.split(r"[-\s,]+", spec.strip()) if re.search(r"[-\s,]", spec.strip()) else list(spec.strip())
    if len(parts) != 6 or not all(re.fullmatch(r"[xX]|\d+", p) for p in parts):
        return None
    return [None if p in "xX" else int(p) for p in parts]


def parse(text: str) -> Song:
    song = Song()
    lines = text.lstrip("﻿").splitlines()

    if lines and lines[0].strip() == "---":        # optional settings block
        end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
        if end:
            for line in lines[1:end]:
                key, _, value = line.partition(":")
                key, value = key.strip().lower(), value.strip()
                if key in ("title", "artist", "author", "version", "date") and value:
                    setattr(song, key, value)
                elif key == "degrees":
                    song.degrees = value.lower() in ("yes", "on", "true", "1")
                elif key == "fill":
                    song.fill = "first" if value.lower() in ("first", "left", "auto") else "balance"
                elif key == "columns" and value.isdigit():
                    song.columns = max(1, min(4, int(value)))
                elif key in ("size", "min", "max", "lyrics", "chords"):
                    try:
                        setattr(song, key, float(value))
                    except ValueError:
                        pass
            lines = lines[end + 1:]

    # Playing symbols such as M, P, S are defined once, in a ```play block, and looked up before
    # anything else so that [M] works wherever the block stands.
    fence = False
    for line in lines:
        s = line.strip()
        if s.startswith("```"):
            fence = not fence and s[3:].lower().split()[:1] in PLAY_BLOCKS and "play"
        elif fence == "play" and (m := PLAY_RE.fullmatch(s)):
            song.play.setdefault(m.group(1), len(song.play))

    stanza: list[tuple] = []
    in_header = has_title = False
    span = ""           # the playing symbol that applies to the lines being read
    opened = False      # its badge has not been drawn yet

    def flush() -> None:
        nonlocal stanza
        if stanza:
            song.blocks.append(("stanza", stanza))
            stanza = []

    def add(kind: str, text: str) -> None:
        nonlocal opened
        stanza.append((kind, text, span, opened))
        opened = False

    i = 0
    while i < len(lines):
        s = lines[i].strip()
        i += 1
        if in_header and s:                         # lines right under the title
            m = ITALIC_LINE_RE.fullmatch(s)
            if m and not song.artist:
                song.artist = m.group(1) or m.group(2)
                continue
            if META_RE.match(s) and not is_chord_line(s):
                song.meta.append(s)
                continue
            in_header = False
        if s.startswith("```"):
            flush()
            info = s[3:].lower().split()
            body = []
            while i < len(lines) and not lines[i].strip().startswith("```"):
                body.append(lines[i].rstrip())
                i += 1
            i += 1
            if info[:1] in PLAY_BLOCKS:
                rows = [m.groups() for ln in body if (m := PLAY_RE.fullmatch(ln.strip()))]
                song.blocks.append(("legend", rows, "narrow" not in info))
            elif info[:1] in (["chords"], ["chord"]):
                song.blocks.append(("diagrams", [ln.strip() for ln in body if ln.strip()], "narrow" not in info))
            else:
                song.blocks.append(("pre", "\n".join(body), "wide" in info))
        elif not s:
            flush()
        elif re.fullmatch(r"-{3,}|\*{3,}|_{3,}", s):
            flush()
            song.blocks.append(("break",))
        elif m := re.match(r"(#{1,6})\s*(\S.*)", s):
            flush()
            if len(m.group(1)) == 1 and not has_title:      # only the first "# ..." line is the title
                song.title, has_title, in_header = m.group(2).strip(), True, True
            else:
                name, marks = m.group(2).strip(), []
                while (b := re.search(r"\s*\[([^\[\]\s]+)\]$", name)) and b.group(1) in song.play:
                    marks.insert(0, b.group(1))             # "## Verse 2 [M]": badges on the heading
                    name = name[:b.start()]
                span = ""                                   # a span ends with its section
                song.blocks.append(("head", name or m.group(2).strip(), max(2, len(m.group(1))), marks if name else []))
        elif (m := re.fullmatch(r"\[([^\[\]\s]+)\]", s)) and (m.group(1) == "/" or m.group(1) in song.play):
            span = "" if m.group(1) == "/" else m.group(1)  # "[S]" alone: a span starts; "[/]": it ends
            opened = bool(span)
        elif s.startswith(">"):
            add("note", s.lstrip("> "))
        elif s.startswith("\\"):
            add("lyric", s[1:])
        elif is_chord_line(s):
            add("chords", lines[i - 1].rstrip())
        elif m := ITALIC_LINE_RE.fullmatch(s):
            add("note", m.group(1) or m.group(2))
        else:
            add("lyric", s)
    flush()
    recap, name = [], ""
    for block in song.blocks:           # **bold** words in lyrics, collected per section for the recap
        if block[0] == "head":
            name = block[1]
            if block[3:] or name:
                recap.append((name, []))
        elif block[0] == "stanza" and recap:
            for kind, text, *_ in block[1]:
                if kind == "lyric":
                    recap[-1][1].extend(re.findall(r"\*\*(.+?)\*\*", text))
    recap = [(n, w) for n, w in recap if w]
    if recap:
        song.blocks.append(("head", "Memory order", 2, []))
        song.blocks.append(("recap", recap))
    return song


# ---------------------------------------------------------------- HTML


def esc(s: str) -> str:
    return html.escape(s, quote=False)


def fmt(s: str) -> str:
    """Inline Markdown: **bold**, *italic*, _italic_, `code`."""
    s = esc(s)
    s = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", s)
    s = re.sub(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])", r"<i>\1</i>", s)
    s = re.sub(r"(?<!\w)_(?!\s)(.+?)(?<!\s)_(?!\w)", r"<i>\1</i>", s)
    return re.sub(r"`(.+?)`", r"<code>\1</code>", s)


def chord_html(chord: str, position: str = "", tonic: int | None = None) -> str:
    """A chord name; a fret position such as the VII of Bm(VII) is set small and raised.

    With a tonic, the chord's degree in that key is set small underneath."""
    if m := re.fullmatch(r"(.+?)\(([IVX]+)\)", chord):
        chord, position = m.group(1), m.group(2)
    name = f"{esc(chord)}{f'<sup>{position}</sup>' if position else ''}"
    if tonic is not None and (d := degree(chord, tonic)):
        return f'<b class="st">{name}<i>{esc(d)}</i></b>'
    return f"<b>{name}</b>"


ARROW = '<span class="to">→</span>'       # B->E or B_E: straight on to the next chord


def chord_line_html(line: str, tonic: int | None = None) -> str:
    out, i = [], 0
    while i < len(line):
        if line.startswith("||", i):                # double bar line, drawn rather than typed
            out.append('<span class="dbar"></span>')
            i += 2
            continue
        t = TOKEN_RE.match(line, i).group(0)
        i += len(t)
        if is_chord(t):
            position = POSITION_RE.match(line, i)
            if position:
                i = position.end()
            out.append(chord_html(t, position.group(1) if position else "", tonic))
        elif is_split(t):
            out.append(ARROW.join(chord_html(part, tonic=tonic) for part in t.split("_")))
        elif t in ("->", "→"):
            out.append(ARROW)
        elif t.isspace():
            out.append(t)
        elif t not in "[]":
            out.append(f'<span class="x">{esc(t)}</span>')
    return "".join(out)


def lyric_line_html(line: str) -> str:
    """Lyrics, with [Am]-style chords lifted above the syllable they sit on."""
    marks = [m for m in re.finditer(r"\[([^\[\]]+)\]", line) if is_chord(m.group(1))]
    if not marks:
        return fmt(line)
    out, pos, chord = [], 0, None
    for m in [*marks, None]:
        text = line[pos:m.start()] if m else line[pos:]
        if chord is None:
            out.append(fmt(text))
        else:
            word = re.match(r"\S*", text).group(0)
            out.append(f'<span class="seg">{chord_html(chord)}<span>{fmt(word) or "&nbsp;"}</span></span>')
            out.append(fmt(text[len(word):]))
        if m:
            chord, pos = m.group(1), m.end()
    return "".join(out)


def diagram_html(spec: str, tonic: int | None = None) -> str:
    name, _, rest = spec.replace(":", " ", 1).strip().partition(" ")
    frets = parse_frets(rest)
    if frets is None:
        return f"<figure><figcaption>{esc(spec)}</figcaption></figure>"
    played = [f for f in frets if f]
    top = max(played, default=0)
    base = 1 if top <= 4 else min(played)
    rows = max(4, top - base + 1)
    x0, dx, y0, dy = 7, 8, 15, 11
    width, height = x0 + 5 * dx + (22 if base > 1 else 7), y0 + rows * dy + 3
    p = [f'<svg viewBox="0 0 {width} {height}" xmlns="http://www.w3.org/2000/svg" '
         f'fill="none" stroke="currentColor" stroke-width="0.9">']
    for r in range(rows + 1):
        nut = ' stroke-width="2.6"' if r == 0 and base == 1 else ""
        p.append(f'<path d="M{x0} {y0 + r * dy}h{5 * dx}"{nut}/>')
    for s in range(6):
        p.append(f'<path d="M{x0 + s * dx} {y0}v{rows * dy}"/>')
    for s, f in enumerate(frets):
        x = x0 + s * dx
        if f is None:
            p.append(f'<path d="M{x - 2.2} {y0 - 8.2}l4.4 4.4m0 -4.4l-4.4 4.4"/>')
        elif f == 0:
            p.append(f'<circle cx="{x}" cy="{y0 - 6}" r="2.3"/>')
        else:
            p.append(f'<circle cx="{x}" cy="{y0 + (f - base + 0.5) * dy}" r="3.3" fill="currentColor"/>')
    if base > 1:
        p.append(f'<text x="{x0 + 5 * dx + 6}" y="{y0 + dy * 0.5 + 2.8}" font-size="8" '
                 f'fill="currentColor" stroke="none">{base}fr</text>')
    p.append("</svg>")
    below = degree(re.sub(r"\([IVX]+\)$", "", name), tonic) if tonic is not None else ""
    return (f"<figure><figcaption>{chord_html(name)}</figcaption>{''.join(p)}"
            + (f'<i class="deg">{esc(below)}</i>' if below else "") + "</figure>")


def badge_html(symbol: str, play: dict[str, int]) -> str:
    """A playing symbol in its colour; the colours k1 to k6 are set in theme.css."""
    return f'<span class="pb k{play.get(symbol, 0) % 6 + 1}">{esc(symbol)}</span>'


def block_html(block: tuple, play: dict[str, int], tonic: int | None = None) -> str:
    kind = block[0]
    if kind == "stanza":
        render = {"chords": lambda text: chord_line_html(text, tonic), "note": fmt, "lyric": lyric_line_html}
        css = {"chords": "l c", "note": "l n", "lyric": "l"}
        out, current = [], ""
        for k, text, span, opened in block[1]:
            if span != current or opened:               # lines of one span share a bar in the margin
                out.append("</span>" if current else "")
                if span:
                    out.append(f'<span class="sp k{play[span] % 6 + 1}">' + (badge_html(span, play) if opened else ""))
                current = span
            out.append(f'<span class="{css[k]}">{render[k](text)}</span>')
        return '<p class="stanza">' + "".join(out) + ("</span>" if current else "") + "</p>"
    if kind == "recap":
        return '<div class="recap">' + "".join(
            f"<div><span>{esc(n)}</span>{' · '.join(f'<b>{esc(w)}</b>' for w in ws)}</div>" for n, ws in block[1]) + "</div>"
    if kind == "legend":
        return '<div class="legend">' + "".join(
            f"<span>{badge_html(symbol, play)}{fmt(text)}</span>" for symbol, text in block[1]) + "</div>"
    if kind == "pre":
        return f"<pre>{esc(block[1])}</pre>"
    return '<div class="diagrams">' + "".join(diagram_html(s, tonic) for s in block[1]) + "</div>"


def body_html(blocks: list[tuple], play: dict[str, int], tonic: int | None = None) -> str:
    out: list[str] = []
    head = ""          # a heading waiting to be glued to the block after it
    newcol = False     # a column break waiting for the next block

    def unit(inner: str, extra: str = "") -> None:
        nonlocal head, newcol
        out.append(f'<div class="u{" newcol" if newcol else ""}{extra}">{inner}</div>')
        head, newcol = "", False

    for block in blocks:
        if block[0] == "break":
            if head:
                unit(head, " solo")
            newcol = True
        elif block[0] == "head":
            if head:
                unit(head, " solo")
            level = min(block[2], 3)
            head = f"<h{level}>{fmt(block[1])}{''.join(badge_html(x, play) for x in block[3])}</h{level}>"
        else:
            unit(head + block_html(block, play, tonic), " wide" if block[0] in ("pre", "diagrams", "legend") and block[2] else "")
    if head:
        unit(head, " solo")
    return "".join(out)


def sheet_html(song: Song, size: float | None = None, max_pt: float | None = None) -> str:
    tonic = None
    if song.degrees:            # counted from "Shapes: D" (capo songs) if given, else from "Key: Bm"
        info = {k.strip().lower(): v.strip() for m in song.meta for part in m.split("·")
                for k, sep, v in [part.partition(":")] if sep}
        tonic = key_root(info.get("shapes") or info.get("key") or "")
    attrs = f'data-min="{song.min}" data-max="{max_pt or song.max}"'
    if size or song.size:
        attrs += f' data-size="{size or song.size}"'
    head = f"<h1>{fmt(song.title)}</h1>"
    credit = " · ".join(x for x in (f"Sheet by {song.author}" if song.author else "",
                                    f"v{song.version.lstrip('vV')}" if song.version else "", song.date) if x)
    head += ('<div class="by">' + (f'<div class="artist">{fmt(song.artist)}</div>' if song.artist else "")
             + (f'<div class="credit">{esc(credit)}</div>' if credit else "") + "</div>")
    if song.meta:
        head += '<div class="meta">' + " · ".join(fmt(m) for m in song.meta) + "</div>"
    return (f'<article class="sheet{" fillfirst" if song.fill == "first" else ""}" {attrs} style="--cols:{song.columns};--lyrics:{song.lyrics / 100:.3f};--chords:{song.chords / 100:.3f}"><div class="fit">'
            f'<header>{head}</header><div class="cols">{body_html(song.blocks, song.play, tonic)}</div></div></article>')


PAGE_CSS = f"""
/* {BLEED} mm of the side margin belong to the sheet itself: print cuts off whatever reaches into
   the page margin, and the bar of a playing span hangs just left of the text. */
@page {{ size: {PAGE_W}mm {PAGE_H}mm; margin: {MARGIN_V}mm {MARGIN_H - BLEED}mm; }}
.fit {{ padding: 0 {BLEED}mm; }}
@media screen {{
  .sheet {{ width: {PAGE_W}mm; min-height: {PAGE_H}mm; padding: {MARGIN_V}mm {MARGIN_H - BLEED}mm; margin: 6mm auto;
           background: #fff; box-shadow: 0 1px 8px rgba(0,0,0,.3); }}
}}
@media print {{
  body {{ background: none; }}
  .sheet {{ break-after: page; }}
  .sheet:last-of-type {{ break-after: auto; }}
}}
"""

# Picks, for every sheet, the largest font size at which it still fits on one page.
FIT_JS = f"""
(() => {{
  const avail = {PAGE_H - 2 * MARGIN_V} * 96 / 25.4 * 0.985;
  for (const sheet of document.querySelectorAll('.sheet')) {{
    const box = sheet.firstElementChild;
    const cols = sheet.querySelector('.cols'), first = sheet.classList.contains('fillfirst');
    const fits = pt => {{
      sheet.style.fontSize = pt + 'pt';
      if (!first) return box.getBoundingClientRect().height <= avail;
      // "fill: first": the columns get all the height left on the page; text that needs more
      // of it spills into extra columns on the right, which is how a misfit shows.
      const room = avail - (cols.getBoundingClientRect().top - box.getBoundingClientRect().top);
      cols.style.height = Math.max(room, 0) + 'px';
      return room > 0 && cols.scrollWidth <= cols.clientWidth + 1;
    }};
    let size = parseFloat(sheet.dataset.size);
    if (!size) {{
      let lo = +sheet.dataset.min, hi = +sheet.dataset.max;
      if (fits(hi)) size = hi;
      else {{
        while (hi - lo > 0.04) {{ const mid = (lo + hi) / 2; if (fits(mid)) lo = mid; else hi = mid; }}
        size = Math.floor(lo * 10 + 1e-6) / 10;
      }}
    }}
    sheet.dataset.fits = fits(size) ? '1' : '0';
    sheet.dataset.fitted = size;
  }}
}})();
"""


def document_html(title: str, sheets: list[str]) -> str:
    return (f'<!doctype html>\n<html lang="en"><head><meta charset="utf-8"><title>{esc(title)}</title>\n'
            f"<style>{THEME.read_text(encoding='utf-8')}\n{PAGE_CSS}</style></head>\n<body>\n"
            + "\n".join(sheets) + f"\n<script>{FIT_JS}</script></body></html>\n")


# ---------------------------------------------------------------- PDF


def find_browser() -> str:
    candidates = [os.environ.get("SONGBOOK_BROWSER")]
    bases = [os.environ.get(v) for v in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
    for exe in (r"Google\Chrome\Application\chrome.exe", r"Microsoft\Edge\Application\msedge.exe"):
        candidates += [os.path.join(b, exe) for b in bases if b]
    candidates += ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                   "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"]
    candidates += [shutil.which(n) for n in ("google-chrome", "chromium", "chromium-browser", "chrome", "msedge")]
    for c in candidates:
        if c and os.path.isfile(c):
            return c
    sys.exit("No Chrome or Edge found. Set SONGBOOK_BROWSER to the browser's full path.")


def print_pdf(browser: str, html_path: Path, pdf_path: Path) -> tuple[list[dict], int]:
    """Print html_path to pdf_path; return the fit result per sheet and the page count."""
    tmp_pdf = html_path.with_suffix(".pdf")
    tmp_pdf.unlink(missing_ok=True)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile:
        result = subprocess.run(
            [browser, "--headless=new", "--disable-gpu", "--disable-extensions", "--no-first-run",
             "--no-pdf-header-footer", f"--user-data-dir={profile}", "--dump-dom",
             f"--print-to-pdf={tmp_pdf}", html_path.as_uri()],
            capture_output=True, timeout=120)
    if not tmp_pdf.exists():
        raise RuntimeError("the browser produced no PDF: " + result.stderr.decode("utf-8", "replace")[-400:])
    dom = result.stdout.decode("utf-8", "replace")
    sheets = [{"size": float(m.group(2)), "fits": m.group(1) == "1"} for m in re.finditer(
        r'<article[^>]*data-fits="(\d)"[^>]*data-fitted="([\d.]+)"', dom)]
    pages = len(re.findall(rb"/Type\s*/Page(?![s\w])", tmp_pdf.read_bytes()))
    OUT.mkdir(exist_ok=True)
    try:
        os.replace(tmp_pdf, pdf_path)
    except PermissionError:
        raise RuntimeError(f"cannot write {pdf_path.name}: close it in your PDF viewer first") from None
    return sheets, pages


def build_song(browser: str, md: Path) -> dict:
    song = parse(md.read_text(encoding="utf-8"))
    html_path = BUILD / (md.stem + ".html")
    max_pt = song.max
    while True:
        html_path.write_text(document_html(f"{song.title} - {song.artist}", [sheet_html(song, max_pt=max_pt)]),
                             encoding="utf-8")
        sheets, pages = print_pdf(browser, html_path, OUT / (md.stem + ".pdf"))
        fit = sheets[0] if sheets else {"size": 0.0, "fits": False}
        # The print layout can come out a hair taller than the measured one: back off and retry.
        if pages <= 1 or not fit["fits"] or song.size or fit["size"] <= song.min:
            break
        max_pt = max(song.min, round(fit["size"] * 0.97, 1))
    return {"title": song.title, "size": fit["size"], "pages": pages}


def signature(md: Path) -> list[int]:
    return [p.stat().st_mtime_ns for p in (md, THEME, Path(__file__))]


def build(files: list[Path], force: bool = False) -> None:
    browser = find_browser()
    BUILD.mkdir(exist_ok=True)
    cache_file = BUILD / "cache.json"
    try:
        cache = json.loads(cache_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cache = {}

    all_songs = sorted(SONGS.glob("*.md"))
    targets = files or all_songs
    stale = [md for md in targets if force or cache.get(md.stem, {}).get("sig") != signature(md)
             or not (OUT / (md.stem + ".pdf")).exists()]
    if not stale and (OUT / f"{BOOK}.pdf").exists():
        print("Everything is up to date.")
        return

    def one(md: Path):
        try:
            return md, build_song(browser, md), None
        except Exception as exc:  # keep going with the other songs
            return md, None, exc

    with ThreadPoolExecutor(max_workers=4) as pool:
        for md, info, error in pool.map(one, stale):
            if error:
                print(f"  !! {md.stem}: {error}")
                continue
            cache[md.stem] = {**info, "sig": signature(md)}
            note = "" if info["pages"] == 1 else "   <-- does not fit on one page"
            print(f"  {md.stem:<44} {info['size']:>5.1f} pt  {info['pages']} page{'s' * (info['pages'] != 1)}{note}")

    book = [md for md in all_songs if not md.name.startswith("_") and md.stem in cache]
    book.sort(key=lambda md: cache[md.stem]["title"].casefold())
    if book:
        html_path = BUILD / f"{BOOK}.html"
        html_path.write_text(document_html("Songbook", [
            sheet_html(parse(md.read_text(encoding="utf-8")), size=cache[md.stem]["size"]) for md in book]),
            encoding="utf-8")
        try:
            _, pages = print_pdf(browser, html_path, OUT / f"{BOOK}.pdf")
            expected = sum(cache[md.stem]["pages"] for md in book)
            note = "" if pages == expected else f"   <-- expected {expected} pages"
            print(f"  {BOOK + '.pdf':<44} {len(book)} songs, {pages} pages{note}")
        except RuntimeError as exc:
            print(f"  !! {BOOK}: {exc}")
    cache_file.write_text(json.dumps(cache, indent=1), encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser(description="Build one-page PDF song sheets from the Markdown files in songs/.")
    ap.add_argument("files", nargs="*", type=Path, help="songs to build (default: all that changed)")
    ap.add_argument("--force", action="store_true", help="rebuild even if nothing changed")
    ap.add_argument("--watch", action="store_true", help="keep running; rebuild whenever a song is saved")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    files = [f.resolve() for f in args.files]
    if not args.watch:
        build(files, args.force)
        return
    print("Watching songs/ and theme.css - press Ctrl+C to stop.")
    seen = None
    try:
        while True:
            now = [(p.name, p.stat().st_mtime_ns) for p in [*sorted(SONGS.glob("*.md")), THEME]]
            if now != seen:
                build(files, args.force and seen is None)
                seen = now
                print(time.strftime("  %H:%M:%S  waiting for changes..."))
            time.sleep(0.8)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
