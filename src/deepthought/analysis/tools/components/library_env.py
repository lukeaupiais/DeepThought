"""Environment variables the code of an installed library's symbol reads.

A Python or JavaScript library can read the process environment itself: a cloud
client reads its emulator's address, an SDK its key or region. A call into such
a library depends on that variable as much as a lookup the repository writes.
While an index's installed packages are still on disk
(``deepthought.analysis.tools.scip.indexers.run_indexer``), each package symbol
the index names gets the variables its code reads: those the file declaring it
reads when it loads, and those the function (a class's constructor) reaches
through calls inside the package (``_PythonPackage``, ``_JavascriptPackage``).
Lookups count with a constant name:

* Python: ``os.environ.get(N)``, ``os.environ[N]``, ``os.getenv(N)``,
  ``environ.get(N)`` / ``getenv(N)`` imported from ``os``, where ``N`` is a
  string literal or a module- or class-level string constant of the
  distribution;
* JavaScript: ``process.env.N``, ``process.env["N"]``.

Packages and symbols are named as the indexer names them (scip-python the
installed distribution, scip-typescript the npm package), so a reference's
symbol finds its reads. Test files of a package are not read.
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
    return _split(descriptors)[0]


def _split(descriptors):
    """(namespace, [(name, suffix)]) of a symbol's descriptors: the
    namespaces joined by ``/``, then each named descriptor with its suffix
    (``#`` type, ``().`` method, ``.`` term)."""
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
    names = []
    for match in _DESCRIPTOR.finditer(descriptors, i):
        names.append(
            (
                # An empty backticked name (``) is a name too.
                (
                    match.group(1) if match.group(1) is not None else match.group(2)
                ).replace("``", "`"),
                "()." if match.group(3).startswith("(") else match.group(3)[0],
            )
        )
    return "/".join(parts), names


_DESCRIPTOR = re.compile(r"(?:`((?:[^`]|``)*)`|([\w$<>-]+))(\([^)]*\)\.|#|\.|:|!)")


def symbol_key(symbol):
    """(manager, package, descriptors) of a global symbol: its identity
    whatever version of the package an index records."""
    named = symbol_package(symbol)
    if named is None:
        return None
    return (*named, _descriptors(symbol))


def referenced_symbols(index):
    """{manager: {package: {descriptors}}} of the global symbols the
    occurrences of a parsed SCIP index name."""
    found = {}
    for document in index.documents:
        for occurrence in document.occurrences:
            key = symbol_key(occurrence.symbol)
            if key is not None:
                found.setdefault(key[0], {}).setdefault(key[1], set()).add(key[2])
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
        target = (
            node.targets[0]
            if isinstance(node, ast.Assign) and len(node.targets) == 1
            else node.target
            if isinstance(node, ast.AnnAssign)
            else None
        )
        if (
            isinstance(target, ast.Name)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        ):
            names[target.id] = node.value.value
    return names


def _python_lookup_nodes(tree):
    """(name node, line, lookup node) of each environment lookup."""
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
        if (
            isinstance(node, ast.Subscript)
            and isinstance(node.ctx, ast.Load)
            and is_environ(node.value)
        ):
            yield node.slice, node.lineno, node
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
                yield node.args[0], node.lineno, node


def _constant_value(argument, constants):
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
        value = next(iter(values)) if len(values) == 1 else None
    return value if value and _NAME.match(value) else None


def _python_module(relative):
    parts = list(relative.with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


class _PythonFunction:
    __slots__ = ("calls", "reads")

    def __init__(self):
        self.calls, self.reads = [], []


def _module_statements(body):
    """A module's statements, those of its top-level ``if`` and ``try``
    blocks included (definitions made under a version or import check)."""
    for node in body:
        if isinstance(node, ast.If) and _type_checking(node.test):
            # typing.TYPE_CHECKING is False when the code runs.
            yield from _module_statements(node.orelse)
        elif isinstance(node, (ast.If, ast.Try)):
            yield from _module_statements(
                [
                    *node.body,
                    *node.orelse,
                    *getattr(node, "finalbody", ()),
                    *(n for h in getattr(node, "handlers", ()) for n in h.body),
                ]
            )
        else:
            yield node


def _type_checking(test):
    return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (
        isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"
    )


_DEFINITIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)


def _own_nodes(statements):
    """The nodes of ``statements`` that run when they do: a class body's
    statements, not the bodies of the functions and lambdas they define."""
    stack = [n for n in statements if not isinstance(n, _DEFINITIONS)]
    stack += [
        n
        for c in statements
        if isinstance(c, ast.ClassDef)
        for n in c.body
        if not isinstance(n, _DEFINITIONS)
    ]
    while stack:
        node = stack.pop()
        yield node
        for child in ast.iter_child_nodes(node):
            if not isinstance(child, _DEFINITIONS):
                stack.append(child)


class _PythonPackage:
    """The functions of one installed distribution: the variables each reads
    and the calls it makes, so a symbol's reads are those its function (or
    a class's constructor) reaches inside the distribution, plus what its
    module reads when it is imported.

    A call ``f()`` goes to the ``f`` its module defines or imports from
    the distribution; ``self.m()``, ``cls.m()`` and ``super().m()`` to the
    method of the class or one of its bases; ``module.f()`` to that
    module's function. A method of any other receiver, whose type is not
    known here, is not followed. Calling a class runs its ``__init__``,
    ``__new__`` and ``__post_init__``; a module-level name bound to an
    expression (``init = wrap(_init)``) runs the functions it names."""

    _CONSTRUCTORS = ("__init__", "__new__", "__post_init__")

    def __init__(self, files, root):
        self.root = root
        self.functions = {}  # (module, class or None, name) -> _PythonFunction
        self.module_reads = {}  # module -> [(name, at)]
        self.classes = {}  # (module, name) -> [base expressions]
        self.imports = {}  # module -> {local name: (module, name or None)}
        self.methods = {}  # name -> [(module, class, name)]
        # module -> {name: [names its module-level value refers to]}
        self.aliases = {}
        self.star = {}  # module -> [modules it imports * from]
        trees, constants = [], {}
        for path in files:
            try:
                content = path.read_bytes()
            except OSError:
                continue
            if len(content) > _FILE_BYTES:
                continue
            try:
                tree = ast.parse(content)
            except (SyntaxError, ValueError, RecursionError):
                continue
            for name, value in _python_constants(tree).items():
                constants.setdefault(name, set()).add(value)
            trees.append((path, tree))
        for path, tree in trees:
            self._add(path, tree, constants)

    def _reads(self, nodes, lookups, at, constants):
        found = []
        for node in nodes:
            argument = lookups.get(id(node))
            if argument is not None:
                value = _constant_value(argument, constants)
                if value:
                    found.append((value, f"{at}:{node.lineno}"))
        return found

    def _calls(self, nodes):
        calls = []
        for node in nodes:
            if not isinstance(node, ast.Call):
                continue
            function = node.func
            if isinstance(function, ast.Name):
                calls.append(("name", function.id, None))
            elif isinstance(function, ast.Attribute):
                receiver = function.value
                if isinstance(receiver, ast.Name):
                    kind = "self" if receiver.id in {"self", "cls"} else "on"
                    calls.append((kind, function.attr, receiver.id))
                elif (
                    isinstance(receiver, ast.Call)
                    and isinstance(receiver.func, ast.Name)
                    and receiver.func.id == "super"
                ):
                    calls.append(("super", function.attr, None))
                else:
                    calls.append(("on", function.attr, None))
        return calls

    def _add(self, path, tree, constants):
        relative = path.relative_to(self.root)
        module = _python_module(relative)
        at = relative.as_posix()
        lookups = {}
        for argument, line, node in _python_lookup_nodes(tree):
            lookups[id(node)] = argument
        imports = self.imports.setdefault(module, {})
        package = (
            module if relative.name == "__init__.py" else module.rpartition(".")[0]
        )
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.asname:
                        imports[alias.asname] = (alias.name, None)
                    else:
                        top = alias.name.partition(".")[0]
                        imports[top] = (top, None)
            elif isinstance(node, ast.ImportFrom):
                source = node.module or ""
                if node.level:
                    base = package.split(".") if package else []
                    base = (
                        base[: len(base) - (node.level - 1)] if node.level > 1 else base
                    )
                    source = ".".join([*base, *([source] if source else [])])
                for alias in node.names:
                    if alias.name == "*":
                        self.star.setdefault(module, []).append(source)
                    else:
                        imports[alias.asname or alias.name] = (source, alias.name)
        statements = list(_module_statements(tree.body))
        top_level = list(_own_nodes(statements))
        self.module_reads[module] = self._reads(top_level, lookups, at, constants)
        aliases = self.aliases.setdefault(module, {})
        for node in statements:
            if (
                isinstance(node, (ast.Assign, ast.AnnAssign))
                and node.value is not None
                and not isinstance(node.value, ast.Constant)
            ):
                targets = (
                    node.targets if isinstance(node, ast.Assign) else [node.target]
                )
                referred = [
                    n.id
                    for n in ast.walk(node.value)
                    if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)
                ]
                for target in targets:
                    if isinstance(target, ast.Name) and referred:
                        aliases.setdefault(target.id, []).extend(referred)

        def add_function(owner, function):
            nodes = list(ast.walk(function))
            entry = _PythonFunction()
            entry.reads = self._reads(nodes, lookups, at, constants)
            entry.calls = self._calls(nodes)
            key = (module, owner, function.name)
            self.functions[key] = entry
            if owner is not None:
                self.methods.setdefault(function.name, []).append(key)

        for node in statements:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                add_function(None, node)
            elif isinstance(node, ast.ClassDef):
                self.classes[(module, node.name)] = node.bases
                for item in node.body:
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        add_function(node.name, item)

    def _resolve_name(self, module, name, depth=0):
        """(module, name) a name of ``module`` stands for in the
        distribution, following its imports (``from x import name``)."""
        if (
            (module, None, name) in self.functions
            or (module, name) in self.classes
            or name in self.aliases.get(module, {})
        ):
            return module, name
        if depth > 8:
            return None
        imported = self.imports.get(module, {}).get(name)
        if imported is not None:
            if imported[1] is None:
                return None
            return self._resolve_name(imported[0], imported[1], depth + 1)
        for source in self.star.get(module, ()):
            found = self._resolve_name(source, name, depth + 1)
            if found is not None:
                return found
        return None

    def _named(self, module, name, seen=None):
        """The functions calling ``name`` in ``module`` runs: the function
        it names, a class's constructors, or what a module-level value
        bound to an expression (``init = wrap(_init)``) refers to."""
        seen = set() if seen is None else seen
        if (module, name) in seen:
            return []
        seen.add((module, name))
        resolved = self._resolve_name(module, name)
        if resolved is None:
            return []
        if resolved in self.classes:
            return self._constructors(*resolved)
        if (resolved[0], None, resolved[1]) in self.functions:
            return [(resolved[0], None, resolved[1])]
        found = []
        for referred in self.aliases.get(resolved[0], {}).get(resolved[1], ()):
            found += self._named(resolved[0], referred, seen)
        return found

    def _class_methods(self, module, cls, name, seen=None):
        """The method ``name`` of a class or, when it defines none, of its
        bases in the distribution."""
        seen = set() if seen is None else seen
        if (module, cls) in seen:
            return []
        seen.add((module, cls))
        if (module, cls, name) in self.functions:
            return [(module, cls, name)]
        found = []
        for base in self.classes.get((module, cls), ()):
            for base_module, base_name in self._bases(module, base):
                found += self._class_methods(base_module, base_name, name, seen)
        return found

    def _bases(self, module, base):
        if isinstance(base, ast.Name):
            resolved = self._resolve_name(module, base.id)
            return [resolved] if resolved and resolved in self.classes else []
        if isinstance(base, ast.Attribute) and isinstance(base.value, ast.Name):
            imported = self.imports.get(module, {}).get(base.value.id)
            if imported is not None:
                target = (
                    imported[0]
                    if imported[1] is None
                    else f"{imported[0]}.{imported[1]}"
                )
                resolved = self._resolve_name(target, base.attr)
                return [resolved] if resolved and resolved in self.classes else []
        return []

    def _targets(self, key, call):
        module, owner, _ = key
        kind, name, receiver = call
        if kind == "name":
            return self._named(module, name)
        if kind in {"self", "super"} and owner is not None:
            if kind == "self":
                return self._class_methods(module, owner, name)
            found = []
            for base in self.classes.get((module, owner), ()):
                for base_module, base_name in self._bases(module, base):
                    found += self._class_methods(base_module, base_name, name)
            return found
        if kind == "on" and receiver is not None:
            imported = self.imports.get(module, {}).get(receiver)
            if imported is not None:
                target = (
                    imported[0]
                    if imported[1] is None
                    else f"{imported[0]}.{imported[1]}"
                )
                if target in self.module_reads:
                    return self._named(target, name)
        # A method of a receiver whose type is not known is not followed.
        return []

    def _constructors(self, module, cls):
        found = []
        for name in self._CONSTRUCTORS:
            found += self._class_methods(module, cls, name)
        return found

    def entries(self, module, names):
        """The functions a symbol of ``module`` names: ``names`` are its
        descriptors (``[("Client", "#"), ("get", "().")]``)."""
        if not names:
            return []
        first, suffix = names[0]
        resolved = self._resolve_name(module, first)
        if resolved is None:
            return []
        if resolved in self.classes:
            if len(names) > 1 and names[1][1] == "().":
                return self._class_methods(*resolved, names[1][0])
            if len(names) == 1:
                return self._constructors(*resolved)
            return []
        if suffix in {"().", "#"} and len(names) == 1:
            # A name the type checker sees as a class (a stub under
            # ``if TYPE_CHECKING:``) that the module binds at run time to a
            # function, or a value naming one: calling it runs that.
            return self._named(module, first)
        return []

    def reads(self, module, names):
        """([(name, at)] its module reads when imported, [(name, at)] the
        symbol's function reaches)."""
        loaded, found = list(self.module_reads.get(module, ())), []
        stack, seen = self.entries(module, names), set()
        while stack:
            key = stack.pop()
            if key in seen:
                continue
            seen.add(key)
            function = self.functions.get(key)
            if function is None:
                continue
            found += function.reads
            for call in function.calls:
                stack.extend(self._targets(key, call))
        return loaded, found


