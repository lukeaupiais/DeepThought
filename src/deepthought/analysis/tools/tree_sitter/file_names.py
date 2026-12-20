"""Repository files the code names by path.

Code reaches many files by naming them in a string rather than importing
them: migration lists, templates it renders, SQL files it reads, static
assets and configuration files it loads, test data. The language plugins
read the names out of the syntax tree (``contributions.FILE_NAMES``); this
module ties each to the files of the repository it names.

A name is a string that reads as a relative path (no spaces, no scheme, not
absolute) with a ``/`` or a ``.`` in it. It is looked up, in order, against
the folder of the file that writes it, each folder a pattern in that folder
packs into the build (the literal folder part of the pattern), and each
folder above it up to the repository root; the first folder holding a file
of that path wins. When none does and the name has a ``/`` in it, a file
whose path is the name followed by one or more extensions
(``postgres/0002_init`` for ``postgres/0002_init.up.sql``) is named, in the
same order of folders, as code that adds the extension itself writes it;
such links are marked ``completed``. A pattern names every file it matches,
and every file under a folder it matches.
"""

from __future__ import annotations

import os
import posixpath
import re
from dataclasses import dataclass
from pathlib import Path

from .syntax import make_parser, script_source

# A relative path: segments of word characters and ``.@+~-``, optionally
# led by ``./`` or ``../``.
_PATH = re.compile(r"(?:\.{1,2}/)*[\w@+~-][\w.@+~-]*(?:/[\w.@+~-]+)*")
_GLOB = re.compile(r"[*?\[]")
# Completions of one name beyond this are no name of one file.
MAX_COMPLETIONS = 4


@dataclass(frozen=True, slots=True)
class NamedFile:
    file: str
    line: int
    column: int
    text: str
    target: str
    kind: str  # "path" or "pattern"
    base: str  # the folder the name was read against ("" = repository root)
    completed: bool


class _Tree:
    """The repository's files, listed folder by folder as asked."""

    def __init__(self, root):
        self.root = Path(root)
        self._listings = {}

    def listing(self, folder):
        """({file names}, {folder names}) directly in ``folder``."""
        if folder not in self._listings:
            files, folders = set(), set()
            try:
                with os.scandir(self.root / folder) as entries:
                    for entry in entries:
                        if entry.name == ".git":
                            continue
                        if entry.is_file():
                            files.add(entry.name)
                        elif entry.is_dir():
                            folders.add(entry.name)
            except OSError:
                pass
            self._listings[folder] = (files, folders)
        return self._listings[folder]

    def is_file(self, path):
        folder, name = posixpath.split(path)
        return name in self.listing(folder)[0]

    def completions(self, path):
        folder, name = posixpath.split(path)
        return sorted(
            posixpath.join(folder, other)
            for other in self.listing(folder)[0]
            if other.startswith(name + ".")
        )

    def files_under(self, folder):
        files, folders = self.listing(folder)
        for name in sorted(files):
            yield posixpath.join(folder, name)
        for name in sorted(folders):
            yield from self.files_under(posixpath.join(folder, name))


def _inside(folder, text):
    """``text`` read against ``folder``, as a repository path, or None when
    it leaves the repository."""
    path = posixpath.normpath(posixpath.join(folder, text))
    if path == "." or path.startswith("../") or path == "..":
        return None
    return path


def _ancestors(folder):
    while folder:
        yield folder
        folder = posixpath.dirname(folder)
    yield ""


def _pattern_root(folder, pattern):
    """The folder a pattern reads from: its literal folder part."""
    head = _GLOB.split(pattern, 1)[0]
    literal = head if not _GLOB.search(pattern) else posixpath.dirname(head)
    return _inside(folder, literal or ".") if literal else folder


def _matches(tree, folder, pattern):
    """Repository files ``pattern`` (read against ``folder``) names."""
    if _GLOB.search(pattern):
        try:
            hits = sorted((tree.root / folder).glob(pattern))
        except (ValueError, OSError):
            return []
        paths = [p.relative_to(tree.root).as_posix() for p in hits]
    else:
        path = _inside(folder, pattern)
        paths = [] if path is None else [path]
    found = []
    for path in paths:
        if ".git" in path.split("/"):
            continue
        if tree.is_file(path):
            found.append(path)
        elif (tree.root / path).is_dir():
            found.extend(tree.files_under(path))
    return found


def _names(root, coverage):
    """``{file: [(kind, text, line, column)]}`` the plugins read."""
    from .contributions import file_names

    found = {}
    for languages, names in file_names():
        parsers = {}
        for item in coverage:
            if item.language not in languages or item.status != "analyzed":
                continue
            try:
                content = (Path(root) / item.file).read_bytes()
            except OSError:
                continue
            suffix, content = script_source(item.file, content)
            key = (item.language, suffix)
            if key not in parsers:
                parsers[key] = make_parser(item.language, suffix)
            found[item.file] = names(parsers[key].parse(content))
    return found


def resolve(root, coverage):
    """``[NamedFile]``: each repository file the analyzed source files name."""
    tree = _Tree(root)
    names = _names(root, coverage)
    found = []
    roots = {}
    for file, items in sorted(names.items()):
        folder = posixpath.dirname(file)
        for kind, text, line, column in items:
            if kind != "pattern":
                continue
            base = _pattern_root(folder, text)
            if base is not None:
                roots.setdefault(folder, []).append(base)
            for target in _matches(tree, folder, text):
                found.append(
                    NamedFile(file, line, column, text, target, kind, folder, False)
                )
    for file, items in sorted(names.items()):
        folder = posixpath.dirname(file)
        bases = [folder, *roots.get(folder, ()), *list(_ancestors(folder))[1:]]
        bases = list(dict.fromkeys(bases))
        for kind, text, line, column in items:
            if kind != "path" or len(text) > 255 or not _PATH.fullmatch(text):
                continue
            if "/" not in text and "." not in text.lstrip("."):
                continue
            hits, completed = [], False
            for base in bases:
                path = _inside(base, text)
                if path is not None and path != file and tree.is_file(path):
                    hits, chosen = [path], base
                    break
            if not hits and "/" in text:
                for base in bases:
                    path = _inside(base, text)
                    if path is None:
                        continue
                    options = tree.completions(path)
                    if 0 < len(options) <= MAX_COMPLETIONS:
                        hits, chosen, completed = options, base, True
                        break
            for target in hits:
                if ".git" in target.split("/"):
                    continue
                found.append(
                    NamedFile(file, line, column, text, target, kind, chosen, completed)
                )
    return found
