"""Go module paths and their major versions.

Go's semantic import versioning puts a module's major version 2 and above
at the end of its path (``github.com/labstack/echo/v4``). Tables of library
models are keyed by the paths of the versions they were written for; a
later major of the same module is still that library, so a path no table
names takes the model of the module's nearest known major: the highest one
not above it, else the lowest.
"""

import re

_MAJOR = re.compile(r"^(?P<base>.+?)/v(?P<major>[2-9]|[1-9]\d+)$")


def family(path):
    """(module path without its major-version suffix, major version)."""
    match = _MAJOR.match(path)
    if match is None:
        return path, 1
    return match.group("base"), int(match.group("major"))


def nearest(paths, path):
    """The one of ``paths`` that models ``path``: ``path`` itself, else the
    nearest major of its module (see the module docstring), else None."""
    if path in paths:
        return path
    base, major = family(path)
    known = sorted((family(p)[1], p) for p in paths if family(p)[0] == base)
    if not known:
        return None
    below = [p for m, p in known if m <= major]
    return below[-1] if below else known[0][1]


def imported(content, paths):
    """Whether Go source ``content`` imports any major of a module of
    ``paths`` (a byte prefilter, before type facts decide)."""
    for base in {family(p)[0] for p in paths}:
        quoted = f'"{base}'.encode()
        start = content.find(quoted)
        while start >= 0:
            after = content[start + len(quoted) : start + len(quoted) + 3]
            if after[:1] == b'"' or re.match(rb"/v\d", after):
                return True
            start = content.find(quoted, start + 1)
    return False