_JS_FUNCTIONS = {
    "function_declaration",
    "generator_function_declaration",
    "function_expression",
    "function",
    "generator_function",
    "arrow_function",
    "method_definition",
}


def _js_text(node):
    return node.text.decode("utf-8", "replace") if node is not None else None


def _js_env_name(node):
    """The variable a ``process.env.N`` / ``process.env["N"]`` node reads."""
    if node.type == "member_expression":
        target, name = (
            node.child_by_field_name("object"),
            node.child_by_field_name("property"),
        )
    elif node.type == "subscript_expression":
        target, name = (
            node.child_by_field_name("object"),
            node.child_by_field_name("index"),
        )
        if name is None or name.type != "string":
            return None
    else:
        return None
    if (
        target is None
        or target.type != "member_expression"
        or _js_text(target.child_by_field_name("object")) != "process"
        or _js_text(target.child_by_field_name("property")) != "env"
        or name is None
    ):
        return None
    if node.type == "subscript_expression":
        # Only parents that read the value: not an assignment's target.
        text = _js_text(name)[1:-1]
    else:
        text = _js_text(name)
    parent = node.parent
    if (
        parent is not None
        and parent.type == "assignment_expression"
        and parent.child_by_field_name("left") == node
    ):
        return None
    return text if _NAME.match(text or "") else None


