"""The TypeScript checker's view of what a class implements.

scip-typescript records an implementation only when a class's ``implements``
clause names an interface or class itself. A clause naming a type alias, a
mapped type or a utility type over the interface (``implements
WithTraceContext<Server>``, ``Partial<Server>``) records nothing, though
the checker gives the class the interface's members: a mapped type over
``keyof T`` keeps the declarations of ``T``'s members.
``native/tsmodules/implements.js`` asks the checker for the members each
``implements`` type gives a class, and pairs each class method with the
members of its name. Nothing is emitted.

A class can also implement an interface without naming it: TypeScript's
types are structural, so a class value converted to an interface (passed
as an argument, returned, assigned or put in a literal where the checker
expects the interface) is one. The helper reads those conversions too, and
pairs the class's methods with the interface's members the same way.

And a call through a property the checker gives an object literal's
property holding a function (``bindActionCreators({patchChannel})`` read
back through mapped types as ``props.actions.patchChannel(...)``) runs that
function: the helper reports the call's span and the function
("property_call").
"""

from dataclasses import dataclass
import json
import os
from pathlib import Path
import posixpath

from .callgraph import run_node
from .modules import locate_typescript
from .receivers import Site, _site

_HELPER = Path(__file__).with_name("native") / "tsmodules" / "implements.js"


@dataclass(frozen=True)
class Implemented:
    """A class method (``file``, 1-based ``line``, UTF-16 ``character`` of
    its name) and the member it implements."""

    file: str
    line: int
    character: int
    name: str
    base: Site
    # "implements" (an implements clause), "conversion" (a class value
    # converted to the type where the checker expects it) or "provider" (a
    # dependency injection provider's class, injected by its token where
    # the type is declared), or "property_call" (``file``, ``line`` and
    # ``character`` start a call through a property holding the function
    # ``base`` names; ``end_line`` and ``end_character`` end it).
    kind: str = "implements"
    end_line: int | None = None
    end_character: int | None = None


def implemented_members(root, files, environ=None, timeout=1800, conversions=()):
    """The checker's (class method, implemented member) pairs of the
    classes in ``files`` (workspace-relative), and of the class values
    ``conversions`` (workspace-relative) converts to interfaces. Raises
    ``TypeScriptUnavailable`` without the pinned compiler."""
    files = sorted(set(files))
    conversions = sorted(set(conversions))
    if not files and not conversions:
        return []
    node, typescript = locate_typescript(environ)
    root = Path(root).resolve()
    from deepthought.analysis.tools.scip.indexers import typescript_environment

    completed = run_node(
        [node, str(_HELPER), typescript],
        env=typescript_environment(),
        input=json.dumps(
            {
                "root": str(root),
                "files": files,
                "conversions": conversions,
                "packages": workspace_packages(root),
            }
        ),
        capture_output=True,
        text=True,
        timeout=timeout,
        cwd=root,
    )
    if completed.returncode:
        raise RuntimeError("TypeScript checker failed: " + completed.stderr)
    return [
        Implemented(
            row["file"],
            row["line"] + 1,
            row["character"],
            row["name"],
            _site(root, row["base"]),
            row.get("kind", "implements"),
            row["end_line"] + 1 if "end_line" in row else None,
            row.get("end_character"),
        )
        for row in map(json.loads, filter(None, completed.stdout.split("\n")))
    ]


_SKIPPED = {"node_modules", "bower_components"}
_SOURCES = (".ts", ".tsx", "/index.ts", "/index.tsx")


def workspace_packages(root):
    """{name: {"dir", "entry", "out", "source"}} of the repository's own
    package.json files (workspace-relative), each with its source entry
    file and its tsconfig.json's outDir and rootDir: an import of the
    package resolves there when it is not installed or not built. A name
    two package.json files carry is left out."""
    from deepthought.analysis.tools.data_contracts.tables import read_tsconfig_out

    root = Path(root)
    found, seen = {}, set()
    for directory, names, filenames in os.walk(root):
        names[:] = sorted(
            n for n in names if n not in _SKIPPED and not n.startswith(".")
        )
        if "package.json" not in filenames:
            continue
        here = Path(directory)
        relative = here.relative_to(root).as_posix()
        relative = "" if relative == "." else relative
        try:
            manifest = json.loads((here / "package.json").read_text("utf-8"))
        except (OSError, ValueError):
            continue
        name = manifest.get("name") if isinstance(manifest, dict) else None
        if not isinstance(name, str) or not name:
            continue
        if name in seen:
            found.pop(name, None)
            continue
        seen.add(name)
        out = source = None
        config = here / "tsconfig.json"
        if config.is_file():
            text = config.read_bytes()
            pair = read_tsconfig_out(posixpath.join(relative, "tsconfig.json"), text)
            if pair is not None:
                out, source = pair
            else:
                # No rootDir: the compiler takes the common directory of
                # the sources, which is ``src`` when the package has one.
                out = _out_dir(relative, text)
                if out is not None and (here / "src").is_dir():
                    source = posixpath.join(relative, "src") if relative else "src"
                else:
                    out = None
        entry = None
        for key in ("types", "typings", "main"):
            value = manifest.get(key)
            if isinstance(value, str) and value:
                entry = _source(
                    root,
                    posixpath.normpath(posixpath.join(relative, value)),
                    out,
                    source,
                )
                if entry:
                    break
        if entry is None:
            for candidate in ("src/index", "index"):
                entry = _source(root, posixpath.join(relative, candidate), None, None)
                if entry:
                    break
        found[name] = {"dir": relative, "entry": entry, "out": out, "source": source}
    return found


def _source(root, path, out, source):
    """The TypeScript source of an entry point (workspace-relative), its
    build output mapped back to ``source`` when it is under ``out``."""
    if out and source and (path == out or path.startswith(out + "/")):
        path = source + path[len(out) :]
    for suffix in (".d.ts", ".js", ".ts", ".tsx"):
        if path.endswith(suffix):
            path = path[: -len(suffix)]
            break
    for extension in _SOURCES:
        if (Path(root) / (path + extension)).is_file():
            return path + extension
    return None


def _out_dir(relative, text):
    """A tsconfig's own ``compilerOptions.outDir``, workspace-relative."""
    from deepthought.analysis.tools.data_contracts.tables import _strip_jsonc

    try:
        config = json.loads(_strip_jsonc(text.decode("utf-8", "replace")))
        out = config["compilerOptions"]["outDir"]
    except (ValueError, KeyError, TypeError):
        return None
    if not isinstance(out, str) or not out:
        return None
    joined = posixpath.normpath(posixpath.join(relative, out))
    return None if joined.startswith("..") else joined
