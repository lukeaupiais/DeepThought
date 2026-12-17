"""Code the repository holds more than once: the same run of tokens in two
files.

A change to one copy usually belongs in the others, yet no call, type or
data link joins two copies when each runs on its own (two SQL texts over the
same system tables, two handlers pasted from one another). This reads the
copies from the text itself, the same way in every language: each file is
cut into tokens (words, numbers and single other characters, case folded,
blanks dropped, so a string's contents such as embedded SQL count like
code), fingerprinted by winnowing (Schleimer, Wilkerson and Aiken, 2003: the
smallest hash in every window of ``WINDOW`` consecutive ``GRAM``-token
hashes, so a run of ``GRAM + WINDOW - 1`` shared tokens always shares one),
and two files share code where they share fingerprints. A
fingerprint held by more than ``COMMON`` files marks boilerplate (licence
headers, import blocks) and counts nothing. Two files are tied when one
stretch of shared tokens in each reaches ``LONGEST`` tokens; each file keeps
its ``KEPT`` largest partners.
"""

from __future__ import annotations

import os
import re
import zlib
from array import array
from collections import defaultdict

from deepthought.common.path_patterns import matches_any
from deepthought.common.repo_files import open_repository_file
from deepthought.common.walk import kept_directories
from deepthought.core.source_roles import source_roles