def _js_function_name(node):
    """The name a function node is called by: its own, the variable,
    property or object key it is assigned to; None when anonymous."""
    name = node.child_by_field_name("name")
    if name is not None and node.type != "function_expression":
        return _js_text(name)
    parent = node.parent
    if parent is None:
        return _js_text(name)
    if parent.type == "variable_declarator":
        return _js_text(parent.child_by_field_name("name"))
    if parent.type == "pair":
        key = parent.child_by_field_name("key")
        text = _js_text(key)
        return text.strip("'\"") if text else None
    if parent.type == "assignment_expression":
        left = parent.child_by_field_name("left")
        if left is not None and left.type == "member_expression":
            return _js_text(left.child_by_field_name("property"))
        return _js_text(left)
    return _js_text(name)


def _js_require(node):
    """The module a ``require("m")`` call or ``import`` names, else None."""
    if node is None:
        return None
    if node.type == "await_expression" and node.named_children:
        node = node.named_children[0]
    if node.type == "call_expression":
        callee = node.child_by_field_name("function")
        arguments = node.child_by_field_name("arguments")
        if (
            _js_text(callee) == "require"
            and arguments is not None
            and arguments.named_children
            and arguments.named_children[0].type == "string"
        ):
            return _js_text(arguments.named_children[0])[1:-1]
        # require("m").name
    if node.type == "member_expression":
        return None
    return None


