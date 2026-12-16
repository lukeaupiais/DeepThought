"""TypeScript's and JavaScript's refactoring engine for the refactor tool:
the TypeScript language service.

The language service is the engine behind the editor refactorings of VS
Code and other editors. ``native/tsrefactor`` drives it over the
repository's programs: renames through findRenameLocations, file moves
through getEditsForFileRename (every import follows), declaration moves
through the "Move to file" refactoring, and parameters added or removed
in the declaration, its implementations and every call findReferences
finds. It runs with the pinned compiler the engine already installs.
"""

import json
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

from .facts import TypeScriptMissing, node, typescript

TIMEOUT = 900
SUFFIXES = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")


def available():
    try:
        node()
    except TypeScriptMissing as error:
        return str(error)
    return None


def edit(root, request):
    root = Path(root)
    if not (root / request.file).is_file():
        return Outcome(False, f"{request.file} does not exist")
    p = request.parameter
    payload = {
        "op": request.op,
        "root": str(root.resolve()),
        "file": request.file,
        "line": request.line,
        "name": request.name,
        "new_name": request.new_name,
        "destination": request.destination,
        "parameter": None
        if p is None
        else {
            "name": p.name,
            "type": p.type,
            "default": p.default,
            "value": p.value,
            "index": p.index,
            "values": [
                {"file": v.file, "first": v.first, "last": v.last, "value": v.value}
                for v in p.values
            ],
        },
    }
    try:
        compiler = typescript()
    except TypeScriptMissing as error:
        return Outcome(False, str(error))
    script = resources.files(__package__).joinpath("native/tsrefactor/main.js")
    with resources.as_file(script) as path:
        run = subprocess.run(
            [node(), str(path), str(compiler)],
            input=json.dumps(payload),
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=TIMEOUT,
            check=False,
        )
    try:
        answer = json.loads(run.stdout)
    except ValueError:
        return Outcome(False, f"tsrefactor failed: {run.stderr.strip()[-500:]}")
    if answer.get("error"):
        return Outcome(False, answer["error"])
    for name, text in (answer.get("files") or {}).items():
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    for old, new in answer.get("moved") or ():
        (root / new).parent.mkdir(parents=True, exist_ok=True)
        (root / old).rename(root / new)
    return Outcome(True, notes=sorted(set(answer.get("notes") or ())))


ENGINE = RefactorEngine(
    tool="typescript language service",
    suffixes=SUFFIXES,
    operations=frozenset({RENAME, ADD_PARAMETER, REMOVE_PARAMETER, MOVE}),
    edit=lambda root, request: edit(root, request),
    available=available,
)
