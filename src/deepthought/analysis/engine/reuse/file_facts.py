"""Facts of one file, read once and kept between runs by the file's content.

Many readers of the analysis tools walk every source file for the same
thing (its imports, the calls in it, its class declarations) before they
combine what they found across files. A fact that depends only on one
file's bytes is the same in every run where those bytes are the same, so
it is read once (``file_fact``): within a run every reader shares it, and
between runs (a save re-indexed) only the files whose bytes changed are
read again; the cross-file combine steps then run over the kept facts.

A fact is kept by the digest of the file's bytes (with the span and kind
of the node it was read from) and the digest of this engine's code
(``orchestrator.source_digest``): a change to the code reads every fact
again. Kept facts live beside the kept tool outputs and count against the
same byte budget. Nothing here knows a language or a tool.
"""

import os
import pickle
from functools import wraps
from hashlib import sha256

from ..orchestrator import KEEP_ANALYSES_VARIABLE, kept_path, prune_kept, source_digest

_FACTS = {}  # fact name -> _Kept
_UNREAD = object()


class _Kept:
    """One fact's values by key: those kept by an earlier run (loaded on
    first use) and those used in this run (the only ones kept again)."""

    def __init__(self, name):
        self.name = name
        self.earlier = None
        self.used = {}
        self.read = 0

    def get(self, key):
        if key in self.used:
            return self.used[key]
        if self.earlier is None:
            self.earlier = _load(self.name)
        value = self.earlier.get(key, _UNREAD)
        if value is not _UNREAD:
            self.used[key] = value
        return value


def _path(name):
    return kept_path("file-facts", name)


def _keeping():
    return os.environ.get(KEEP_ANALYSES_VARIABLE) != "0"


def _load(name):
    if not _keeping():
        return {}
    try:
        with _path(name).open("rb") as stream:
            digest, values = pickle.load(stream)
    except Exception:  # noqa: BLE001 -- a kept file that does not load is read again
        return {}
    return values if digest == source_digest() and isinstance(values, dict) else {}


def file_fact(function):
    """Read ``function(node, content, *rest)`` once per file content: its
    value is kept by the digest of ``content`` and the node's span and kind
    (and ``rest``, which must be hashable). The value must not be changed
    by callers and must pickle."""
    name = f"{function.__module__}.{function.__qualname__}"

    @wraps(function)
    def read(node, content, *rest):
        if not isinstance(content, bytes):
            return function(node, content, *rest)
        kept = _FACTS.get(name)
        if kept is None:
            kept = _FACTS[name] = _Kept(name)
        key = (
            sha256(content).digest(),
            node.start_byte,
            node.end_byte,
            node.type,
            *rest,
        )
        value = kept.get(key)
        if value is _UNREAD:
            value = kept.used[key] = function(node, content, *rest)
            kept.read += 1
        return value

    return read


def kept_fact(name, key):
    """The value of fact ``name`` an earlier read kept under ``key`` (a
    hashable that holds the digest of every input it was read from), or
    None. For facts read outside ``file_fact``, such as in worker
    processes: read them where this returns None and ``keep_fact`` them."""
    kept = _FACTS.get(name)
    if kept is None:
        kept = _FACTS[name] = _Kept(name)
    value = kept.get(key)
    return None if value is _UNREAD else value


def keep_fact(name, key, value):
    """Keep ``value`` (not None) of fact ``name`` under ``key`` for this
    run and, once ``keep_file_facts`` runs, the next."""
    kept = _FACTS.get(name)
    if kept is None:
        kept = _FACTS[name] = _Kept(name)
    kept.used[key] = value
    kept.read += 1


def keep_file_facts():
    """Keep the facts this run used for the next run, and start afresh.
    A tool calls this when it is done; facts read in a run that never
    calls it are not kept."""
    facts = dict(_FACTS)
    _FACTS.clear()
    if not _keeping():
        return
    digest = source_digest()
    for name, kept in facts.items():
        if (
            not kept.read
            and kept.earlier is not None
            and len(kept.used) == len(kept.earlier)
        ):
            continue  # Nothing new to keep.
        path = _path(name)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_name(f"{path.stem}.{os.getpid()}.tmp")
            with temporary.open("wb") as stream:
                pickle.dump((digest, kept.used), stream, protocol=5)
            os.replace(temporary, path)
        except (OSError, pickle.PicklingError):
            continue
        prune_kept(path)


def _preorder(node):
    stack = [node]
    while stack:
        node = stack.pop()
        yield node
        stack.extend(reversed(node.children))


@file_fact
def _spans(node, content, types):
    """(start byte, end byte, kind, depth among nodes of that span) of the
    nodes of ``types`` under ``node``, in walk order (parents first)."""
    found = []
    for inner in _preorder(node):
        if inner.type in types:
            depth, outer = 0, inner.parent
            while (
                outer is not None
                and outer.start_byte == inner.start_byte
                and outer.end_byte == inner.end_byte
            ):
                depth += outer.type == inner.type
                outer = outer.parent
            found.append((inner.start_byte, inner.end_byte, inner.type, depth))
    return found


def nodes_of(node, content, types):
    """The nodes of ``types`` (a tuple of node kinds) under ``node``, in the
    order a walk from ``node`` meets them (parents before children, then
    source order), as ``for n in walk(node): if n.type in types`` gives
    them. Where they are is a file fact (``file_fact``): a file whose bytes
    did not change is not walked again, and a walk for kinds a file does
    not hold costs nothing."""
    for start, end, kind, depth in _spans(node, content, tuple(types)):
        found = node.descendant_for_byte_range(start, end)
        matches = []
        while found is not None and found.start_byte == start and found.end_byte == end:
            if found.type == kind:
                matches.append(found)
            if found == node:
                break
            found = found.parent
        # The outermost node of the span and kind is depth 0.
        yield matches[len(matches) - 1 - depth]