def _js_callee(callee):
    """("name", f), ("member", object, property) or ("this", property) of
    a call's function; TypeScript's ``(0, m_1.f)(...)`` is a member call."""
    while callee is not None and callee.type in {
        "parenthesized_expression",
        "sequence_expression",
    }:
        children = callee.named_children
        callee = children[-1] if children else None
    if callee is None:
        return None
    if callee.type == "identifier":
        return ("name", _js_text(callee), None)
    if callee.type == "member_expression":
        target = callee.child_by_field_name("object")
        prop = _js_text(callee.child_by_field_name("property"))
        if target is not None and target.type == "this":
            return ("this", prop, None)
        if target is not None and target.type == "identifier":
            return ("member", prop, _js_text(target))
    return None


class _JavascriptPackage:
    """The functions of one npm package's JavaScript: the variables each
    reads and the calls it makes, so a symbol's reads are those its
    function (or a class's constructor) reaches inside the package, plus
    what its file reads when it is loaded.

    Calls are followed where the file says what they reach: ``f()`` to the
    functions named ``f`` in the same file or imported by that name from
    another file of the package (``require``/``import`` of a relative
    path); ``m.f()`` where ``m`` is such an imported module; ``this.f()``
    to the methods named ``f`` in the same file; ``new X()`` to the class's
    constructor. A method of any other receiver, whose type is not known
    here, is not followed. A function's nested functions count as reached
    from it."""

    def __init__(self, files, root):
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        self.parser = make_parser("javascript", ".js")
        self.root = Path(root)
        self.functions = []  # [(reads, calls, nested functions, file)]
        self.by_file = {}  # file -> {name: [function index]}
        self.file_reads = {}  # file -> [(name, at)]
        self.bindings = {}  # file -> {local name: (file, name or None)}
        # Files are parsed when a symbol or a call first reaches them.
        self.paths = {path.relative_to(root).as_posix(): path for path in files}
        self.files = set(self.paths)

    def _load(self, at):
        if at in self.by_file or at not in self.paths:
            return
        self.by_file[at] = {}
        try:
            content = self.paths[at].read_bytes()
        except OSError:
            return
        if len(content) > _FILE_BYTES:
            return
        try:
            tree = self.parser.parse(content)
        except (ValueError, RecursionError):
            return
        self._add(at, tree)

    def _module(self, at, specifier):
        """The package file a relative ``specifier`` of file ``at`` names."""
        if not specifier or not specifier.startswith("."):
            return None
        base = (Path(at).parent / specifier).as_posix()
        parts = []
        for part in base.split("/"):
            if part == "..":
                if parts:
                    parts.pop()
            elif part not in {"", "."}:
                parts.append(part)
        base = "/".join(parts)
        for candidate in (
            base,
            *(base + s for s in (".js", ".cjs", ".mjs", ".jsx")),
            *(f"{base}/index{s}" for s in (".js", ".cjs", ".mjs")),
        ):
            if candidate in self.files:
                return candidate
        return None

    def _bind(self, at, node, bindings):
        if node.type == "variable_declarator":
            name, value = (
                node.child_by_field_name("name"),
                node.child_by_field_name("value"),
            )
            imported = None
            if value is not None and value.type == "member_expression":
                imported = _js_text(value.child_by_field_name("property"))
                value = value.child_by_field_name("object")
            target = self._module(at, _js_require(value))
            if target is None or name is None:
                return
            if name.type == "identifier":
                bindings[_js_text(name)] = (target, imported)
            elif name.type == "object_pattern":
                for item in name.named_children:
                    if item.type == "shorthand_property_identifier_pattern":
                        bindings[_js_text(item)] = (target, _js_text(item))
                    elif item.type == "pair_pattern":
                        key = _js_text(item.child_by_field_name("key"))
                        local = item.child_by_field_name("value")
                        if local is not None and local.type == "identifier":
                            bindings[_js_text(local)] = (target, key)
        elif node.type == "import_statement":
            source = node.child_by_field_name("source")
            target = self._module(at, _js_text(source)[1:-1] if source else None)
            if target is None:
                return
            for clause in node.named_children:
                if clause.type != "import_clause":
                    continue
                for item in clause.named_children:
                    if item.type == "identifier":
                        bindings[_js_text(item)] = (target, "default")
                    elif item.type == "namespace_import":
                        for name in item.named_children:
                            bindings[_js_text(name)] = (target, None)
                    elif item.type == "named_imports":
                        for spec in item.named_children:
                            original = spec.child_by_field_name("name")
                            alias = spec.child_by_field_name("alias") or original
                            bindings[_js_text(alias)] = (target, _js_text(original))

    def _add(self, at, tree):
        names = self.by_file.setdefault(at, {})
        module_reads = self.file_reads.setdefault(at, [])
        bindings = self.bindings.setdefault(at, {})
        stack = [(tree.root_node, None, None)]
        while stack:
            node, function, cls = stack.pop()
            current = function
            if node.type in _JS_FUNCTIONS:
                current = len(self.functions)
                self.functions.append(([], [], [], at))
                if function is not None:
                    self.functions[function][2].append(current)
                name = _js_function_name(node)
                if node.type == "method_definition" and name == "constructor" and cls:
                    name = cls
                if name:
                    names.setdefault(name, []).append(current)
            elif node.type in {"class_declaration", "class"}:
                cls = _js_text(node.child_by_field_name("name"))
                if cls is None and node.parent is not None:
                    if node.parent.type == "variable_declarator":
                        cls = _js_text(node.parent.child_by_field_name("name"))
            elif node.type in {"variable_declarator", "import_statement"}:
                self._bind(at, node, bindings)
            variable = _js_env_name(node)
            if variable is not None:
                place = (variable, f"{at}:{node.start_point[0] + 1}")
                if current is None:
                    module_reads.append(place)
                else:
                    self.functions[current][0].append(place)
            elif (
                node.type in {"call_expression", "new_expression"}
                and current is not None
            ):
                call = _js_callee(
                    node.child_by_field_name(
                        "function" if node.type == "call_expression" else "constructor"
                    )
                )
                if call is not None and call[1]:
                    self.functions[current][1].append(call)
            for child in reversed(node.named_children):
                stack.append((child, current, cls))

    def defined(self, at, name, depth=0):
        """The functions ``name`` stands for in file ``at``: its own, or
        what it imports or re-exports by that name."""
        if at is None or depth > 8:
            return []
        self._load(at)
        own = self.by_file.get(at, {}).get(name)
        if own:
            return list(own)
        bound = self.bindings.get(at, {}).get(name)
        if bound is not None and bound[1] is not None:
            return self.defined(bound[0], bound[1], depth + 1)
        # A file re-exporting another's names (``export * from``,
        # ``__exportStar(require(...))``): the files it imports.
        found = []
        for target, imported in set(self.bindings.get(at, {}).values()):
            if imported is None:
                found += self.defined(target, name, depth + 1)
        return found

    def _targets(self, index, call):
        kind, name, receiver = call
        at = self.functions[index][3]
        if kind == "name":
            return self.defined(at, name)
        if kind == "this":
            return list(self.by_file.get(at, {}).get(name, ()))
        bound = self.bindings.get(at, {}).get(receiver)
        if bound is not None and bound[1] is None:
            return self.defined(bound[0], name)
        return []

    def reads(self, files, name):
        """([(variable, at)] ``files`` read when loaded, [(variable, at)]
        the functions ``name`` stands for in them reach)."""
        for f in files:
            self._load(f)
        loaded = [r for f in files for r in self.file_reads.get(f, ())]
        found = []
        if not name:
            return loaded, found
        stack = [i for f in files for i in self.defined(f, name)]
        seen = set()
        while stack:
            index = stack.pop()
            if index in seen:
                continue
            seen.add(index)
            function = self.functions[index]
            found += function[0]
            stack.extend(function[2])
            for call in function[1]:
                stack.extend(self._targets(index, call))
        return loaded, found


