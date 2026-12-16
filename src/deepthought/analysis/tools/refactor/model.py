"""What a refactoring request names and what an engine gives back.

A request names a declaration the way the graph does: the file it is in
(relative to the workspace root), the line its name is on (counted from 1)
and its name. Engines find the declaration from these and act on it with
the language's own tool, so a request never carries source text.
"""

from dataclasses import dataclass, field

RENAME = "rename"
ADD_PARAMETER = "add_parameter"
REMOVE_PARAMETER = "remove_parameter"
MOVE = "move"
REGENERATE = "regenerate"

OPERATIONS = frozenset({RENAME, ADD_PARAMETER, REMOVE_PARAMETER, MOVE, REGENERATE})


@dataclass(frozen=True)
class CallValue:
    """The argument the calls inside lines ``first``..``last`` of ``file``
    pass for a new parameter: a caller's own span, where the caller
    decides what it hands on (a field it holds, a value it computes)."""

    file: str
    first: int
    last: int
    value: str


@dataclass(frozen=True)
class Parameter:
    """A parameter to add: ``name``; ``type`` as the language writes it
    (None when the language does not need one); ``default``, the default
    value the declaration gives it, in the language's syntax (None for
    none); ``value``, the argument written into every existing call (None
    leaves calls alone, which only works when the parameter has a
    default); ``index``, its position counted from 0 among the parameters
    as the declaration writes them, a method's receiver parameter
    (``self``) included where the language writes one (None = after the
    last ordinary parameter); ``values``, the argument written into the
    calls of particular callers (``CallValue``), which wins over
    ``value`` there. A call that neither gives a value for, with no
    default to fall back on, leaves the whole edit undone: no call is
    left broken."""

    name: str
    type: str | None = None
    default: str | None = None
    value: str | None = None
    index: int | None = None
    values: tuple[CallValue, ...] = ()

    def value_at(self, file, line):
        """The argument the call at ``line`` of ``file`` passes: the value
        of the narrowest caller span holding it, else ``value``."""
        held = [v for v in self.values if v.file == file and v.first <= line <= v.last]
        if held:
            return min(held, key=lambda v: v.last - v.first).value
        return self.value


@dataclass(frozen=True)
class EditRequest:
    """One mechanical edit.

    ``rename``: ``new_name``. ``add_parameter``: ``parameter``.
    ``remove_parameter``: ``parameter`` (only its ``name`` is read).
    ``move``: ``destination``, a file path relative to the root; a
    declaration (``name`` given) moves into that file, a whole file
    (``name`` None) moves to that path. ``regenerate``: ``file`` is a
    contract (a .proto, an OpenAPI or GraphQL schema, SQL); every code
    generator the repository configures to read it runs again, so both
    ends of the contract follow its edited text."""

    op: str
    file: str
    line: int | None = None
    name: str | None = None
    new_name: str | None = None
    parameter: Parameter | None = None
    destination: str | None = None

    def __post_init__(self):
        if self.op not in OPERATIONS:
            raise ValueError(f"op must be one of {sorted(OPERATIONS)}")
        needs = {
            RENAME: ("new_name", "name"),
            ADD_PARAMETER: ("parameter", "name"),
            REMOVE_PARAMETER: ("parameter", "name"),
            MOVE: ("destination",),
            REGENERATE: (),
        }[self.op]
        missing = [f for f in needs if not getattr(self, f)]
        if missing:
            raise ValueError(f"{self.op} needs {', '.join(missing)}")


@dataclass
class Outcome:
    """What one request did. ``done``: the engine wrote the edit into the
    workspace. ``reason``: why not, when it did not (the request is left to
    a person or an agent). ``notes``: anything the edit could not settle
    alone, such as a call it could not tell was to the declaration."""

    done: bool
    reason: str | None = None
    notes: list[str] = field(default_factory=list)


@dataclass
class Result:
    """The edits of a run of requests: ``patch``, one unified diff of every
    file they changed, created or deleted, against the workspace as it was
    before the run; ``outcomes``, one ``(request, Outcome)`` per request in
    order; ``files``, the paths the patch touches."""

    patch: str
    outcomes: list
    files: list[str]
