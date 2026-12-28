"""What the agent did in this chat, step by step.

``pane.follow`` records each step here as it starts and as it ends; the pane
(``pane.service``) reads it. A step says what the agent
did in a few words, which plan it was on, and what it named: the subjects of
the call or the files and folders of the step, and the places the reply
listed. It holds names only, never the reply's text.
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


def request_title(text, most=90):
    """What the person asked for, as a title: the first line of their words.
    Apps put context under headings of its own before them."""
    said = re.split(r"(?m)^#+ .*$", text or "")
    for part in reversed(said):
        for line in part.splitlines():
            line = " ".join(line.split())
            if line and not line.startswith("<"):
                return line if len(line) <= most else line[: most - 1].rstrip() + "…"
    return None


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


def named_in(reply):
    """The places and the plan a tool's reply names."""
    text = reply_text(reply)
    places = dict.fromkeys((m[1], int(m[2])) for m in _PLACE.finditer(text))
    plan = _PLAN.search(text)
    return list(places)[:PLACES_KEPT], plan and plan[0]


# What a chat is besides its steps.
_KEPT = ("repo", "snapshot", "plan", "asked", "waiting")


class Session:
    """The steps of one chat. ``version`` grows with every change."""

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
        self.asked = None  # what the person asked for last
        self.waiting = False  # the agent has stopped and it is their turn
        self.edited = set()  # files written in the folder since the chat began

    def listen(self, callback):
        """Have ``callback()`` run after each change."""
        self._listeners.append(callback)

    def _changed(self):
        self.version += 1
        for callback in self._listeners:
            callback()

    def _add(self, **known):
        self._taken += 1
        step = {
            "n": self._taken,
            "tool": None,
            "kind": "graph",
            "state": "running",
            "plan": None,
            "subjects": [],
            "files": [],
            "folders": [],
            "names": [],
            "places": [],
            "started": self._clock(),
            "ended": None,
            **known,
        }
        self._steps.append(step)
        del self._steps[:-STEPS_KEPT]
        self.waiting = False
        return step

    def ask(self, text):
        """The person asked for something: the agent starts on it."""
        with self._lock:
            self.asked = request_title(text) or self.asked
            self.waiting = False
            self._changed()

    def rest(self):
        """The agent has stopped: nothing it began is still going."""
        with self._lock:
            for step in self._steps:
                if step["state"] == "running":
                    step["state"], step["ended"] = "done", self._clock()
            self.waiting = True
            self._changed()

    def begin(self, tool, described):
        """A step of the agent outside DeepThought (``activity.describe``)."""
        with self._lock:
            step = self._add(tool=tool, **described)
            self._changed()
        return step

    def end(self, step, files=(), wrote=(), *, failed=False):
        """That step ended, and came back with ``files``. One that ``wrote``
        files was an edit of those, and only looked at the others."""
        with self._lock:
            step["state"] = "failed" if failed else "done"
            step["ended"] = self._clock()
            if wrote:
                files = [f for f in (*step["files"], *files) if f not in wrote]
                step["kind"], step["files"] = "edit", list(wrote)
            elif step["kind"] != "edit":
                step["names"] = []  # Only an edit is drawn at what it names.
            step["places"] = [(file, None) for file in files]
            self._changed()

    def drop(self, step):
        """Take a step back: another one says the same better."""
        with self._lock:
            self._steps = [s for s in self._steps if s is not step]
            self._changed()

    def adopt(self, step):
        """Take over a step recorded in another chat."""
        with self._lock:
            self._taken += 1
            step["n"] = self._taken
            self._steps.append(step)
            self.plan = step["plan"] or self.plan
            self._changed()

    def wrote(self, files):
        """``files`` of the folder were written; says whether any is new."""
        with self._lock:
            if set(files) <= self.edited:
                return False
            self.edited |= set(files)
            self._changed()
        return True

    def start(self, tool, arguments):
        """A call begins; returns the step to hand to ``close``."""
        arguments = arguments or {}
        with self._lock:
            step = self._add(
                tool=tool,
                title=title(tool, arguments),
                plan=arguments.get("plan") or None,
                subjects=subjects(arguments),
            )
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

    def close(self, step, places=(), plan=None, *, failed=False):
        """The call ended, and its reply named ``places`` and ``plan``."""
        with self._lock:
            step["state"] = "failed" if failed else "done"
            step["ended"] = self._clock()
            step["places"] = list(places)
            if step["tool"] == "editPlan" and not step["plan"] and plan:
                step["plan"] = self.plan = plan
            self._changed()

    def dump(self):
        """The chat as plain data another server can go on from."""
        with self._lock:
            return {
                **{name: getattr(self, name) for name in _KEPT},
                "edited": sorted(self.edited),
                "taken": self._taken,
                "steps": [dict(s) for s in self._steps],
            }

    @classmethod
    def load(cls, held):
        chat = cls()
        for name in _KEPT:
            setattr(chat, name, held.get(name))
        chat.edited = set(held.get("edited") or ())
        chat._taken = held.get("taken") or 0
        chat._steps = list(held.get("steps") or ())
        for step in chat._steps:
            step["places"] = [tuple(p) for p in step["places"]]
            if step["state"] == "running":
                step["state"], step["ended"] = "done", step["started"]
        return chat

    def read(self):
        """The session as plain data, safe to use from another thread."""
        with self._lock:
            return {
                "version": self.version,
                "repo": self.repo,
                "snapshot": self.snapshot,
                "plan": self.plan,
                "asked": self.asked,
                "waiting": self.waiting,
                "edited": set(self.edited),
                "steps": [dict(s) for s in self._steps],
            }