def _first_per_name(found):
    """[[name, at, how]]: the first place each name is read when the
    symbol's file loads (``load``) and in the code its function reaches
    (``call``)."""
    loaded, called = found
    kept = {}
    for how, reads in (("load", loaded), ("call", called)):
        for name, at in sorted(reads):
            kept.setdefault((name, how), at)
    return [[name, at, how] for (name, how), at in sorted(kept.items())]


def python_symbol_env(site, packages):
    """{package: {descriptors: [[name, at, how]]}} for the symbols of
    installed distributions in ``site`` the index names (``packages``:
    scip-python's package names, each with the descriptors of its symbols
    the index names): the variables each symbol's function reaches inside
    its distribution (``_PythonPackage``), first place of each.

    A symbol is read in the distribution its package names; when that
    names none installed (scip-python files a declaration it read from a
    type-checking stub under the workspace), in the installed distribution
    whose files define the symbol's module."""
    from importlib import metadata

    site = Path(site)
    found = {}
    if not packages or not site.is_dir():
        return found
    distributions, owners = {}, {}
    for distribution in metadata.distributions(path=[str(site)]):
        name = _normalized(distribution.metadata.get("Name") or "")
        if not name or name in distributions:
            continue
        files = sorted(
            site / f
            for f in distribution.files or ()
            if f.suffix == ".py" and ".." not in f.parts and not _test_path(f.parts[1:])
        )
        distributions[name] = files
        for path in files:
            owners.setdefault(_python_module(path.relative_to(site)), name)
    wanted = {}  # distribution -> [(package, descriptors)]
    for package, symbols in packages.items():
        own = _normalized(package)
        for descriptors in symbols:
            distribution = own if own in distributions else None
            if distribution is None:
                distribution = owners.get(_split(descriptors)[0])
            if distribution is not None:
                wanted.setdefault(distribution, []).append((package, descriptors))
    for distribution, symbols in sorted(wanted.items()):
        files = distributions[distribution]
        if not any(_mentions(f, b"environ") or _mentions(f, b"getenv") for f in files):
            continue
        model = _PythonPackage(files, site)
        for package, descriptors in sorted(symbols):
            module, names = _split(descriptors)
            reads = _first_per_name(model.reads(module, names))
            if reads:
                found.setdefault(package, {})[descriptors] = reads
    return found


