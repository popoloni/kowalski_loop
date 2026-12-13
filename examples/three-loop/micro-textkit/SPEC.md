# textkit — specification

`textkit` is a tiny Python package with two text helpers and a command line. It exists to try the three-loop process end to end.

Constraints that hold for every milestone:

- Python 3.10 or later, standard library only.
- The package lives in the folder `textkit/` at the root of the workspace: `textkit/__init__.py` exports the public functions and
  `textkit/__main__.py` makes `python3 -m textkit` run the command line.
- Do not create other top-level files or folders, except an optional `README.md`.

## Milestones

### M1 — Slugs

`textkit.slugify(text: str) -> str` turns a text into a URL slug.

- **AC-1.1** The result is lower-case: `slugify("Hello World")` returns `"hello-world"`.
- **AC-1.2** Every run of characters that are not ASCII letters or digits becomes one hyphen, and leading and trailing hyphens are removed: `slugify("  Rock & Roll!! ")` returns `"rock-roll"`.
- **AC-1.3** Accents are removed before the rule above: the text is normalised with Unicode NFKD and combining marks are dropped, so `slugify("naïve café")` returns `"naive-cafe"`. Any character that is still not an ASCII letter or digit afterwards is a separator, so `slugify("日本語")` returns `""`.
- **AC-1.4** `slugify("")` and any text without letters or digits return `""`. `slugify` never raises for a `str` argument.

### M2 — Wrapping

`textkit.wrap(text: str, width: int) -> list[str]` wraps a text greedily into lines.

- **AC-2.1** The text is split into words on any whitespace. Words are joined with one space and a line takes as many words as fit in `width` characters: `wrap("the quick brown fox", 10)` returns `["the quick", "brown fox"]`.
- **AC-2.2** A word longer than `width` is put alone on its own line and is never split: `wrap("a extraordinarily b", 5)` returns `["a", "extraordinarily", "b"]`.
- **AC-2.3** Newlines and repeated whitespace are ordinary whitespace: `wrap("a\n\nb   c", 3)` returns `["a b", "c"]`.
- **AC-2.4** A text without words returns `[]`. A `width` below 1 raises `ValueError`.

### M3 — Command line

`python3 -m textkit slug TEXT...` and `python3 -m textkit wrap [--width N] FILE`

- **AC-3.1** `slug` joins its arguments with one space, prints `slugify` of the result followed by a newline, and exits with status 0.
- **AC-3.2** `wrap` reads FILE as UTF-8 and prints the lines of `wrap(text, N)`, each followed by a newline; N is 40 unless `--width N` is given. When FILE is `-`, the text is read from standard input.
- **AC-3.3** When FILE cannot be read, `wrap` prints `textkit: cannot read FILE` (FILE as given) to standard error, prints nothing on standard output and exits with status 2. An unknown subcommand also exits with status 2.
