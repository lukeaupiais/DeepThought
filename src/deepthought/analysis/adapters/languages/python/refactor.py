"""Python's refactoring engine for the refactor tool: rope.

rope (https://rope.readthedocs.io) reads the project's own modules,
follows imports and finds every reference to a declaration, so a rename,
a changed parameter list or a move reaches every module that uses it,
including keyword arguments and ``from x import y`` lines. Each request is
handed to the matching rope refactoring; nothing is rewritten by text.
"""

import ast
import re
from pathlib import Path

from deepthought.analysis.tools.refactor.contributions import RefactorEngine
from deepthought.analysis.tools.refactor.model import (
    ADD_PARAMETER,
    MOVE,
    REMOVE_PARAMETER,
    RENAME,
    Outcome,
)

_NEAR = 20


def available():
    try:
        import rope.base.project  # noqa: F401
    except ImportError:
        return "rope is not installed (pip install deepthought[python])"
    return None


def _project(root):
    from rope.base.project import Project

    # No .ropeproject folder is written into the workspace. Imports rope
    # adds name the object (``from a.b import c``), the form most Python
    # code writes, rather than the module.
    project = Project(str(root), ropefolder=None)
    project.prefs.imports.preferred_import_style = "from-global"
    return project


def _offset(text, line, name):
    """Offset of ``name`` as a whole word on ``line`` (from 1) of
    ``text``; the first one when ``line`` is None. None when absent."""
    pattern = re.compile(rf"(?<![\w]){re.escape(name)}(?![\w])")
    if line is None:
        found = pattern.search(text)
        return found.start() if found else None
    lines = text.split("\n")
    # The graph may give the line a declaration starts on (its decorators):
    # the name is on it or a few lines below.
    for at in range(line, min(len(lines), line + _NEAR) + 1):
        found = pattern.search(lines[at - 1]) if at >= 1 else None
        if found:
            return sum(len(x) + 1 for x in lines[: at - 1]) + found.start()
    return None


def _function(text, offset):
    """The ``def`` whose name starts at ``offset``, else None."""
    lines = text.split("\n")
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            start = sum(len(x) + 1 for x in lines[: node.lineno - 1])
            found = re.compile(rf"def\s+{re.escape(node.name)}\b").search(
                text, start + node.col_offset
            )
            if found and found.end() - len(node.name) == offset:
                return node
    return None


def _declared(node):
    """The parameters ``node`` declares, in written order (positional,
    *args, keyword-only, **kwargs)."""
    a = node.args
    out = [*a.posonlyargs, *a.args]
    if a.vararg:
        out.append(a.vararg)
    out += a.kwonlyargs
    if a.kwarg:
        out.append(a.kwarg)
    return out


def _uses(node, name):
    """Whether the body of ``node`` reads or writes ``name``."""
    return any(
        isinstance(n, ast.Name) and n.id == name
        for statement in node.body
        for n in ast.walk(statement)
    )


def edit(root, request):
    project = _project(root)
    try:
        return _edit(project, Path(root), request)
    finally:
        project.close()


def _edit(project, root, request):
    from rope.base.exceptions import RopeError

    path = root / request.file
    if not path.is_file():
        return Outcome(False, f"{request.file} does not exist")
    text = path.read_text(encoding="utf-8")
    resource = project.get_resource(request.file)
    offset = None
    if request.name:
        offset = _offset(text, request.line, request.name.rsplit(".", 1)[-1])
        if offset is None:
            return Outcome(False, f"{request.name} is not on line {request.line}")
    try:
        changes = _changes(project, root, request, text, resource, offset)
    except RopeError as error:
        return Outcome(False, f"rope: {error}")
    if isinstance(changes, Outcome):
        return changes
    if not isinstance(changes, _Done):
        project.do(changes)
    return Outcome(True)


