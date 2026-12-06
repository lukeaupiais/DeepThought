"""Owners a repository declares in its CODEOWNERS file.

GitHub, GitLab and Bitbucket read the same file format: one rule per line,
a path pattern and the owners of the paths it matches, the last matching
rule winning. Patterns follow gitignore: a pattern with a slash at its
start or in its middle is anchored at the repository root, one without
matches at any depth; ``*`` and ``?`` stay inside one path segment, ``**``
spans segments; a pattern naming a directory covers everything under it,
and a trailing slash matches directories only.
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

PLACES = (".github/CODEOWNERS", "CODEOWNERS", "docs/CODEOWNERS", ".gitlab/CODEOWNERS")


def read_rules(workspace):
    """(file, [(pattern, owners)]) of the workspace's CODEOWNERS, in file
    order, or None when there is none. GitLab section headers
    (``[Section]``) are skipped; their rules are read as plain rules."""
    if workspace is None:
        return None
    for place in PLACES:
        path = Path(workspace) / place
        if path.is_file():
            return place, parse(path.read_text(errors="replace"))
    return None


def parse(text):
    rules = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") or line.startswith("^["):
            continue
        # An escaped "#" belongs to the pattern; a bare one starts a comment.
        line = re.split(r"(?<!\\)#", line, maxsplit=1)[0].strip()
        if not line:
            continue
        pattern, *owners = line.split()
        rules.append((pattern.replace("\\#", "#"), tuple(owners)))
    return rules


@lru_cache(maxsize=4096)
def _compile(pattern):
    directory_only = pattern.endswith("/") and pattern.strip("/") != ""
    body = pattern.strip("/")
    if body in ("", "*", "**"):
        return re.compile(r".+"), False
    anchored = pattern.startswith("/") or "/" in body
    out = []
    i = 0
    while i < len(body):
        if body.startswith("**/", i):
            out.append(r"(?:.*/)?")
            i += 3
        elif body.startswith("/**", i) and i + 3 == len(body):
            out.append(r"/.*")
            i += 3
        elif body.startswith("**", i):
            out.append(r".*")
            i += 2
        elif body[i] == "*":
            out.append(r"[^/]*")
            i += 1
        elif body[i] == "?":
            out.append(r"[^/]")
            i += 1
        else:
            out.append(re.escape(body[i]))
            i += 1
    prefix = "" if anchored else r"(?:.*/)?"
    return re.compile(prefix + "".join(out)), directory_only


def matches(pattern, path):
    """Whether a CODEOWNERS ``pattern`` covers the file at ``path``."""
    regex, directory_only = _compile(pattern)
    parts = path.strip("/").split("/")
    # The path itself, or a directory above it (a rule naming a directory
    # covers what is inside it).
    upto = len(parts) - 1 if directory_only else len(parts)
    return any(regex.fullmatch("/".join(parts[:n])) for n in range(1, upto + 1))


def owners(rules, path):
    """The owners of ``path``: those of the last matching rule, as on
    GitHub; () when no rule matches or the last match names no owner."""
    found = ()
    for pattern, named in rules or ():
        if matches(pattern, path):
            found = tuple(named)
    return found
