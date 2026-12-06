"""Environment variables an installed library reads in its own code.

A Python or JavaScript library can read the process environment itself: a
cloud client reads its emulator's address, an SDK its key or region. A call
into such a library depends on that variable as much as a lookup the
repository writes. While an index's installed packages are still on disk
(``deepthought.indexers.run_indexer``), the packages the index's symbols
name are read here for lookups of a constant name:

* Python: ``os.environ.get(N)``, ``os.environ[N]``, ``os.getenv(N)``,
  ``environ.get(N)`` / ``getenv(N)`` imported from ``os``, where ``N`` is a
  string literal or a module-level string constant of the package;
* JavaScript: ``process.env.N``, ``process.env["N"]``.

Packages are named as the indexer names them in its symbols (scip-python
the installed distribution, scip-typescript the npm package), so a call's
symbol finds its package's reads. Test files of a package are not read.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

# Each package's reads are capped: a bundled package can read hundreds of
# variables, and only those a deployment sets are kept later.
_FILE_BYTES = 2_000_000
_TEST_PARTS = {"test", "tests", "testing", "__tests__", "spec", "examples"}

_JS_SUFFIXES = {".js", ".cjs", ".mjs"}
_JS_READ = re.compile(
    rb"""process\.env(?:\.([A-Za-z_$][\w$]*)|\[\s*(['"])([^'"\\\n]+)\2\s*\])"""
)
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")


def _normalized(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def symbol_package(symbol):
    """(manager, package) of a SCIP global symbol, or None for a local one.

    A symbol is ``scheme manager package version descriptors``; a space
    inside a field is written twice."""
    if not symbol or symbol.startswith("local "):
        return None
    fields, current, i = [], [], 0
    while i < len(symbol) and len(fields) < 4:
        ch = symbol[i]
        if ch == " ":
            if symbol[i + 1 : i + 2] == " ":
                current.append(" ")
                i += 2
                continue
            fields.append("".join(current))
            current = []
        else:
            current.append(ch)
        i += 1
    if len(fields) < 3 or fields[2] in {"", "."}:
        return None
    return fields[1], fields[2]


def _descriptors(symbol):
    """The descriptors of a global symbol (what follows its version)."""
    i, spaces = 0, 0
    while i < len(symbol) and spaces < 4:
        if symbol[i] == " ":
            if symbol[i + 1 : i + 2] == " ":
                i += 2
                continue
            spaces += 1
        i += 1
    return symbol[i:]


def _namespace(descriptors):
    """The leading namespace descriptors (``a/``, `` `a.b`/ ``) joined by
    ``/``, backticks removed."""
    parts, i = [], 0
    while i < len(descriptors):
        if descriptors[i] == "`":
            end = i + 1
            while end < len(descriptors):
                if descriptors[end] == "`":
                    if descriptors[end + 1 : end + 2] == "`":
                        end += 2
                        continue
                    break
                end += 1
            name, after = descriptors[i + 1 : end].replace("``", "`"), end + 1
        else:
            match = re.match(r"[\w$+\-]*", descriptors[i:])
            name, after = match.group(0), i + match.end()
        if descriptors[after : after + 1] != "/":
            break
        parts.append(name)
        i = after + 1
    return "/".join(parts)


def symbol_directory(manager, package, symbol):
    """The directory, as library reads name their places (``where``), of
    the file declaring a package's symbol: a Python module's package
    (``a.b.c`` -> ``a/b``), a JavaScript file's folder under the package.
    None when the symbol names no file."""
    namespace = _namespace(_descriptors(symbol))
    if not namespace:
        return None
    if manager == "python":
        return namespace.rpartition(".")[0].replace(".", "/")
    folder = namespace.rpartition("/")[0]
    return f"{package}/{folder}" if folder else package


def under(where, directory):
    """Whether a read's place (``path:line``) is in ``directory`` or below."""
    folder = where.rpartition(":")[0].rpartition("/")[0]
    return not directory or folder == directory or folder.startswith(directory + "/")


def referenced_packages(index):
    """{manager: {package}} the occurrences of a parsed SCIP index name."""
    found = {}
    for document in index.documents:
        for occurrence in document.occurrences:
            named = symbol_package(occurrence.symbol)
            if named is not None:
                found.setdefault(named[0], set()).add(named[1])
    return found


def _test_path(parts):
    return any(
        p in _TEST_PARTS or p.startswith("test_") or p.endswith("_test.py")
        for p in parts
    )


def _python_constants(tree):
    """String constants a module or its classes bind (``ACCESS_KEY =
    "..."`` in a class body is read as ``self.ACCESS_KEY``)."""
    names = {}
    body = list(tree.body)
    body += [n for c in tree.body if isinstance(c, ast.ClassDef) for n in c.body]
    for node in body:
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        ):
            names[node.targets[0].id] = node.value.value
    return names


def _python_lookups(tree):
    """(name node, line) of each environment lookup in a parsed file."""
    # Bare names count only when imported from os: a WSGI application's
    # ``environ`` is the request's.
    environ_names, getenv_names = set(), set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "os":
            for alias in node.names:
                if alias.name == "environ":
                    environ_names.add(alias.asname or "environ")
                elif alias.name == "getenv":
                    getenv_names.add(alias.asname or "getenv")

    def is_environ(node):
        return (
            isinstance(node, ast.Attribute)
            and node.attr == "environ"
            and isinstance(node.value, ast.Name)
            and node.value.id == "os"
        ) or (isinstance(node, ast.Name) and node.id in environ_names)

    for node in ast.walk(tree):
        if isinstance(node, ast.Subscript) and is_environ(node.value):
            yield node.slice, node.lineno
        elif isinstance(node, ast.Call) and node.args:
            function = node.func
            if (
                isinstance(function, ast.Attribute)
                and function.attr == "get"
                and is_environ(function.value)
            ) or (
                (
                    isinstance(function, ast.Attribute)
                    and function.attr == "getenv"
                    and isinstance(function.value, ast.Name)
                    and function.value.id == "os"
                )
                or (isinstance(function, ast.Name) and function.id in getenv_names)
            ):
                yield node.args[0], node.lineno


def python_reads(files, root):
    """[(name, "path:line")] of the lookups in the Python ``files`` (paths
    shown relative to ``root``); a name held in a constant is the package's
    constant of that name when all its files agree on its value."""
    parsed, constants = [], {}
    for path in files:
        try:
            content = path.read_bytes()
        except OSError:
            continue
        if len(content) > _FILE_BYTES or (
            b"environ" not in content and b"getenv" not in content
        ):
            if b"=" in content and len(content) <= _FILE_BYTES:
                # Constants may still name a variable another file reads.
                try:
                    tree = ast.parse(content)
                except (SyntaxError, ValueError, RecursionError):
                    continue
                for name, value in _python_constants(tree).items():
                    constants.setdefault(name, set()).add(value)
            continue
        try:
            tree = ast.parse(content)
        except (SyntaxError, ValueError, RecursionError):
            continue
        for name, value in _python_constants(tree).items():
            constants.setdefault(name, set()).add(value)
        parsed.append((path, tree))
    found = set()
    for path, tree in parsed:
        at = path.relative_to(root).as_posix()
        for argument, line in _python_lookups(tree):
            value = None
            if isinstance(argument, ast.Constant) and isinstance(argument.value, str):
                value = argument.value
            else:
                name = (
                    argument.id
                    if isinstance(argument, ast.Name)
                    else argument.attr
                    if isinstance(argument, ast.Attribute)
                    else None
                )
                values = constants.get(name, ())
                if len(values) == 1:
                    value = next(iter(values))
            if value and _NAME.match(value):
                found.add((value, f"{at}:{line}"))
    return sorted(found)


def javascript_reads(files, root):
    """[(name, "path:line")] of the ``process.env`` lookups in ``files``."""
    found = set()
    for path in files:
        try:
            content = path.read_bytes()
        except OSError:
            continue
        if len(content) > _FILE_BYTES or b"process.env" not in content:
            continue
        at = path.relative_to(root).as_posix()
        for match in _JS_READ.finditer(content):
            name = (match.group(1) or match.group(3)).decode("utf-8", "replace")
            if _NAME.match(name):
                line = content.count(b"\n", 0, match.start()) + 1
                found.add((name, f"{at}:{line}"))
    return sorted(found)


def _first_per_name(reads):
    """The first place each name is read in each folder."""
    kept = {}
    for name, at in reads:
        kept.setdefault((name, at.rpartition(":")[0].rpartition("/")[0]), at)
    return sorted([name, at] for (name, _), at in kept.items())


def python_package_env(site, packages):
    """{distribution: [[name, at]]} for the installed distributions in
    ``site`` the index names (``packages``, scip-python's names), each read
    once at its first place."""
    from importlib import metadata

    wanted = {_normalized(p): p for p in packages}
    site = Path(site)
    found = {}
    if not wanted or not site.is_dir():
        return found
    for distribution in metadata.distributions(path=[str(site)]):
        name = distribution.metadata.get("Name") or ""
        named = wanted.get(_normalized(name))
        if named is None or named in found:
            continue
        files = sorted(
            site / f
            for f in distribution.files or ()
            if f.suffix == ".py" and ".." not in f.parts and not _test_path(f.parts[1:])
        )
        reads = _first_per_name(python_reads(files, site))
        if reads:
            found[named] = reads
    return found


def _package_directory(name, directories):
    for directory in directories:
        modules = Path(directory) / "node_modules"
        if (modules / name).is_dir():
            return modules
    return None


def javascript_package_env(directories, packages):
    """{package: [[name, at]]} for the npm ``packages`` the index names,
    found in the first of ``directories`` whose node_modules holds them."""
    found = {}
    for name in sorted(packages):
        if name.startswith("@types/"):
            continue
        modules = _package_directory(name, directories)
        if modules is None:
            continue
        directory = modules / name
        files = []
        for path in sorted(directory.rglob("*")):
            relative = path.relative_to(directory).parts
            if (
                "node_modules" in relative
                or _test_path(relative)
                or path.suffix not in _JS_SUFFIXES
                or not path.is_file()
            ):
                continue
            files.append(path)
        reads = _first_per_name(javascript_reads(files, modules))
        if reads:
            found[name] = reads
    return found
