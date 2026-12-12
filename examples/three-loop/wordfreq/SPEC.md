# wordfreq — specification

`wordfreq` is a small Python package that counts the words in a text. It is used as a library and from the
command line.

Constraints that hold for every milestone:

- Python 3.10 or later, standard library only.
- The package lives in the folder `wordfreq/` at the root of the workspace: `wordfreq/__init__.py` exports
  the public functions, and `wordfreq/__main__.py` makes `python3 -m wordfreq` run the command line.
- Do not create other top-level files or folders, except an optional `README.md`.

## Milestones

### M1 — Tokenizer

`wordfreq.tokenize(text: str) -> list[str]` splits a text into words, in order of appearance.

- **AC-1.1** Words are lower-cased: `tokenize("Hello World")` returns `["hello", "world"]`.
- **AC-1.2** A word is a maximal run of letters (any alphabet, as `str.isalpha()`) and digits (`str.isdigit()`); every other character separates words: `tokenize("e-mail: x2, 3d!")` returns `["e", "mail", "x2", "3d"]`.
- **AC-1.3** An apostrophe that has a letter immediately before it and a letter immediately after it stays inside the word; any other apostrophe separates words: `tokenize("Don't 'quote' rock'n'roll")` returns `["don't", "quote", "rock'n'roll"]`. Both `'` (U+0027) and `’` (U+2019) are apostrophes, and `’` is returned as `'`.
- **AC-1.4** `tokenize("")`, and any text without letters or digits, return `[]`. `tokenize` never raises for a `str` argument.

### M2 — Counting

- **AC-2.1** `wordfreq.count(text) -> dict[str, int]` maps every word of `tokenize(text)` to its number of occurrences.
- **AC-2.2** `wordfreq.top(text, n) -> list[tuple[str, int]]` returns at most `n` `(word, count)` pairs, sorted by count (highest first) and, for equal counts, by word in alphabetical order. `n <= 0` returns `[]`.
- **AC-2.3** `count` and `top` accept an optional keyword argument `ignore`: an iterable of words that are not counted, compared without regard to case. `count("The cat the", ignore={"THE"})` returns `{"cat": 1}`.

### M3 — Command line

`python3 -m wordfreq [--top N] [--json] [--ignore WORD] FILE`

- **AC-3.1** Reads FILE as UTF-8 and prints the result of `top` for its text, with N = 10 unless `--top N` is given: one line per word, formatted as `word<TAB>count`.
- **AC-3.2** With `--json`, it prints instead a single JSON array of objects `{"word": ..., "count": ...}`, in the same order, and nothing else on standard output.
- **AC-3.3** `--ignore WORD` may be given several times; every word given is ignored as in AC-2.3.
- **AC-3.4** When FILE is `-`, the text is read from standard input.
- **AC-3.5** When FILE cannot be read, it prints `wordfreq: cannot read FILE` (with FILE as given on the command line) to standard error, prints nothing on standard output, and exits with status 2.
