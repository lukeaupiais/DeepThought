"""The same code across snapshots, whatever its position or name.

A fingerprint is a digest of a declaration's own text with its common
indentation, trailing spaces and blank lines removed and every whole-word
use of its own name blanked. Code that only moved (other lines, another
file, another nesting depth) or was only renamed keeps its fingerprint; any
other change to its text, relative indentation included (it is syntax in
some languages), does not. Text, not syntax: the rule is the same for every
language the index reads.
"""

from __future__ import annotations

import re
from hashlib import sha256

_SPLIT = re.compile(r"[.:#/\\]+")


def own_name(name: str | None) -> str:
    """The declaration's own identifier: the last part of a dotted, ``::``
    or ``#`` name, without call parentheses."""
    if not name:
        return ""
    last = _SPLIT.split(str(name).strip().rstrip("()"))[-1]
    return last if re.fullmatch(r"[\w$]+", last) else ""


def _layout(text: str) -> str:
    """``text`` without blank lines, trailing spaces or the indentation its
    lines share (the first line may start mid-line, where the declaration
    starts, so it does not count)."""
    lines = [line.rstrip() for line in text.expandtabs(4).splitlines()]
    lines = [line for line in lines if line]
    if not lines:
        return ""
    rest = lines[1:]
    cut = min((len(x) - len(x.lstrip()) for x in rest), default=0)
    return "\n".join([lines[0].lstrip()] + [x[cut:] for x in rest])


def fingerprint(source: str | None, name: str | None = None) -> str | None:
    """The digest of ``source`` laid out without position and with its own
    name blanked; None when there is no text."""
    if not source or not source.strip():
        return None
    text = source
    word = own_name(name)
    if word:
        text = re.sub(rf"(?<![\w$]){re.escape(word)}(?![\w$])", "\0", text)
    return sha256(_layout(text).encode()).hexdigest()[:20]