# Files of one family are compared with each other only: code is copied
# within a language, and one family at a time bounds the memory held.
FAMILIES = {
    ".py": "python",
    ".go": "go",
    **dict.fromkeys(
        (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs"), "script"
    ),
}
GRAM = 15
WINDOW = 20
LONGEST = 60
COMMON = 8
KEPT = 10
# The largest shared runs a pair records lines for.
SPANS = 8
BIGGEST = 1_000_000
# Minified or generated text: one line holding most of a file.
_WIDEST_LINE = 2_000

_COMMON = "common"
_TOKEN = re.compile(r"[A-Za-z_][A-Za-z_0-9]*|\d+|[^\sA-Za-z_0-9]")
_MOD = (1 << 61) - 1
_BASE = 1_000_003


def tokens(text):
    """[(token id, line)] of ``text``: words and numbers whole, every
    other visible character alone, case folded."""
    out = []
    for number, line in enumerate(text.splitlines(), 1):
        for token in _TOKEN.findall(line):
            out.append((zlib.crc32(token.lower().encode()), number))
    return out


def fingerprints(ids, gram=GRAM, window=WINDOW):
    """{position: hash} winnowed from the hashes of every ``gram`` tokens
    in a row (``ids``), positions counted in tokens."""
    if len(ids) < gram:
        return {}
    top = pow(_BASE, gram - 1, _MOD)
    h = 0
    for t in ids[:gram]:
        h = (h * _BASE + t) % _MOD
    hashes = [h]
    for i in range(gram, len(ids)):
        h = ((h - ids[i - gram] * top) * _BASE + ids[i]) % _MOD
        hashes.append(h)
    kept = {}
    for start in range(max(len(hashes) - window + 1, 1)):
        part = hashes[start : start + window]
        low = min(part)
        # The rightmost smallest hash, as the paper picks, so a run of
        # equal hashes keeps one fingerprint.
        at = start + len(part) - 1 - part[::-1].index(low)
        kept[at] = low
    return kept


def _source_files(root, include, exclude):
    for directory, dirs, files in os.walk(root):
        dirs[:] = kept_directories(directory, dirs)
        for name in sorted(files):
            if os.path.splitext(name)[1] not in FAMILIES:
                continue
            path = os.path.relpath(os.path.join(directory, name), root)
            path = path.replace(os.sep, "/")
            if not matches_any(path, include) or matches_any(path, exclude):
                continue
            if "test" in source_roles(path):
                continue
            yield path


def _read(root, path):
    try:
        fd = open_repository_file(root, path)
    except OSError:
        return None
    with os.fdopen(fd, "rb") as handle:
        data = handle.read(BIGGEST + 1)
    if len(data) > BIGGEST:
        return None
    text = data.decode("utf-8", errors="replace")
    if any(len(line) > _WIDEST_LINE for line in text.splitlines()):
        return None
    return text


def _runs(matches, gram, window):
    """[start, end, partner start, partner end] token runs the two files
    share, from fingerprint ``matches`` [(position, partner position)]. A
    shared run keeps a fingerprint in every ``window`` hashes, at the same
    offset in both files: matches that close on both sides are one run."""
    runs = []
    for pa, pb in sorted(matches):
        for run in reversed(runs[-4:]):
            if (
                pa <= run[1] + window
                and run[2] - window <= pb <= run[3] + window
                and abs((pa - run[0]) - (pb - run[2])) <= window
            ):
                run[1] = max(run[1], pa + gram)
                run[3] = max(run[3], pb + gram)
                break
        else:
            runs.append([pa, pa + gram, pb, pb + gram])
    return [tuple(r) for r in runs]


def _size(run):
    return min(run[1] - run[0], run[3] - run[2])


def _lines(start, end, token_lines):
    return [token_lines[start], token_lines[min(end, len(token_lines)) - 1]]


def _pairs(root, paths, sized, gram, window, longest, common):
    """Add to ``sized`` {file: [(tokens, partner, spans, partner spans)]}
    for the pairs of ``paths`` sharing code."""
    lines = {}
    where = {}
    for path in paths:
        text = _read(root, path)
        if text is None:
            continue
        toks = tokens(text)
        if len(toks) < longest:
            continue
        lines[path] = array("I", (line for _, line in toks))
        for position, h in fingerprints([t for t, _ in toks], gram, window).items():
            # Most fingerprints are held once: kept bare until a second
            # place holds them.
            place = (path, position)
            held = where.get(h)
            if held is None:
                where[h] = place
            elif isinstance(held, tuple):
                where[h] = [held, place]
            elif held is not _COMMON:
                held.append(place)
                if len(held) > common * 4:
                    where[h] = _COMMON
    pairs = defaultdict(set)
    for places in where.values():
        if places is _COMMON or isinstance(places, tuple):
            continue
        held_by = {path for path, _ in places}
        if len(held_by) < 2 or len(held_by) > common:
            continue
        for a, pa in places:
            for b, pb in places:
                if a < b:
                    pairs[(a, b)].add((pa, pb))
    del where
    for (a, b), matches in pairs.items():
        runs = [r for r in _runs(matches, gram, window) if _size(r) >= longest]
        if not runs:
            continue
        runs = sorted(runs, key=lambda r: (-_size(r), r))[:SPANS]
        runs.sort()
        mine = [line for r in runs for line in _lines(r[0], r[1], lines[a])]
        theirs = [line for r in runs for line in _lines(r[2], r[3], lines[b])]
        sized[a].append((sum(r[1] - r[0] for r in runs), b, mine, theirs))
        sized[b].append((sum(r[3] - r[2] for r in runs), a, theirs, mine))


def shared_code(
    root,
    include=("*",),
    exclude=(),
    gram=GRAM,
    window=WINDOW,
    longest=LONGEST,
    common=COMMON,
    kept=KEPT,
):
    """{(file, partner): (tokens, spans, partner spans)} for files sharing
    a run of at least ``longest`` tokens: ``tokens`` is how many tokens of
    ``file`` lie in such runs (the ``SPANS`` largest); the spans are
    [first line, last line, ...] of each run in ``file`` and, at the same
    positions, of the same run in ``partner``. Each file keeps its ``kept`` largest partners;
    a pair appears once per direction it is kept in."""
    sized = defaultdict(list)
    files = defaultdict(list)
    for path in _source_files(root, include, exclude):
        files[FAMILIES[os.path.splitext(path)[1]]].append(path)
    for family in sorted(files):
        _pairs(root, files[family], sized, gram, window, longest, common)
    out = {}
    for path, partners in sized.items():
        for size, other, mine, theirs in sorted(partners, key=lambda p: (-p[0], p[1]))[
            :kept
        ]:
            out[(path, other)] = (size, mine, theirs)
    return out
