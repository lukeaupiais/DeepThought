"""Folders a server serves as static files, read from the calls that serve
them as each library documents them:

- Express and Connect: ``express.static(dir)`` and ``serveStatic(dir)``
  (``serve-static``); Koa: ``serve(dir)`` (``koa-static``); the directory
  relative to the process's working directory (the server's package), or
  built with ``path.join``/``path.resolve`` from ``__dirname`` or
  ``process.cwd()``.
- Starlette and FastAPI: ``StaticFiles(directory=dir)``; Flask: the
  ``static_folder`` of ``Flask(import_name, ...)``, ``static`` by default,
  relative to the directory of the module making the app. A directory
  built with ``os.path.join``/``os.path.dirname``/``pathlib.Path`` from
  ``__file__`` is read too.
- Go: ``http.FileServer(http.Dir(dir))`` of ``net/http``.

The library is the one the file imports under the called name. A relative
directory is looked up in the server's project, then beside the server
file; the first that exists on disk is taken, else none. A page served
from such a folder sends a request with no host to the server serving it
(``resolve.resolve_requests``, ``origins``).
"""

from pathlib import PurePosixPath
import posixpath

from ..values.folding import Folder, text
from .http import PLACEHOLDER
from .web import _js_modules, _python_imports

# Functions serving a folder: default exports, and express.static taken
# by name from the module.
_JS_SERVES = ("serve-static", "koa-static", "express.static")
_PY_STATIC = ("starlette.staticfiles.StaticFiles", "fastapi.staticfiles.StaticFiles")
_FLASK = ("flask.Flask",)


def _walk(node):
    stack = [node]
    while stack:
        current = stack.pop()
        yield current
        stack.extend(reversed(current.children))


def _arguments(call):
    arguments = call.child_by_field_name("arguments")
    return [
        c
        for c in (arguments.named_children if arguments is not None else ())
        if c.type != "comment"
    ]


def _literal(folder, node):
    value = folder.evaluate(node)
    return None if value is None or PLACEHOLDER in value else value