def _changes(project, root, request, text, resource, offset):
    from rope.refactor import change_signature, functionutils, move, rename

    if request.op == RENAME:
        return rename.Rename(project, resource, offset).get_changes(request.new_name)
    if request.op in (ADD_PARAMETER, REMOVE_PARAMETER):
        node = _function(text, offset)
        if node is None:
            return Outcome(False, f"{request.name} is not a function")
        names = [a.arg for a in _declared(node)]
        ordinary = [*node.args.posonlyargs, *node.args.args]
        parameter = request.parameter
        if request.op == REMOVE_PARAMETER:
            if parameter.name not in names:
                return Outcome(
                    False, f"{request.name} has no parameter {parameter.name}"
                )
            if _uses(node, parameter.name):
                return Outcome(
                    False,
                    f"{request.name} still uses {parameter.name}; removing it "
                    "changes what the body does",
                )
            index = names.index(parameter.name)
        else:
            if parameter.name in names:
                return Outcome(False, f"{request.name} already has {parameter.name}")
            if (
                parameter.default is None
                and parameter.value is None
                and not parameter.values
            ):
                return Outcome(
                    False,
                    f"existing calls of {request.name} need a value for "
                    f"{parameter.name}: give a default or the value they pass",
                )
            index = len(ordinary) if parameter.index is None else parameter.index
            # A position past the end is the end: after the last parameter,
            # before **kwargs, which nothing may follow.
            index = min(index, len(names) - (1 if node.args.kwarg else 0))
            defaulted = len(ordinary) - len(node.args.defaults)
            if parameter.default is None and defaulted < index <= len(ordinary):
                return Outcome(
                    False,
                    f"{parameter.name} has no default but follows a parameter "
                    "that has one",
                )
        signature = change_signature.ChangeSignature(project, resource, offset)
        definition = functionutils.DefinitionInfo.read(signature.pyname.get_object())
        changer = _Calls(definition, request.op, index, parameter, names)
        changer.ordinary = len(ordinary)
        # Calls that pass nothing new keep their text: only a value to pass
        # or an argument to drop touches them.
        if (
            request.op == ADD_PARAMETER
            and parameter.value is None
            and not parameter.values
        ):
            changer.calls = False
        changes = _change_calls(signature, changer)
        if changer.missing:
            return Outcome(
                False,
                f"no value for {parameter.name} at the call(s) at "
                + ", ".join(changer.missing),
            )
        return changes
    if request.op == MOVE:
        destination = root / request.destination
        if request.name is None:
            return _move_module(project, root, request)
        if not destination.exists():
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_text("", encoding="utf-8")
        mover = move.create_move(project, resource, offset)
        return mover.get_changes(project.get_resource(request.destination))
    return Outcome(False, f"{request.op} is not a Python refactoring")


def _offsets(text):
    """Offset of each line's start in ``text`` (lines from 1)."""
    starts, at = [0, 0], 0
    for line in text.split("\n"):
        at += len(line) + 1
        starts.append(at)
    return starts


def _at(text, starts, line, column):
    """Character offset of ast's (line, byte column) in ``text``."""
    begin = starts[line]
    row = text[begin : starts[line + 1] - 1 if line + 1 < len(starts) else len(text)]
    return begin + len(row.encode("utf-8")[:column].decode("utf-8", "ignore"))


def _span(text, starts, node):
    return (
        _at(text, starts, node.lineno, node.col_offset),
        _at(text, starts, node.end_lineno, node.end_col_offset),
    )


def _drop(text, start, end, before, after):
    """``text`` without the list element at ``start``-``end`` and one
    separating comma: the one after it when another element follows
    (``after``), else the one before it (``before``: the previous
    element's end, None when it is the only one)."""
    if after is not None:
        return text[:start] + text[after:]
    if before is not None:
        return text[:before] + text[end:]
    return text[:start] + text[end:]


def _own_lines(text, starts):
    """The indentation the elements starting at ``starts`` share when each
    is on a line of its own (a list written one item a line), else None."""
    indents = set()
    for at in starts:
        line_start = text.rfind("\n", 0, at) + 1
        before = text[line_start:at]
        if line_start == 0 or before.strip():
            return None
        indents.add(before)
    return indents.pop() if len(indents) == 1 else None


