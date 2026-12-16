"""Matching a path against selection patterns (``fnmatchcase``) quickly.

A selection can name thousands of files one by one (an evaluation manifest
passes its whole file list as include patterns). Checking each path against
each pattern made walking a tree quadratic in its size. A pattern without
``*``, ``?`` or ``[`` matches only the identical path under ``fnmatchcase``,
so those are looked up in a set and only real globs are tried in turn: the
answer is the same as ``any(fnmatchcase(path, p) for p in patterns)``.
"""

from fnmatch import fnmatchcase

_GLOB_CHARACTERS = frozenset("*?[")
# The last few pattern collections split, by identity. Each entry holds the
# collection itself, so its id cannot be reused while it is kept.
_SPLIT = {}
_KEPT = 8


def _split(patterns):
    entry = _SPLIT.get(id(patterns))
    if entry is not None and entry[0] is patterns:
        return entry[1], entry[2]
    literal, globs = set(), []
    for pattern in patterns:
        if _GLOB_CHARACTERS.isdisjoint(pattern):
            literal.add(pattern)
        else:
            globs.append(pattern)
    globs = tuple(globs)
    if len(_SPLIT) >= _KEPT:
        _SPLIT.pop(next(iter(_SPLIT)))
    _SPLIT[id(patterns)] = (patterns, literal, globs)
    return literal, globs


def matches_any(path, patterns):
    """``any(fnmatchcase(path, pattern) for pattern in patterns)``."""
    if not isinstance(patterns, (tuple, frozenset)):
        # Only a collection that cannot change is kept between calls.
        return any(fnmatchcase(path, pattern) for pattern in patterns)
    literal, globs = _split(patterns)
    return path in literal or any(fnmatchcase(path, glob) for glob in globs)
