"""What the agent asked DeepThought in this chat, step by step.

The MCP server records each tool call here as it starts and as it ends; the
pane (``pane.service``) reads it from another thread. A step says what the
agent did in a few words, which plan it was on, and what it named: the
subjects of the call, and the places (``path:line``) the reply listed. It
holds names only, never the reply's text.
"""

import re
import threading
import time

# How many steps are kept, and how many places of one reply.
STEPS_KEPT = 200
PLACES_KEPT = 400
SUBJECTS_KEPT = 40

_PLACE = re.compile(r"(?<![\w/.@])([\w.@+~$()\[\]/-]*[\w)\]]\.\w+):(\d+)")
_PLAN = re.compile(r"\bplan-[0-9a-f]{6,}\b")
# The arguments that name code, contracts or files, in any tool.
_SUBJECTS = (
    "about",
    "target",
    "targets",
    "subject",
    "subjects",
    "symbol",
    "file_path",
    "path",
    "places",
)
_INSIDE = ("steps", "decide", "edits")


def _strings(value):
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple)):
        return [v for v in value if isinstance(v, str)]
    return []


def subjects(arguments):
    """The names a call was about, in the order given."""
    found = []
    for name in _SUBJECTS:
        found += _strings(arguments.get(name))
    for name in _INSIDE:
        for one in arguments.get(name) or ():
            if isinstance(one, dict):
                found += subjects(one)
    return list(dict.fromkeys(s for s in found if s))[:SUBJECTS_KEPT]


def short(name):
    """A name as a person says it: without repository, path or hash."""
    from deepthought.query.answer_format import short_name

    text = short_name(name) if "::" in name else name
    return text.rsplit("/", 1)[-1] if "/" in text and " " not in text else text


def _count(n, word):
    return f"{n} {word}{'' if n == 1 else 's'}"


def title(tool, arguments):
    """One call in a few words."""
    names = [short(s) for s in subjects(arguments)]
    first = names[0] if names else ""
    more = f" +{len(names) - 1}" if len(names) > 1 else ""
    if tool == "editPlan":
        if arguments.get("intent") and not arguments.get("plan"):
            return "Opens the plan"
        steps = arguments.get("steps") or ()
        if len(steps) > 1 or arguments.get("op") or steps:
            return f"Plans {first}{more}" if first else "Plans a change"
        if arguments.get("decide"):
            return f"Decides {first}{more}" if first else "Decides"
        if arguments.get("remove_step") or arguments.get("revert"):
            return "Takes a step back"
        return f"Looks at {first}{more}" if first else "Edits the plan"
    if tool == "checkPlan":
        return "Writes up the plan" if arguments.get("report") else "Checks the plan"
    if tool == "checkPlanImplementation":
        return "Checks the code against the plan"
    if tool == "getBlastRadius":
        return f"What does {first} reach?" if first else "What does this reach?"
    if first:
        return f"Looks up {first}{more}"
    return "Looks something up"


def reply_text(value, limit=400_000):
    """All text of a tool's result, whatever shape it comes in."""
    out, size, todo = [], 0, [value]
    while todo and size < limit:
        item = todo.pop(0)
        if isinstance(item, str):
            out.append(item)
            size += len(item)
        elif isinstance(item, dict):
            file, line = item.get("file") or item.get("file_path"), item.get("line")
            if isinstance(file, str) and isinstance(line, int):
                out.append(f"{file}:{line}")
            todo[:0] = list(item.values())
        elif isinstance(item, (list, tuple)):
            todo[:0] = list(item)
        else:
            for name in ("text", "content", "structuredContent"):
                held = getattr(item, name, None)
                if held:
                    todo.insert(0, held)
                    break
    return "\n".join(out)


class Session:
    """The steps of one chat, written by the tools' thread and read by the
    pane's. ``version`` grows with every change."""

    def __init__(self, clock=time.time):
        self._clock = clock
        self._lock = threading.Lock()
        self._steps = []
        self._taken = 0
        self._listeners = []
        self.version = 0
        self.repo = None
        self.snapshot = None
        self.plan = None

    def listen(self, callback):
        """Have ``callback()`` run after each change, on the writer's thread."""
        self._listeners.append(callback)

    def _changed(self):
        self.version += 1
        for callback in self._listeners:
            callback()

    def start(self, tool, arguments):
        """A call begins; returns the step to hand to ``finish``."""
        arguments = arguments or {}
        with self._lock:
            self._taken += 1
            step = {
                "n": self._taken,
                "tool": tool,
                "title": title(tool, arguments),
                "state": "running",
                "plan": arguments.get("plan") or None,
                "subjects": subjects(arguments),
                "places": [],
                "started": self._clock(),
                "ended": None,
            }
            self._steps.append(step)
            del self._steps[:-STEPS_KEPT]
            repo = arguments.get("repository_id")
            if repo:
                if repo != self.repo:
                    self.snapshot = None
                self.repo = repo
            if arguments.get("snapshot_id"):
                self.snapshot = arguments["snapshot_id"]
            if step["plan"]:
                self.plan = step["plan"]
            self._changed()
        return step

    def finish(self, step, reply=None, *, failed=False):
        """The call ended with ``reply``."""
        text = "" if failed else reply_text(reply)
        places = list(dict.fromkeys((m[1], int(m[2])) for m in _PLACE.finditer(text)))[
            :PLACES_KEPT
        ]
        with self._lock:
            step["state"] = "failed" if failed else "done"
            step["ended"] = self._clock()
            step["places"] = places
            if step["tool"] == "editPlan" and not step["plan"]:
                opened = _PLAN.search(text)
                if opened:
                    step["plan"] = self.plan = opened[0]
            self._changed()

    def read(self):
        """The session as plain data, safe to use from another thread."""
        with self._lock:
            return {
                "version": self.version,
                "repo": self.repo,
                "snapshot": self.snapshot,
                "plan": self.plan,
                "steps": [dict(s) for s in self._steps],
            }