class _Reader:
    def __init__(self, file, language, tree, content, externals=None):
        self.file = file
        self.language = language
        self.content = content
        self.root = tree.root_node
        self.folder = Folder(language, self.root, content, externals)
        self.directory = posixpath.dirname(file)

    # A directory: ("file", path) beside the file, ("cwd", path) from the
    # working directory, or None when not read.
    def js_directory(self, node, modules):
        if node.type == "call_expression":
            callee = node.child_by_field_name("function")
            if callee is not None and callee.type == "member_expression":
                owner = text(callee.child_by_field_name("object"), self.content)
                method = text(callee.child_by_field_name("property"), self.content)
                if modules.get(owner) in ("path", "node:path") and method in (
                    "join",
                    "resolve",
                ):
                    parts = _arguments(node)
                    if not parts:
                        return None
                    head = parts[0]
                    rest = []
                    for part in parts[1:]:
                        value = _literal(self.folder, part)
                        if value is None:
                            return None
                        rest.append(value)
                    if head.type == "identifier" and text(head, self.content) == (
                        "__dirname"
                    ):
                        return ("file", posixpath.join(".", *rest))
                    if text(head, self.content) == "process.cwd()":
                        return ("cwd", posixpath.join(".", *rest))
                    first = _literal(self.folder, head)
                    if first is None or first.startswith("/"):
                        return None
                    return ("cwd", posixpath.join(first, *rest))
        value = _literal(self.folder, node)
        if value is None or value.startswith("/"):
            return None
        return ("cwd", value)

    def javascript(self):
        if b"static" not in self.content and b"serve" not in self.content:
            return []
        modules = _js_modules(self.root, self.content)
        found = []
        for node in _walk(self.root):
            if node.type != "call_expression":
                continue
            callee = node.child_by_field_name("function")
            if callee is None:
                continue
            if callee.type == "member_expression":
                owner = text(callee.child_by_field_name("object"), self.content)
                method = text(callee.child_by_field_name("property"), self.content)
                if modules.get(owner) != "express" or method != "static":
                    continue
            elif callee.type == "identifier":
                if modules.get(text(callee, self.content)) not in _JS_SERVES:
                    continue
            else:
                continue
            arguments = _arguments(node)
            if arguments:
                directory = self.js_directory(arguments[0], modules)
                if directory is not None:
                    found.append(directory)
        return found

    def py_directory(self, node, imports):
        """("file", path) for a path built from ``__file__``, ("cwd", path)
        for a relative text, else None."""
        if node is None:
            return None
        if node.type == "string":
            value = _literal(self.folder, node)
            if value is None or value.startswith("/"):
                return None
            return ("cwd", value)
        if node.type == "call" and self._dotted(node, imports) in (
            "os.path.join",
            "posixpath.join",
        ):
            parts = _arguments(node)
            if not parts:
                return None
            head = self._file_dir(parts[0], imports)
            if head is None:
                return None
            rest = [_literal(self.folder, p) for p in parts[1:]]
            if any(r is None for r in rest):
                return None
            return ("file", posixpath.join(head, *rest))
        if (
            node.type == "binary_operator"
            and text(node.child_by_field_name("operator"), self.content) == "/"
        ):
            head = self._file_dir(node.child_by_field_name("left"), imports)
            tail = _literal(self.folder, node.child_by_field_name("right"))
            if head is None or tail is None:
                return None
            return ("file", posixpath.join(head, tail))
        head = self._file_dir(node, imports)
        return ("file", head) if head is not None else None

    def _dotted(self, call, imports):
        function = call.child_by_field_name("function")
        if function is None:
            return None
        written = text(function, self.content)
        first, _, rest = written.partition(".")
        origin = imports.get(first)
        if origin is None:
            return None
        return origin + ("." + rest if rest else "")

    def _file_dir(self, node, imports):
        """ "." for the directory of this file as written from ``__file__``
        (``os.path.dirname(os.path.abspath(__file__))``,
        ``Path(__file__).resolve().parent``), else None."""
        if node is None:
            return None
        written = text(node, self.content).replace(" ", "")
        for path in ("os.path", "posixpath"):
            for inner in (
                "__file__",
                f"{path}.abspath(__file__)",
                f"{path}.realpath(__file__)",
            ):
                if written == f"{path}.dirname({inner})" and imports.get(
                    path.split(".")[0]
                ) in ("os", "posixpath"):
                    return "."
        for suffix in (".parent", ".resolve().parent", ".absolute().parent"):
            for name, origin in imports.items():
                if origin == "pathlib.Path" and written == f"{name}(__file__){suffix}":
                    return "."
        return None

    def python(self):
        if b"StaticFiles" not in self.content and b"Flask" not in self.content:
            return []
        imports = _python_imports(self.root, self.content)
        found = []
        for node in _walk(self.root):
            if node.type != "call":
                continue
            called = self._dotted(node, imports)
            if called in _PY_STATIC:
                for argument in _arguments(node):
                    if (
                        argument.type == "keyword_argument"
                        and text(argument.child_by_field_name("name"), self.content)
                        == "directory"
                    ):
                        directory = self.py_directory(
                            argument.child_by_field_name("value"), imports
                        )
                        if directory is not None:
                            found.append(directory)
            elif called in _FLASK:
                folder = ("file", "static")
                for argument in _arguments(node):
                    if (
                        argument.type == "keyword_argument"
                        and text(argument.child_by_field_name("name"), self.content)
                        == "static_folder"
                    ):
                        value = argument.child_by_field_name("value")
                        if value is not None and value.type == "none":
                            folder = None
                            continue
                        read = self.py_directory(value, imports)
                        # Relative to the app's root path, the module's
                        # directory.
                        folder = ("file", read[1]) if read is not None else None
                if folder is not None:
                    found.append(folder)
        return found

    def go(self):
        if b"FileServer" not in self.content or b'"net/http"' not in self.content:
            return []
        names = set()
        for node in _walk(self.root):
            if node.type == "import_spec":
                path = node.child_by_field_name("path")
                if path is not None and text(path, self.content).strip('"`') == (
                    "net/http"
                ):
                    alias = node.child_by_field_name("name")
                    names.add(
                        text(alias, self.content) if alias is not None else "http"
                    )
        found = []
        for node in _walk(self.root):
            if node.type != "call_expression":
                continue
            function = node.child_by_field_name("function")
            if function is None or function.type != "selector_expression":
                continue
            owner = text(function.child_by_field_name("operand"), self.content)
            if (
                owner not in names
                or text(function.child_by_field_name("field"), self.content)
                != "FileServer"
            ):
                continue
            arguments = _arguments(node)
            if not arguments or arguments[0].type != "call_expression":
                continue
            inner = arguments[0].child_by_field_name("function")
            if (
                inner is None
                or inner.type != "selector_expression"
                or text(inner.child_by_field_name("operand"), self.content) not in names
                or text(inner.child_by_field_name("field"), self.content) != "Dir"
            ):
                continue
            given = _arguments(arguments[0])
            if given:
                value = _literal(self.folder, given[0])
                if value is not None and not value.startswith("/"):
                    found.append(("cwd", value))
        return found


def static_folders(root, sources, project, externals=None):
    """{folder (repository-relative): server file} of the folders the
    servers in ``sources`` ((coverage, content, tree)) serve as static
    files, each found on disk (``project``: file -> project directory)."""
    found = {}
    for coverage, content, tree in sources:
        reader = _Reader(
            coverage.file,
            coverage.language,
            tree,
            content,
            externals(coverage.file)
            if externals is not None
            and coverage.language in ("javascript", "typescript")
            else None,
        )
        if coverage.language in ("javascript", "typescript"):
            directories = reader.javascript()
        elif coverage.language == "python":
            directories = reader.python()
        elif coverage.language == "go":
            directories = reader.go()
        else:
            continue
        for anchor, path in directories:
            bases = [reader.directory]
            if anchor == "cwd":
                own = project(coverage.file)
                bases = ([own] if own is not None else []) + bases
            for base in bases:
                candidate = posixpath.normpath(
                    posixpath.join(base if base not in (None, ".") else "", path)
                )
                if candidate.startswith("..") or candidate in (".", ""):
                    continue
                if (root / PurePosixPath(candidate)).is_dir():
                    found.setdefault(candidate, coverage.file)
                    break
    return found


def origins(folders, project):
    """file -> the project directory of the server serving it as a static
    file (``folders``: ``static_folders``), else None."""
    ordered = sorted(folders.items(), key=lambda item: -len(item[0]))

    def origin(file):
        for folder, server in ordered:
            if file.startswith(folder + "/"):
                return project(server)
        return None

    return origin
