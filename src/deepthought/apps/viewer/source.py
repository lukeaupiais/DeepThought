"""The source text of a file the graph holds, for the viewer's code pane.

The graph stores what code means, not the code itself, so the viewer reads
a file from a source directory given to ``deepthought-graph view --source``.
Only a path that is a File of the snapshot is read, and only from inside
that directory. Each answer says whether the file on disk is still the one
that was indexed (its SHA-256 against the File's ``file_sha256``), so a
picture drawn from an older snapshot never passes for the code in view.
"""

from hashlib import sha256
from pathlib import Path

# A file larger than this is not shown whole: the pane asks for a range.
MAX_LINES = 2000
MAX_BYTES = 4 * 1024 * 1024


def source_roots(values):
    """{repository or None: directory} from ``--source`` values: ``REPO=DIR``
    for one repository, a bare ``DIR`` for every repository."""
    roots = {}
    for value in values or ():
        repo, sep, directory = str(value).rpartition("=")
        key = repo if sep and repo else None
        path = Path(directory if sep else value).expanduser().resolve()
        if not path.is_dir():
            raise ValueError(f"--source {value}: not a directory")
        roots[key] = path
    return roots


def read_source(root, path, indexed_sha256, first=None, last=None):
    """The lines ``first`` to ``last`` (1-based, inclusive) of ``path``
    under ``root``: ``{"path", "first", "lines", "total", "changed",
    "available"}``, or ``available`` False with a ``reason``."""
    answer = {"path": path, "first": 1, "lines": [], "total": 0, "changed": False}
    if root is None:
        return answer | {
            "available": False,
            "reason": "the viewer was started without --source",
        }
    root = Path(root)
    file = (root / path).resolve()
    if not file.is_relative_to(root) or not file.is_file():
        return answer | {"available": False, "reason": "not in the source directory"}
    content = file.read_bytes()
    if len(content) > MAX_BYTES:
        return answer | {"available": False, "reason": "the file is too large to show"}
    text = content.decode("utf-8", errors="replace").splitlines()
    start = max(1, int(first or 1))
    end = min(len(text), int(last) if last else start + MAX_LINES - 1)
    end = min(end, start + MAX_LINES - 1)
    return answer | {
        "first": start,
        "lines": text[start - 1 : end],
        "total": len(text),
        "changed": bool(indexed_sha256)
        and sha256(content).hexdigest() != indexed_sha256,
        "available": True,
    }
