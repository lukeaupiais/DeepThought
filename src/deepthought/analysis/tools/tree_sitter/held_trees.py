"""Syntax trees a reader goes over many times, held while memory allows.

A reader that walks every source file in pass after pass (the service
contracts' readers) parses each file once and holds its tree. A tree
takes about 23 times the bytes of its source, so on a large workspace
the held trees alone outgrow the memory left (tens of gigabytes for half
a gigabyte of source). ``HeldTrees`` holds the trees that fit in a share
of the memory available when it starts and stands in for the others with
``ReparsedTree``, which parses its source again when it is read: the same
tree, at the cost of a parse (several megabytes of source a second) each
time a pass reads it after its nodes were let go, instead of the swap or
the kernel's out-of-memory kill the held trees would cause.
"""

from collections import OrderedDict
import os
import sys
import threading

from deepthought.common.memory import available_memory

from .syntax import make_parser

# The bytes a tree-sitter tree takes per byte of its source (measured
# over Python, TypeScript and Go workspaces: 23.2 to 23.5).
TREE_BYTES_PER_SOURCE_BYTE = 24
# The share of the available memory the held trees may take: the readers
# that go over them need the rest.
HELD_SHARE = 0.5
# Fixes the bytes of trees held (for tests and measurements).
HELD_BYTES_VARIABLE = "DEEPTHOUGHT_HELD_TREE_BYTES"
# The trees most recently parsed again are kept even when nothing else
# holds them: a pass reads a file's tree more than once while on that file.
RECENT = 8


class HeldTrees:
    """Parses sources and holds as many trees as ``room`` bytes allow
    (``HELD_SHARE`` of the available memory when not given)."""

    def __init__(self, room=None):
        if room is None:
            fixed = os.environ.get(HELD_BYTES_VARIABLE)
            if fixed is not None:
                room = int(fixed)
            else:
                available = available_memory()
                room = None if available is None else int(available * HELD_SHARE)
        self.left = room
        self.parsed_again = 0
        self._lock = threading.Lock()
        self._recent = OrderedDict()
        self._live = {}
        self._sweep_at = RECENT * 4
        self._parsers = {}

    def parse(self, parser, language, suffix, content):
        """The tree of ``content`` (parsed by ``parser``, made by
        ``make_parser(language, suffix)``): the tree itself while room is
        left, else a ``ReparsedTree``."""
        tree = parser.parse(content)
        cost = len(content) * TREE_BYTES_PER_SOURCE_BYTE
        with self._lock:
            if self.left is None or cost <= self.left:
                if self.left is not None:
                    self.left -= cost
                return tree
        return ReparsedTree(self, language, suffix, content)

    def _tree(self, stand_in):
        with self._lock:
            tree = stand_in.tree
            if tree is None:
                key = (stand_in.language, stand_in.suffix)
                if key not in self._parsers:
                    self._parsers[key] = make_parser(*key)
                tree = stand_in.tree = self._parsers[key].parse(stand_in.content)
                self.parsed_again += 1
                self._live[id(stand_in)] = stand_in
                if len(self._live) > self._sweep_at:
                    self._sweep()
            self._recent[id(stand_in)] = stand_in
            self._recent.move_to_end(id(stand_in))
            while len(self._recent) > RECENT:
                self._recent.popitem(last=False)
            return tree

    def _sweep(self):
        """Let go of the trees parsed again that nothing reads now: those
        only their stand-in holds (a node or cursor of a tree holds it)."""
        for key, stand_in in list(self._live.items()):
            if key in self._recent:
                continue
            tree = stand_in.tree
            if sys.getrefcount(tree) <= _ONLY_HELD:
                stand_in.tree = None
                del self._live[key]
            del tree
        self._sweep_at = max(2 * len(self._live), RECENT * 4)


def _held_only_count():
    """What ``sys.getrefcount`` gives in ``_sweep`` for a tree nothing but
    its stand-in holds (the interpreter's own count of the stand-in, the
    local name and the call)."""
    stand_in = ReparsedTree(None, None, None, None)
    stand_in.tree = object()
    tree = stand_in.tree
    return sys.getrefcount(tree)


class ReparsedTree:
    """Stands in for a tree ``HeldTrees`` did not hold: any attribute read
    (``root_node``, ``walk()``) parses the source again. While a node or
    cursor of that tree is still held somewhere, the stand-in gives the
    same tree, so nodes read at different times compare equal as they do
    on a held tree; once nothing holds them, the tree is let go."""

    __slots__ = ("held", "language", "suffix", "content", "tree")

    def __init__(self, held, language, suffix, content):
        self.held, self.language, self.suffix = held, language, suffix
        self.content, self.tree = content, None

    def __getattr__(self, name):
        return getattr(self.held._tree(self), name)


_ONLY_HELD = _held_only_count()