def _package_directory(name, directories):
    for directory in directories:
        modules = Path(directory) / "node_modules"
        if (modules / name).is_dir():
            return modules
    return None


def _javascript_files(directory):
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
    return files


_DECLARATION = re.compile(r"\.d\.(?:ts|mts|cts)$|\.(?:ts|tsx|mts|cts|js|mjs|cjs|jsx)$")


def javascript_symbol_env(directories, packages):
    """{package: {descriptors: [[name, at]]}} for the npm ``packages`` the
    index names (each with the descriptors of its symbols the index
    names), found in the first of ``directories`` whose node_modules holds
    them: the variables each symbol's function reaches inside its package
    (``_JavascriptPackage``), first place of each."""
    found = {}
    for name in sorted(packages):
        if name.startswith("@types/"):
            continue
        modules = _package_directory(name, directories)
        if modules is None:
            continue
        files = _javascript_files(modules / name)
        if not any(_mentions(f, b"process.env") for f in files):
            continue
        package = _JavascriptPackage(files, modules)
        symbols = {}
        for descriptors in sorted(packages[name]):
            path, names = _split(descriptors)
            stem = _DECLARATION.sub("", path)
            sources = [
                f"{name}/{stem}{suffix}"
                for suffix in (".js", ".cjs", ".mjs", ".jsx")
                if f"{name}/{stem}{suffix}" in package.files
            ]
            called = next((n for n, suffix in reversed(names) if suffix == "()."), None)
            if called is None and names and names[0][1] == "#" and len(names) == 1:
                called = names[0][0]
            reads = _first_per_name(package.reads(sources, called))
            if reads:
                symbols[descriptors] = reads
        if symbols:
            found[name] = symbols
    return found


def _mentions(path, text):
    try:
        return text in path.read_bytes()
    except OSError:
        return False
