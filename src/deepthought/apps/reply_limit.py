"""Fit a tool reply to what the client shows of it.

Some MCP clients show only part of a long tool reply: past a size they
keep its start and end and drop the middle, without the model seeing
which lines went. A server told that size (``DEEPTHOUGHT_REPLY_LIMIT``,
in bytes of compact JSON; unset fits nothing) keeps each reply within it
instead: the longest lists keep their first lines, and the rest wait,
in order, for the next ``more`` call. The reply says how many lines of
which parts follow, so nothing leaves the reply unannounced.
"""

from __future__ import annotations

from collections import OrderedDict
import json
import os

LIMIT_SETTING = "DEEPTHOUGHT_REPLY_LIMIT"
# Replies held back per plan, for this many plans.
_KEPT = 64


def limit():
    """The configured reply limit in bytes, or None."""
    value = (os.environ.get(LIMIT_SETTING) or "").strip()
    return int(value) if value.isdigit() and int(value) > 0 else None


def _size(value):
    return len(json.dumps(value, separators=(",", ":"), default=str))


def _entries(value):
    """A part as the entries it can be cut into: list items, dict items or
    lines of text."""
    if isinstance(value, list):
        return list(value)
    if isinstance(value, dict):
        return list(value.items())
    if isinstance(value, str):
        return value.split("\n")
    return []


def _rebuilt(like, entries):
    """``entries`` as a part of the same kind as ``like``."""
    if isinstance(like, dict):
        return dict(entries)
    if isinstance(like, str):
        return "\n".join(entries)
    return list(entries)


class Held:
    """Lines held back from earlier replies, per plan, oldest first."""

    def __init__(self):
        self._by_plan = OrderedDict()

    def fit(self, reply, key, how, size=None, current=None):
        """``reply`` within ``size`` bytes: the longest parts (lists, dicts
        or multi-line text) lose their last entries to the held store under
        ``key`` until it fits. ``how`` tells the model how to list what
        follows.

        ``current(part, value)`` says whether a part of ``reply`` gives
        that part as it is now, whole: lines held from an earlier reply for
        the same part are then out of date and dropped (the part's lines
        that still hold are in this reply, or held from it)."""
        size = size if size is not None else limit()
        if key and current and isinstance(reply, dict) and key in self._by_plan:
            waiting = self._by_plan[key]
            for part, value in reply.items():
                if part in waiting and current(part, value):
                    del waiting[part]
            if not waiting:
                del self._by_plan[key]
        if not size or not isinstance(reply, dict) or _size(reply) <= size:
            return reply
        out = dict(reply)
        held = OrderedDict()
        while _size(out) > size:
            parts = [(_size(v), k) for k, v in out.items() if len(_entries(v)) > 1]
            if not parts:
                break
            _, part = max(parts)
            entries = _entries(out[part])
            over = _size(out) - size
            cut, freed = len(entries), 0
            # Entries from the end until the excess is covered, keeping one.
            while cut > 1 and freed < over:
                cut -= 1
                freed += _size(entries[cut]) + 1
            held[part] = entries[cut:] + held.get(part, [])
            out[part] = _rebuilt(out[part], entries[:cut])
        if not held:
            return reply
        if key:
            waiting = self._by_plan.pop(key, OrderedDict())
            for part, entries in held.items():
                earlier, _ = waiting.get(part, ([], None))
                waiting[part] = (earlier + entries, reply[part])
            self._by_plan[key] = waiting
            while len(self._by_plan) > _KEPT:
                self._by_plan.popitem(last=False)
        out["more"] = {
            "follows": {part: len(entries) for part, entries in held.items()},
            "how": how,
        }
        return out

    def next(self, key, how, size=None):
        """The held lines of ``key``'s replies, as one reply that is
        itself fitted (what does not fit waits for the next call)."""
        waiting = self._by_plan.pop(key, None)
        if not waiting:
            return {"plan": key, "more": None, "note": "nothing follows"}
        return self.fit(
            {
                "plan": key,
                **{
                    p: _rebuilt(like, entries) for p, (entries, like) in waiting.items()
                },
            },
            key,
            how,
            size,
        )