def _change_calls(signature, changer):
    """rope's ``ChangeSignature._change_calls`` with each call's place
    (file and line) handed to the changer before it reads the call, so a
    value given for one caller goes into that caller's calls only."""
    from rope.base.change import ChangeContents, ChangeSet
    from rope.refactor import change_signature, occurrences

    class _Placed(change_signature._ChangeCallsInModule):
        def get_changed_module(self):
            source = self.source
            finder = self.occurrence_finder

            class _Telling:
                def find_occurrences(self, resource=None, pymodule=None):
                    for occurrence in finder.find_occurrences(resource, pymodule):
                        start = occurrence.get_primary_range()[0]
                        changer.at = (resource.path, source.count("\n", 0, start) + 1)
                        yield occurrence

            self.occurrence_finder = _Telling()
            return super().get_changed_module()

    project = signature.project
    finder = occurrences.create_finder(
        project, signature.name, signature.pyname, instance=signature.primary
    )
    if signature.others:
        name, pyname = signature.others
        finder = change_signature._MultipleFinders(
            [finder, occurrences.create_finder(project, name, pyname, only_calls=True)]
        )
    changes = ChangeSet(f"Changing signature of <{signature.name}>")
    for file in project.get_python_files():
        changed = _Placed(project, finder, file, changer).get_changed_module()
        if changed is not None:
            changes.add_change(ChangeContents(file, changed))
    return changes


class _Calls:
    """A rope call changer that edits only what the request changes: the
    parameter in the declaration, and in each call the one argument added
    or dropped. Arguments the call already passes keep their text and
    their keyword or positional form (rope's own changers rewrite every
    call from its argument mapping)."""

    def __init__(self, definition_info, op, index, parameter, names):
        self.definition_info = definition_info
        self.op = op
        self.index = index
        self.parameter = parameter
        self.names = names
        self.ordinary = len(names)
        self.calls = True
        # The place of the call being read (set by ``_change_calls``) and
        # the calls no value was given for.
        self.at = None
        self.missing = []

    def change_definition(self, code):
        tree = ast.parse(f"def {code}: pass").body[0]
        text = f"def {code}"
        starts = _offsets(text)
        ordinary = [*tree.args.posonlyargs, *tree.args.args]
        if self.op == ADD_PARAMETER:
            p = self.parameter
            written = p.name + (f": {p.type}" if p.type else "")
            if p.default is not None:
                written += f" = {p.default}" if p.type else f"={p.default}"
            spans = [
                (
                    text.rindex("**" if a is tree.args.kwarg else "*", 0, s)
                    if a is tree.args.vararg or a is tree.args.kwarg
                    else s,
                    e,
                )
                for a in _declared(tree)
                for s, e in [_span(text, starts, a)]
            ]
            defaults = dict(
                zip(
                    [a.arg for a in ordinary][
                        len(ordinary) - len(tree.args.defaults) :
                    ],
                    tree.args.defaults,
                    strict=True,
                )
            )
            defaults.update(
                (a.arg, d)
                for a, d in zip(
                    tree.args.kwonlyargs, tree.args.kw_defaults, strict=True
                )
                if d is not None
            )
            ends = [
                _span(text, starts, defaults[a.arg])[1] if a.arg in defaults else e
                for a, (_, e) in zip(_declared(tree), spans, strict=True)
            ]
            indent = _own_lines(text, [a for a, _ in spans])
            if self.index < len(spans):
                at = spans[self.index][0]
                if (
                    self.index == len(ordinary)
                    and tree.args.vararg is None
                    and tree.args.kwonlyargs
                ):
                    # Right after the ordinary parameters, before a bare
                    # ``*`` that opens the keyword-only ones.
                    at = text.rindex("*", 0, at)
                gap = ",\n" + indent if indent is not None else ", "
                text = text[:at] + written + gap + text[at:]
            elif spans:
                at = ends[self.index - 1]
                gap = ",\n" + indent if indent is not None else ", "
                text = text[:at] + gap + written + text[at:]
            else:
                at = text.index("(") + 1
                text = text[:at] + written + text[at:]
            return text[len("def ") :]
        declared = _declared(tree)
        target = declared[self.index]
        start, end = _span(text, starts, target)
        defaults = dict(
            zip(
                [a.arg for a in ordinary][len(ordinary) - len(tree.args.defaults) :],
                tree.args.defaults,
                strict=True,
            )
        )
        defaults.update(
            (a.arg, d)
            for a, d in zip(tree.args.kwonlyargs, tree.args.kw_defaults, strict=True)
            if d is not None
        )
        if target.arg in defaults:
            end = _span(text, starts, defaults[target.arg])[1]
        if target is tree.args.vararg:
            start = text.rindex("*", 0, start)
        if target is tree.args.kwarg:
            start = text.rindex("**", 0, start)
        later = declared[self.index + 1] if self.index + 1 < len(declared) else None
        after = None
        if later is not None:
            after = _span(text, starts, later)[0]
            if later is tree.args.vararg or later is tree.args.kwarg:
                after = text.index("*", end)
        before = None
        if self.index > 0:
            prev = declared[self.index - 1]
            before = (
                _span(text, starts, defaults[prev.arg])[1]
                if prev.arg in defaults
                else _span(text, starts, prev)[1]
            )
        return _drop(text, start, end, before, after)[len("def ") :]

    def change_call(self, primary, pyname, code):
        if not self.calls:
            return None
        from rope.refactor import functionutils

        try:
            info = functionutils.CallInfo.read(
                primary, pyname, self.definition_info, code
            )
            call = ast.parse(f"({code})", mode="eval").body
        except Exception:  # noqa: BLE001 - a call rope cannot read stays as it is
            return None
        if not isinstance(call, ast.Call):
            return None
        text = f"({code})"
        starts = _offsets(text)
        shift = 1 if info.implicit_arg or info.constructor else 0
        args = list(call.args)
        if self.op == ADD_PARAMETER and (
            self.index > self.ordinary or any(isinstance(a, ast.Starred) for a in args)
        ):
            slot = None
        else:
            slot = self.index - shift
        spans = [_span(text, starts, a) for a in [*args, *call.keywords]]
        if self.op == ADD_PARAMETER:
            p = self.parameter
            value = p.value_at(*self.at) if self.at else p.value
            if value is None:
                # Neither a value for this caller nor one for every call:
                # with a default the call stays as it is, else it is noted
                # and the edit is not made.
                if p.default is None and self.at:
                    self.missing.append(f"{self.at[0]}:{self.at[1]}")
                return None
            if slot is not None and 0 <= slot <= len(args):
                written = value
            else:
                written, slot = f"{self.parameter.name}={value}", len(spans)
            indent = _own_lines(text, [a for a, _ in spans])
            gap = ",\n" + indent if indent is not None else ", "
            if slot < len(spans):
                at = spans[slot][0]
                text = text[:at] + written + gap + text[at:]
            elif spans:
                at = spans[-1][1]
                text = text[:at] + gap + written + text[at:]
            else:
                at = text.rindex(")", 0, len(text) - 1)
                text = text[:at] + written + text[at:]
            return text[1:-1]
        position = None
        if slot is not None and 0 <= slot < len(args):
            if isinstance(args[slot], ast.Starred):
                return None
            position = slot
        else:
            for i, k in enumerate(call.keywords):
                if k.arg == self.parameter.name:
                    position = len(args) + i
        if position is None:
            return None
        start, end = spans[position]
        after = spans[position + 1][0] if position + 1 < len(spans) else None
        before = spans[position - 1][1] if position > 0 else None
        return _drop(text, start, end, before, after)[1:-1]


