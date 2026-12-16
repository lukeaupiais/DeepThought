"""Go's refactoring engine for the refactor tool: gopls and go/types.

gopls (https://go.dev/gopls/features/transformation) performs the
renames and parameter removals: it type-checks the workspace, so a rename
reaches every use the compiler would bind to the declaration, and its
"remove unused parameter" rewrites every call, keeping arguments with side
effects. Go has no default parameters, so adding one is a change to the
function, every method that must keep its signature (the methods of the
interfaces it implements or declares, and the workspace's other types
implementing them) and every call: ``native/gorefactor`` does that with
go/packages and go/types, and moves a declaration within its package.
Imports of each file it changes are fixed with golang.org/x/tools/imports.
Both programs are built from their pinned modules into the cache.
"""

import json
import os
import re
import shutil
import subprocess
from importlib import resources
from pathlib import Path

from deepthought.analysis.tools.refactor.contributions import RefactorEngine
from deepthought.analysis.tools.refactor.model import (
    ADD_PARAMETER,
    MOVE,
    REMOVE_PARAMETER,
    RENAME,
    Outcome,
)

TIMEOUT = 900


def available():
    if shutil.which("go") is None:
        return "go is not on PATH"
    return None


def _environment():
    """The workspace's own Go environment: modules download as its go
    command would fetch them."""
    environment = dict(os.environ)
    environment.pop("GOROOT", None)
    environment.setdefault("GOFLAGS", "-mod=mod")
    environment["GOTELEMETRY"] = "off"
    return environment


def _program(name):
    from .facts import build

    directory = resources.files(__package__).joinpath("native", name)
    if name == "gopls":
        return build(
            shutil.which("go"),
            program="gopls",
            package="golang.org/x/tools/gopls",
            directory=directory,
        )[0]
    return build(shutil.which("go"), program=name, directory=directory)[0]


def _position(root, file, line, name):
    """``file:line:column`` (column in bytes, from 1) of ``name`` on
    ``line``, as gopls takes a location; None when it is not there."""
    lines = (Path(root) / file).read_text(encoding="utf-8").split("\n")
    if not line:
        return None
    # The graph may give the line a declaration's doc comment starts on.
    for at in range(max(line, 1), min(len(lines), line + 20) + 1):
        found = re.search(rf"(?<![\w]){re.escape(name)}(?![\w])", lines[at - 1])
        if found and not lines[at - 1].lstrip().startswith("//"):
            column = len(lines[at - 1][: found.start()].encode("utf-8")) + 1
            return f"{Path(root).resolve() / file}:{at}:{column}"
    return None


def _gopls(root, *args):
    return subprocess.run(
        [str(_program("gopls")), *args],
        cwd=str(root),
        env=_environment(),
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        check=False,
    )


def _parameter_line(root, file, line, name, parameter):
    """(line, location) of ``parameter``'s name in the parameter list of
    the function named ``name`` on ``line``: the list may run over several
    lines."""
    lines = (Path(root) / file).read_text(encoding="utf-8").split("\n")
    depth, began = 0, False
    for number in range(line, min(len(lines), line + 60) + 1):
        text = lines[number - 1]
        start = text.find(name) + len(name) if number == line else 0
        for i in range(start, len(text)):
            ch = text[i]
            if ch == "(":
                depth += 1
                began = True
            elif ch == ")":
                depth -= 1
                if began and depth == 0:
                    return None
            elif began and depth >= 1:
                found = re.match(rf"{re.escape(parameter)}(?![\w])", text[i:])
                if found and (i == 0 or not re.match(r"[\w.]", text[i - 1])):
                    column = len(text[:i].encode("utf-8")) + 1
                    return f"{Path(root).resolve() / file}:{number}:{column}"
    return None


_MODULE_FILES = frozenset({"go.mod", "go.sum", "go.work", "go.work.sum"})
_SKIPPED = frozenset({".git", "node_modules", "vendor", "testdata"})


def _module_files(root):
    """The workspace's module files and their bytes. Loading packages with
    ``-mod=mod`` may tidy them; an edit never means to, so they are put
    back afterwards."""
    found = {}
    for folder, folders, files in os.walk(root):
        folders[:] = [f for f in folders if f not in _SKIPPED]
        for name in _MODULE_FILES.intersection(files):
            path = Path(folder) / name
            found[path] = path.read_bytes()
    return found


def edit(root, request):
    root = Path(root)
    before = _module_files(root)
    try:
        return _edit(root, request)
    finally:
        for path, data in _module_files(root).items():
            if path not in before:
                path.unlink()
            elif data != before[path]:
                path.write_bytes(before[path])


def _edit(root, request):
    if not (root / request.file).is_file():
        return Outcome(False, f"{request.file} does not exist")
    short = request.name.rsplit(".", 1)[-1] if request.name else None
    if request.op == RENAME:
        where = _position(root, request.file, request.line, short)
        if where is None:
            return Outcome(False, f"{request.name} is not on line {request.line}")
        run = _gopls(root, "rename", "-w", where, request.new_name)
        if run.returncode == 0:
            return Outcome(True)
        if "has errors" not in run.stderr:
            return Outcome(False, f"gopls: {run.stderr.strip()}")
        # gopls renames only in a workspace that type-checks; the helper
        # renames from what the checker could type and says what it could
        # not.
        return _helper(root, request)
    if request.op == REMOVE_PARAMETER:
        where = _parameter_line(
            root, request.file, request.line, short, request.parameter.name
        )
        if where is None:
            return Outcome(
                False, f"{request.name} has no parameter {request.parameter.name}"
            )
        kind = "-kind=refactor.rewrite.removeUnusedParam"
        offered = _gopls(root, "codeaction", kind, where)
        if offered.returncode != 0 or not offered.stdout.strip():
            return Outcome(
                False,
                f"{request.name} still uses {request.parameter.name}; gopls "
                "removes only parameters the body does not use",
            )
        run = _gopls(root, "codeaction", kind, "-exec", "-write", where)
        if run.returncode != 0:
            return Outcome(False, f"gopls: {run.stderr.strip()}")
        return Outcome(True)
    return _helper(root, request)


def _helper(root, request):
    p = request.parameter
    payload = {
        "op": request.op,
        "root": str(root.resolve()),
        "file": request.file,
        "line": request.line or 0,
        "name": request.name or "",
        "destination": request.destination or "",
        "new_name": request.new_name or "",
        "parameter": {
            "name": p.name if p else "",
            "type": (p.type or "") if p else "",
            "value": p.value if p else None,
            "index": p.index if p else None,
            "values": [
                {"file": v.file, "first": v.first, "last": v.last, "value": v.value}
                for v in (p.values if p else ())
            ],
        },
    }
    if request.op == MOVE and request.name is None:
        return Outcome(
            False,
            "moving a whole Go file changes its package or nothing; move "
            "its declarations instead",
        )
    run = subprocess.run(
        [str(_program("gorefactor"))],
        input=json.dumps(payload),
        cwd=str(root),
        env=_environment(),
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        check=False,
    )
    try:
        answer = json.loads(run.stdout)
    except ValueError:
        return Outcome(False, f"gorefactor failed: {run.stderr.strip()[-500:]}")
    if answer.get("error"):
        return Outcome(False, answer["error"], answer.get("notes") or [])
    for name, text in (answer.get("files") or {}).items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return Outcome(True, notes=answer.get("notes") or [])


ENGINE = RefactorEngine(
    tool="gopls",
    suffixes=(".go",),
    operations=frozenset({RENAME, ADD_PARAMETER, REMOVE_PARAMETER, MOVE}),
    edit=lambda root, request: edit(root, request),
    available=available,
)
