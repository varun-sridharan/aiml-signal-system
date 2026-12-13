"""The leakage check (Run 13, step 3): a brief must not carry a line from a style source.

A style source (the newsletters in config/style-guide.md's "Sources", and whatever the style skills file in `claude/style-guide-backlog.md`) teaches how to
write, never what to say, and it is someone else's writing. This check fails a brief if any run of N consecutive words (8) of the brief's text, after
normalising, also occurs in a source text. It is a plain n-gram match: no model, no network, no database.

What a source is here: every file passed to `check`; by default `config/style-guide.md` (the repo's copy, which carries paraphrased examples only) and any
`*.md` / `*.txt` file in the git-ignored directory `style-sources/` at the repository root, where a person can drop the real source texts for a local run
(the repository is public, so they are never committed). On Railway only the repo's copy is present; the stronger check is a local one.

A match against the repo's own style guide is a WARNING, not a block: the guide is not a source text (its examples are paraphrased by design) and it is also in the
composer's prompt, so a model may echo one of its example sentences or a week may really have "four releases"; blocking the Friday edition for that, with no repair
path, would be worse than the leak. A match against a real source text (a file in `style-sources/`, or one named with `--source`) is a hard failure.

Evidence never holds the matched words (they may be the source's own): a finding names the source, the brief's field and the length of the match.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
MIN_WORDS = 8
DEFAULT_SOURCES = (REPO / "config" / "style-guide.md",)
LOCAL_DIR = REPO / "style-sources"

_TOKEN = re.compile(r"\[\[(?:hl|#[A-Za-z0-9_-]+|fn:[A-Za-z0-9_-]+)\|([^\]]*)\]\]")
_DASHES = dict.fromkeys(map(ord, "‐‑‒–—―−"), " ")
_QUOTES = {ord(c): "'" for c in "‘’‛′"} | {ord(c): '"' for c in "“”‟″"}
_NOT_WORD = re.compile(r"[^a-z0-9$%'\s]+")


def words(text: str) -> list[str]:
    """The text as lower-case words: slot tokens read as the words they show, markdown and punctuation dropped, curly quotes and dashes made plain."""
    text = _TOKEN.sub(r"\1", text or "").translate(_DASHES).translate(_QUOTES).lower()
    return [w.strip("'") for w in _NOT_WORD.sub(" ", text).split() if w.strip("'")]


def source_files(extra=()) -> list[Path]:
    local = sorted(p for p in LOCAL_DIR.glob("*") if p.suffix in (".md", ".txt")) if LOCAL_DIR.is_dir() else []
    return [p for p in (*DEFAULT_SOURCES, *local, *map(Path, extra)) if p.is_file()]


def strings(value, path="") -> list[tuple[str, str]]:
    """Every (path, text) of the strings in a brief's body, so a finding can say where. Ids, links and the like carry no prose and are skipped."""
    skip = {"id", "itemId", "url", "href", "tier", "to", "from", "date", "label", "tag", "category", "tags"}
    if isinstance(value, str):
        return [(path, value)]
    if isinstance(value, dict):
        return [x for k, v in value.items() if k not in skip for x in strings(v, f"{path}.{k}" if path else str(k))]
    if isinstance(value, list):
        return [x for i, v in enumerate(value) for x in strings(v, f"{path}[{i}]")]
    return []


def _grams(ws: list[str], n: int) -> set:
    return {tuple(ws[i:i + n]) for i in range(len(ws) - n + 1)}


def check(body, sources: dict, n: int = MIN_WORDS) -> list[dict]:
    """The leaks in `body` (a brief's body, or any text) against `sources` ({name: text}): [{source, field, words}], where `words` is the length of the longest
    shared run starting at the first match. Empty means clean."""
    grams = {name: _grams(words(text), n) for name, text in sources.items()}
    out = []
    for path, text in (strings(body) if not isinstance(body, str) else [("text", body)]):
        ws = words(text)
        for name, g in grams.items():
            hits = [i for i in range(len(ws) - n + 1) if tuple(ws[i:i + n]) in g]
            if hits:
                run, i = n, hits[0]
                ref = words(sources[name])
                starts = [j for j in range(len(ref) - n + 1) if tuple(ref[j:j + n]) == tuple(ws[i:i + n])]
                while starts and any(j + run < len(ref) and i + run < len(ws) and ref[j + run] == ws[i + run] for j in starts):
                    starts = [j for j in starts if j + run < len(ref) and i + run < len(ws) and ref[j + run] == ws[i + run]]
                    run += 1
                out.append({"source": name, "field": path, "words": run})
    return out


def load_sources(extra=()) -> dict:
    return {p.name: p.read_text(encoding="utf-8") for p in source_files(extra)}


def _lines(body, sources: dict) -> list[str]:
    return [f"leakage — {f['field']} shares {f['words']} consecutive words with {f['source']}" for f in check(body, sources)]


def gate_failures(body, extra=()) -> list[str]:
    """Hard-gate lines for a brief or a composed edition: one per leak of a real source text, naming the source, field and length, never the words."""
    return _lines(body, {k: v for k, v in load_sources(extra).items() if k not in {p.name for p in DEFAULT_SOURCES}})


def gate_warnings(body) -> list[str]:
    """Warning lines for a match against the repo's own style guide (see the module note)."""
    return _lines(body, {p.name: p.read_text(encoding="utf-8") for p in DEFAULT_SOURCES if p.is_file()})


def main(argv=None) -> int:
    """Read-only: run the check over every published brief and print the result. `python -m agents.leakage [--source FILE ...]`"""
    import argparse
    from . import briefs, budget
    ap = argparse.ArgumentParser(description=main.__doc__)
    ap.add_argument("--source", action="append", default=[], help="a further style source file to check against")
    args = ap.parse_args(argv)
    sources = load_sources(args.source)
    print(f"sources: {', '.join(sources) or 'none'}; match length: {MIN_WORDS} consecutive words")
    dirty = 0
    with budget.connect() as conn:
        for (brief_id,) in conn.execute("SELECT id FROM briefs ORDER BY published_at").fetchall():
            row = briefs.get(conn, brief_id)
            if row is None:                    # a withdrawn week is not an edition
                continue
            body = row[1] if isinstance(row[1], dict) else json.loads(row[1])
            found = check(body, sources)
            dirty += bool(found)
            print(f"{brief_id}: {'CLEAN' if not found else str(len(found)) + ' leak(s): ' + '; '.join(f['field'] + ' (' + str(f['words']) + ' words, ' + f['source'] + ')' for f in found)}")
    return 1 if dirty else 0


if __name__ == "__main__":
    sys.exit(main())