def _move_module(project, root, request):
    """A whole module moved to ``request.destination``: moved into the
    destination's folder, then renamed when the file name changes, each by
    rope so imports follow."""
    from rope.base.change import ChangeSet
    from rope.refactor import move, rename

    source = Path(request.file)
    target = Path(request.destination)
    if target.suffix != ".py":
        return Outcome(False, "a module moves to a .py path")
    if not (root / target.parent).is_dir():
        return Outcome(False, f"{target.parent} does not exist")
    done = ChangeSet(f"move {source} to {target}")
    current = request.file
    if source.parent != target.parent:
        folder = project.get_resource(
            str(target.parent) if str(target.parent) != "." else ""
        )
        changes = move.MoveModule(project, project.get_resource(current)).get_changes(
            folder
        )
        project.do(changes)
        done.add_change(changes)
        current = str(target.parent / source.name)
    if source.stem != target.stem:
        changes = rename.Rename(project, project.get_resource(current)).get_changes(
            target.stem
        )
        project.do(changes)
        done.add_change(changes)
    return _Done(done)


class _Done:
    """Changes already applied (a module move runs in two rope steps)."""

    def __init__(self, changes):
        self.changes = changes


ENGINE = RefactorEngine(
    tool="rope",
    suffixes=(".py",),
    operations=frozenset({RENAME, ADD_PARAMETER, REMOVE_PARAMETER, MOVE}),
    edit=lambda root, request: edit(root, request),
    available=available,
)
