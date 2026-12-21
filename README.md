# Guitar song sheets

Each song is a plain text file in `songs/`. One command turns them into PDFs in `pdf/`,
one page per song, laid out in two columns, with the font as large as the page allows.

## Build the PDFs

```powershell
uv run songbook.py
```

Only songs that changed are rebuilt. `pdf/_Songbook.pdf` holds all songs in one file.

While you are writing, let it rebuild every time you save:

```powershell
uv run songbook.py --watch
```

## Writing a song

Copy `songs/_Template.md`, rename it, and edit. Its PDF shows what each piece looks like.

| You type | You get |
| --- | --- |
| `# Back to Black` | the title |
| `*Amy Winehouse*` on the next line | the artist |
| `Key: Gm · Capo: 3` under that | a small info line (optional) |
| `## Verse 1` | a section name |
| `Gm  Cm  Eb  D` or `Am \| C \| G (2x)` | a chord line: any line that holds only chords |
| any other line | a lyric line |
| an empty line | a new stanza |
| `Bm(VII)` | the fret position, small and raised: the Bm shape at the 7th fret |
| `B->E` | B→E with a tight arrow: two chords played quickly one after the other |
| `The [Am]chord sits [C]here` | chords above the words |
| `**friends**` | a bold word in a lyric line; the bold words are repeated at the end (see below) |
| `*picking, let ring*` | a playing note, grey and italic |
| `---` | start the next column here |

### Memory order

Make one key word per verse or chorus bold. At the end of the sheet a "Memory order" list
repeats each section's bold words in song order, as a quick way to learn the sequence of the lyrics.
Sections without bold words are left out.

### Playing symbols

To say how a section or passage is played, define your own short symbols once per song,
in a block under the chord diagrams. They print as a legend with one colour each:

````
```play
M: muted, percussive
P: fingerpicking
S: full strum, loud
```
````

| You type | You get |
| --- | --- |
| `## Verse 2 [M]` | the badge beside the heading: the whole section is played that way |
| `[S]` alone on a line | the lines after it get a coloured bar on the left and the badge on the right |
| `[/]` alone on a line | the bar stops here; without it, it stops at the next heading |

The marker lines take no room on the page. Only symbols from the `play` block count, so
`[Am]` in a lyric line is still a chord. The colours are `.k1` to `.k6` in `theme.css`.

Tabs go between two lines of three backticks. Write ` ```tab wide ` on the first line
to let a long tab run across the full page width.

Chord diagrams go in a block that starts with ` ```chords `, one chord per line,
strings from low E to high E, `x` for a muted string. The diagrams run across the full
page width with the columns starting below them; write ` ```chords narrow ` to keep them
inside one column:

    Am: x02210
    D: 10-12-12-11-10-10

If a lyric line is mistaken for a chord line, start it with `\`.

## Settings for one song

Optional, at the very top of the file:

    ---
    columns: 1
    size: 11
    ---

`version: 1.0.0` is printed small under the artist, next to "Sheet by" and your name.
`date: 2026-12-16` is printed after it. Raise the version and set the date by hand when you change a song: the first number for a new key or arrangement,
the second for added sections or chords, the third for small fixes. The name comes from
`AUTHOR` at the top of `songbook.py`; `author:` in a song overrides it.

`lyrics: 90` prints the lyric lines at 90 % of the sheet's size, leaving chords and section
names as they are. Use it when many lines wrap by just a word. `chords: 85` does the same for
the chord lines. `fill: first` fills the left column to the bottom of the
page before starting the next one; without it the columns are balanced to the same height.

`degrees: yes` prints the function of each chord (I, IV, V ...) small under the chords of every
chord line and under each chord diagram. It is worked out from the `Key:` line; for a capo song add the key of the shapes
you play, e.g. `Key: E · Shapes: D · Capo: 2nd fret`.

`columns` is 1 to 4 (default 2). `size` fixes the font size in points instead of fitting
it to the page; `min` and `max` change the range the fitting may use (default 7.5 to 13).

A song that is too long for one page even at the smallest size is reported when you build.

## Files

- `songs/` the songs. Files starting with `_` are built but left out of the songbook.
- `pdf/` the results.
- `theme.css` colours, fonts and spacing.
- `songbook.py` the builder. Page size and margins are at the top.
- `docx2md.py` converts a song downloaded from Google Docs as `.docx`:
  `uv run docx2md.py "My Song.docx"`. It never overwrites an existing song.
- `chordsheet2md.py` converts a sheet from a tab website, where the chords are printed above
  every lyric line. Repeating chord lines are written once per section and again only where
  the chords change. Copy the sheet, then run
  `uv run chordsheet2md.py --clipboard --title "My Song" --artist "Someone"`,
  or save it as a text file and give that file's name instead of `--clipboard`.
- `originals/` the Word files and pasted sheets the songs were converted from.
- `build/` working files, safe to delete.
