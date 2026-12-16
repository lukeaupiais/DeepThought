"""Environment variables that code reads, by name.

- Go, from the type checker (``go_facts``): calls of ``os.Getenv``,
  ``os.LookupEnv`` and ``syscall.Getenv``, which go/types resolves to the
  standard library, with the name's value as gofacts folds it (constants,
  locals assigned once); and calls of the module's environment helpers, its
  functions that pass a parameter unchanged to one of those (or to another
  helper), read at the helper's call with that argument
  (``mustMapEnv(&addr, "CART_ADDR")``); and the names of a table the
  whole environment is matched against: ``os.Environ()`` handed to a loop
  over its entries whose names key a map, every string constant the
  module indexes that map with (``c.options["LOG_FILE"]``) or writes as a
  key of a map literal to it, read where that is written.
- Python: ``os.getenv(name)``, ``os.environ[name]``, ``os.environ.get``,
  ``os.environ.setdefault``, ``os.environ.pop`` and ``name in os.environ``,
  where ``os`` (or ``environ``, ``getenv``) is what the file's imports bind;
  the name folded as ``folding`` folds strings. Assignments to
  ``os.environ[name]`` set the variable for child processes and are not
  reads.
- JavaScript and TypeScript: ``process.env.NAME``, ``process.env[name]``
  and the names destructured from ``process.env`` (``const { A, B: b } =
  process.env``), where ``process`` is Node's global (no binding of the file
  other than an import of ``process`` or ``node:process``), and Vite's
  ``import.meta.env.NAME``. No tool gives these: ``process`` is a global the
  runtime defines, typed only when the project installs ``@types/node``, so
  the syntax and the file's bindings are read.

Helpers. A name that is a parameter of the function around the read is
read at the function's calls, with the value each call passes, and the
edge names the function (``via``):

- Python: a function or method whose parameter reaches the lookup unchanged
  (never assigned in the function), possibly through another such helper;
  its calls are the references the SCIP index (scip-python) resolves to its
  name, with the argument by position (``self``/``cls`` left out of a
  method's) or by keyword.
- JavaScript and TypeScript: a module-level function or class method, its
  calls found as the HTTP rules find them (``script_constants.ScriptCalls``:
  its module, modules that import it, ``this.name(...)`` in its class).

A name with unknown text (a variable the folding cannot follow) is not
read.
"""

from dataclasses import dataclass
import re

from ..values.folding import (
    ALTERNATIVES,
    Folder,
    alternatives,
    lists_folding,
    note_environment,
    text,
)
from ..routes.http import PLACEHOLDER
from ..values.script_constants import fold_through_calls, function_name, method_name
from ..routes.web import _js_modules, _python_imports

GO_LOOKUPS = {
    ("os", "Getenv"): "os.Getenv",
    ("os", "LookupEnv"): "os.LookupEnv",
    ("syscall", "Getenv"): "syscall.Getenv",
    # A name a table the whole environment is matched against holds
    # (gofacts environmentTables).
    ("os", "Environ"): "os.Environ",
}
_PYTHON_CALLS = {
    "os.getenv": "os.getenv",
    "os.environ.get": "os.environ.get",
    "os.environ.setdefault": "os.environ.setdefault",
    "os.environ.pop": "os.environ.pop",
}
_NODE_PROCESS = ("process", "node:process")
# What a Python name may stand for when it reads the environment.
_PYTHON_ORIGINS = ("os.environ", "os.getenv", *_PYTHON_CALLS)


def python_environment_aliases(sources):
    """{file: {name: origin}} of the module-level names Python files bind
    once to ``os.environ``, ``os.getenv`` or one of the environment's
    lookups (``env = os.environ``, ``settings = os.environ`` in a config
    module), from ``sources`` ((file, tree, content) of each file). A read
    through such a name, in its own module or in one importing it, is a
    read of the environment."""
    found = {}
    for file, tree, content in sources:
        if b"environ" not in content and b"getenv" not in content:
            continue
        root = tree.root_node
        imports = _python_imports(root, content)
        bound, counts = {}, {}
        for statement in root.named_children:
            if statement.type != "expression_statement":
                continue
            for node in statement.named_children:
                if node.type != "assignment":
                    continue
                left = node.child_by_field_name("left")
                right = node.child_by_field_name("right")
                if left is None or left.type != "identifier":
                    continue
                name = text(left, content)
                counts[name] = counts.get(name, 0) + 1
                origin = _python_origin_of(right, {**imports, **bound}, content)
                if origin in _PYTHON_ORIGINS:
                    bound[name] = origin
        aliases = {n: o for n, o in bound.items() if counts.get(n) == 1}
        if aliases:
            found[file] = aliases
    return found


def _python_origin_of(node, imports, content):
    if node is None or node.type not in ("identifier", "attribute"):
        return None
    head, _, rest = text(node, content).partition(".")
    bound = imports.get(head)
    if bound is None:
        return None
    return bound + ("." + rest if rest else "")


def _module_files(file, dotted):
    """The path suffixes a module ``dotted`` (relative to ``file`` when it
    starts with dots) may be written in."""
    level = len(dotted) - len(dotted.lstrip("."))
    parts = [p for p in dotted.lstrip(".").split(".") if p]
    if level and file is None:
        return ()
    if level:
        package = file.split("/")[:-1]
        if level > 1:
            package = package[: len(package) - (level - 1)]
        parts = [*package, *parts]
    if not parts:
        return ()
    stem = "/".join(parts)
    return (stem + ".py", stem + "/__init__.py")


def python_imports_with_aliases(file, root, content, aliases):
    """The file's imports (``web._python_imports``), with the names that
    stand for the environment (``python_environment_aliases``) bound to
    what they stand for: the file's own, and the ones it imports from the
    one analyzed module the import names."""
    imports = _python_imports(root, content)
    if not aliases:
        return imports
    resolved = dict(imports)
    for name, dotted in imports.items():
        module, _, member = dotted.rpartition(".")
        if not member or not module.strip("."):
            continue
        suffixes = _module_files(file, module)
        files = [
            f for f in aliases if any(f == s or f.endswith("/" + s) for s in suffixes)
        ]
        if len(files) == 1 and member in aliases[files[0]]:
            resolved[name] = aliases[files[0]][member]
    resolved.update(aliases.get(file, {}))
    return resolved


@dataclass(frozen=True)
class EnvRead:
    file: str
    line: int
    column: int  # 0-based
    name: str
    function: str  # how it is read: "os.Getenv", "process.env", ...
    via: str = ""  # the module's helper the lookup is reached through
    # The code sets the variable for a process it starts (a Kubernetes
    # container's env entry), rather than reading it.
    sets: bool = False


@dataclass(frozen=True)
class EnvHelper:
    """A Python function whose parameter names the variable it reads."""

    file: str
    line: int  # of the function's name, 1-based
    column: int  # UTF-8 byte, 0-based
    name: str
    index: int | None  # positional index at a call (None: keyword-only)
    parameter: str
    function: str  # the lookup: "os.getenv", ...


def _known(name):
    return isinstance(name, str) and name and PLACEHOLDER not in name


def _walk(node):
    stack = [node]
    while stack:
        current = stack.pop()
        yield current
        stack.extend(reversed(current.named_children))


def go_reads(calls):
    """EnvReads of gofacts calls (go_facts.GoCall)."""
    found = []
    for call in calls:
        function = GO_LOOKUPS.get((call.declared, call.method))
        if function is None or not call.texts or call.texts[0] is None:
            continue
        for name in dict.fromkeys(call.texts[0]):
            if _known(name):
                found.append(
                    EnvRead(call.file, call.line, call.column, name, function, call.via)
                )
    return found


def go_library_reads(library_env):
    """EnvReads of the calls into a library whose own code reads a variable
    (go_facts.GoFacts.library_env): the call reads it through the library,
    ``via`` the package and where it reads it."""
    return [
        EnvRead(file, line, column, name, "library os.Getenv", f"{package} {at}")
        for file, line, column, package, name, at in library_env
        if _known(name)
    ]


# What a library's own lookup is called, by the manager its packages come
# from.
LIBRARY_LOOKUPS = {"python": "library os.environ", "npm": "library process.env"}
_IMPORT_LINE = re.compile(
    rb"^\s*(?:import\b|from\s+\S+\s+import\b|export\s+\*?\s*\{?[^;]*\bfrom\b)"
    rb"|\brequire\s*\("
)
# SCIP's Import role.
_IMPORT_ROLE = 0x2


def indexed_library_reads(indexes, sources):
    """EnvReads of the references a Python or JavaScript file makes to a symbol
    of an installed package whose code, inside that package, reaches a read of
    a variable (an ingested index's ``library_env``, see
    ``deepthought.analysis.tools.components.library_env``): the reference reads
    it through the package, ``via`` the package and where it reads it.

    ``sources`` maps the files to read to their content. A reference on an
    import line reads what the symbol's file reads when it loads; any other
    what the symbol's function reaches. The caller keeps the first in each
    function (or file, outside any function)."""
    from deepthought.analysis.tools.components.library_env import symbol_key

    found = []
    for index, _ in indexes:
        symbols = getattr(index, "library_env", None)
        if not symbols:
            continue
        lines = {}
        for reference in index.references:
            content = sources.get(reference.file)
            if content is None:
                continue
            key = symbol_key(reference.native_id)
            reads = symbols.get(key) if key is not None else None
            if not reads:
                continue
            if reference.file not in lines:
                lines[reference.file] = content.split(b"\n")
            text = lines[reference.file]
            # An import loads the symbol's file: what that reads is read
            # there, once for the file. Any other reference uses the
            # symbol: what its function reaches is read there.
            imports = bool(reference.symbol_roles & _IMPORT_ROLE) or (
                0 < reference.line <= len(text)
                and _IMPORT_LINE.search(text[reference.line - 1]) is not None
            )
            for name, at, how in reads:
                if (how == "load") != imports:
                    continue
                if _known(name):
                    found.append(
                        EnvRead(
                            reference.file,
                            reference.line,
                            reference.column,
                            name,
                            LIBRARY_LOOKUPS[key[0]],
                            f"{key[1]} {at}",
                        )
                    )
    return found


_GO_IMPORT_BLOCK = re.compile(rb"(?m)^import\s*(?:\(([^)]*)\)|([^\n]*))")
_GO_IMPORT_SPEC = re.compile(rb'(?:([A-Za-z_]\w*|\.)\s+)?"([^"]+)"')


def go_imported_library_reads(sources, package_env):
    """EnvReads of the calls ``name.F(`` a Go file writes into a library it
    imports whose function F reaches a read of a variable, or whose loading
    reads one (go_facts.GoFacts.package_env), as
    go_library_reads gives them for the files the type checker read: where
    the call's file imports the package, by its name or alias. One per
    variable at each call; the caller keeps the first in each function."""
    if not package_env:
        return []
    found = []
    for file, content in sources:
        names = {}
        for block in _GO_IMPORT_BLOCK.finditer(content):
            for spec in _GO_IMPORT_SPEC.finditer(
                block.group(1) or block.group(2) or b""
            ):
                path = spec.group(2).decode("utf-8", "replace")
                if path not in package_env:
                    continue
                alias = (
                    spec.group(1).decode() if spec.group(1) else package_env[path][0]
                )
                if alias and alias not in (".", "_"):
                    names[alias] = path
        if not names:
            continue
        pattern = re.compile(
            rb"(?<![\w.])("
            + b"|".join(re.escape(n.encode()) for n in names)
            + rb")\.([A-Za-z_]\w*)\s*\("
        )
        for match in pattern.finditer(content):
            path = names[match.group(1).decode()]
            line = content.count(b"\n", 0, match.start()) + 1
            column = match.start() - (content.rfind(b"\n", 0, match.start()) + 1)
            functions = package_env[path][1]
            # What the called function reaches, and what loading the
            # package reads.
            reads = dict.fromkeys(
                (*functions.get(match.group(2).decode(), ()), *functions.get("", ()))
            )
            for name, at in reads:
                if _known(name):
                    found.append(
                        EnvRead(
                            file,
                            line,
                            column,
                            name,
                            "library os.Getenv",
                            f"{path} {at}",
                        )
                    )
    return found


# A Go struct field's tag naming the variable a decoder fills it from:
# Netflix/go-env and caarlos0/env (`env:"NAME,required"`).
_GO_ENV_TAG = re.compile(r'`[^`]*?(?<![\w-])env:"([^",]*)')


def go_tag_names(line):
    """The environment variables a Go struct field declared on ``line``
    (its source text) is decoded from, by its tag."""
    return [m.group(1) for m in _GO_ENV_TAG.finditer(line) if _known(m.group(1))]


# Typed literals naming a variable a container is started with.
GO_ENV_SETTERS = {("k8s.io/api/core/v1", "EnvVar"): "corev1.EnvVar"}


def go_sets(literals):
    """EnvReads (``sets``) of the keyed literals that name a variable a
    process the code starts gets: ``corev1.EnvVar{Name: "X", ...}``, the
    name's text as gofacts folds it (go_facts.GoLiteral)."""
    found = []
    for literal in literals:
        function = GO_ENV_SETTERS.get(tuple(literal.type))
        if function is None:
            continue
        for key, value in literal.elements:
            if key == "Name" and _known(value.text):
                found.append(
                    EnvRead(
                        literal.file,
                        literal.line,
                        literal.column,
                        value.text,
                        function,
                        sets=True,
                    )
                )
    return found


# -- Values -------------------------------------------------------------


def _unit_env(unit, name, case_sensitive):
    if case_sensitive:
        return unit.env(name)
    wanted = name.lower()
    values = {v for k, v in unit.environment if k.lower() == wanted}
    if len(values) > 1:
        return None
    return values.pop() if values else ""


def _fallback(node, folder, depth, content):
    """The text a read's fallback gives: a number literal's digits (a
    variable read holds text, and ``process.env.PORT || 3000`` or
    ``os.getenv("PORT", 8000)`` gives the number where it is unset), else
    the folded value."""
    if node is not None and node.type in ("number", "integer"):
        written = text(node, content)
        if written.isdigit():
            return written
    return folder.evaluate(node, depth)


def environment_value(name, fallback, units, case_sensitive=True):
    """The text a variable read holds where ``units`` run the code
    (``deployed.Deployed``): what they all set it to, else ``fallback`` (the
    code's own text for an unset or empty variable, None when it gives none)
    where they leave it unset; with no unit, ``fallback``. PLACEHOLDER when
    a unit sets it to text that is not literal, or the units disagree
    (where values are used one at a time, ``alternatives_fold``, each
    unit's text is an alternative). A
    name not ``case_sensitive`` matches the variables of any case (as
    pydantic settings read them by default)."""
    if not _known(name):
        return PLACEHOLDER
    found = set()
    for unit in units or (None,):
        if unit is not None and unit is _unseen():
            # Taken as unset, as with no deployment: the code's own text.
            found.add(PLACEHOLDER if fallback is None else fallback)
            continue
        value = "" if unit is None else _unit_env(unit, name, case_sensitive)
        if value is None:
            return PLACEHOLDER
        if value:
            _note(unit, name, value, case_sensitive)
        found.add(value if value else fallback)
    if None in found:
        return PLACEHOLDER
    if len(found) != 1:
        values = [v for each in sorted(found) for v in alternatives(each)]
        if lists_folding() and all(
            v and (v == PLACEHOLDER or PLACEHOLDER not in v) for v in values
        ):
            # Where a value is used one at a time: each environment's.
            return ALTERNATIVES.join(dict.fromkeys(values))
        return PLACEHOLDER
    return found.pop()


def _note(unit, name, value, case_sensitive):
    """Note where ``unit`` sets ``name`` (``folding.note_environment``):
    the dotenv file that sets it, else the deployment."""
    for variable, file, example in getattr(unit, "from_files", ()):
        if variable == name or (
            not case_sensitive and variable.lower() == name.lower()
        ):
            note_environment(variable, value, file, example)
            return
    if getattr(unit, "label", ""):
        note_environment(name, value, unit.label, False)


def _unseen():
    from .dotenv_files import UNSEEN

    return UNSEEN


class EnvironmentValues:
    """Folds the environment variable reads of one Python, JavaScript or
    TypeScript file (``folding.environment_values``) to the text
    ``resolve(name, fallback)`` gives (``environment_value``), the fallback
    being the text the code gives for an unset variable, None if none:

    - Python: ``os.getenv(name[, default])``, ``os.environ.get(name[,
      default])`` and ``os.environ[name]``, as the file's imports bind
      ``os``, ``environ`` or ``getenv``.
    - JavaScript and TypeScript: ``process.env.NAME``,
      ``process.env[name]`` and ``import.meta.env.NAME``, and those read
      with a fallback, ``read || text`` or ``read ?? text``, the read also
      one the compiler follows through names (``ENV.BASE || "/api"``).
    """

    def __init__(self, language, root, content, resolve, file=None, aliases=None):
        self.language = language
        self.content = content
        self.resolve = resolve
        self.aliases = aliases
        if language == "python":
            self.imports = python_imports_with_aliases(file, root, content, aliases)
        else:
            self.process_global = _process_is_global(root, content)

    def value(self, node, folder, depth):
        if self.language == "python":
            return self._python(node, folder, depth)
        return self._script(node, folder, depth)

    def _origin(self, node):
        if node is None or node.type not in ("identifier", "attribute"):
            return None
        head, _, rest = text(node, self.content).partition(".")
        bound = self.imports.get(head)
        if bound is None:
            return None
        return bound + ("." + rest if rest else "")

    def _python(self, node, folder, depth):
        content = self.content
        if node.type == "subscript":
            if self._origin(node.child_by_field_name("value")) != "os.environ":
                return None
            name = folder.evaluate(node.child_by_field_name("subscript"), depth)
            return self.resolve(name, None)
        if node.type != "call":
            return None
        if self._origin(node.child_by_field_name("function")) not in (
            "os.getenv",
            "os.environ.get",
        ):
            return None
        arguments = node.child_by_field_name("arguments")
        if arguments is None or arguments.type != "argument_list":
            return None
        positional, keywords = [], {}
        for argument in arguments.named_children:
            if argument.type == "keyword_argument":
                key = text(argument.child_by_field_name("name"), content)
                keywords[key] = argument.child_by_field_name("value")
            elif argument.type in ("list_splat", "dictionary_splat"):
                return PLACEHOLDER
            elif argument.type != "comment":
                positional.append(argument)
        name = positional[0] if positional else keywords.get("key")
        default = positional[1] if len(positional) > 1 else keywords.get("default")
        if name is None:
            return PLACEHOLDER
        fallback = None
        if default is not None and default.type != "none":
            fallback = _fallback(default, folder, depth, self.content)
        return self.resolve(folder.evaluate(name, depth), fallback)

    def _script_read(self, node, folder, depth):
        """The name ``node`` reads from the environment object, PLACEHOLDER
        when not folded, None when it is not such a read."""
        if node is None or node.type not in (
            "member_expression",
            "subscript_expression",
        ):
            return None
        if (
            _env_object(
                node.child_by_field_name("object"), self.content, self.process_global
            )
            is None
        ):
            return None
        if node.type == "member_expression":
            return text(node.child_by_field_name("property"), self.content)
        return folder.evaluate(node.child_by_field_name("index"), depth)

    def _script(self, node, folder, depth):
        if node.type == "binary_expression":
            operator = node.child_by_field_name("operator")
            if operator is None or operator.type not in ("||", "??"):
                return None
            left = node.child_by_field_name("left")
            name = self._script_read(left, folder, depth)
            if name is None and left is not None:
                # A read the compiler follows through names (a member of a
                # configuration object holding import.meta.env.NAME).
                read = getattr(folder, "compiler_environment", {}).get(
                    (left.start_byte, left.end_byte)
                )
                if read is not None and read[1] is None:
                    name = read[0]
            if name is None:
                return None
            fallback = _fallback(
                node.child_by_field_name("right"), folder, depth, self.content
            )
            return self.resolve(name, fallback)
        name = self._script_read(node, folder, depth)
        return None if name is None else self.resolve(name, None)


_PYTHON_SCOPES = ("function_definition", "lambda", "class_definition")


def _python_parameters(function, content):
    """[(name, positional index or None)] of a Python function's parameters,
    ``self``/``cls`` of a method left out."""
    parameters = function.child_by_field_name("parameters")
    if parameters is None:
        return []
    holder = function.parent
    decorators = []
    if holder is not None and holder.type == "decorated_definition":
        decorators = [
            text(d, content) for d in holder.named_children if d.type == "decorator"
        ]
        holder = holder.parent
    method = (
        holder is not None
        and holder.type == "block"
        and holder.parent is not None
        and holder.parent.type == "class_definition"
        and not any("staticmethod" in d for d in decorators)
    )
    found, index, keyword_only = [], 0, False
    for parameter in parameters.named_children:
        kind = parameter.type
        if kind in ("list_splat_pattern", "keyword_separator"):
            keyword_only = True
            continue
        if kind in ("dictionary_splat_pattern", "positional_separator", "comment"):
            continue
        if kind == "identifier":
            name = parameter
        elif kind in ("default_parameter", "typed_default_parameter"):
            name = parameter.child_by_field_name("name")
        elif kind == "typed_parameter":
            name = next(
                (c for c in parameter.named_children if c.type == "identifier"), None
            )
        else:
            name = None
        if name is not None and name.type == "identifier":
            found.append((text(name, content), None if keyword_only else index))
        if not keyword_only:
            index += 1
    if method and found and found[0][1] == 0:
        found = [(n, None if i is None else i - 1) for n, i in found[1:]]
    return found


def _python_written(function, name, content):
    """Whether the function body assigns ``name`` (not in nested scopes)."""
    body = function.child_by_field_name("body")
    stack = [body] if body is not None else []
    while stack:
        node = stack.pop()
        if node.type in _PYTHON_SCOPES:
            continue
        targets = ()
        if node.type in ("assignment", "augmented_assignment"):
            targets = (node.child_by_field_name("left"),)
        elif node.type == "named_expression":
            targets = (node.child_by_field_name("name"),)
        elif node.type in ("for_statement", "for_in_clause"):
            targets = (node.child_by_field_name("left"),)
        for target in targets:
            if target is None:
                continue
            for leaf in _walk(target):
                if leaf.type == "identifier" and text(leaf, content) == name:
                    return True
        if node.type in ("global_statement", "nonlocal_statement"):
            if any(text(c, content) == name for c in node.named_children):
                return True
        stack.extend(node.named_children)
    return False


def _python_parameter(node, content):
    """(function, name, index) when ``node`` is an identifier naming a
    parameter of the function around it that the function never assigns;
    else None."""
    if node is None or node.type != "identifier":
        return None
    name = text(node, content)
    scope = node.parent
    while scope is not None and scope.type not in _PYTHON_SCOPES:
        scope = scope.parent
    if scope is None or scope.type != "function_definition":
        return None
    for parameter, index in _python_parameters(scope, content):
        if parameter == name:
            if _python_written(scope, name, content):
                return None
            return scope, name, index
    return None


def _python_helper(file, function, parameter, index, lookup, content):
    name = function.child_by_field_name("name")
    return EnvHelper(
        file,
        name.start_point.row + 1,
        name.start_point.column,
        text(name, content),
        index,
        parameter,
        lookup,
    )


def python_reads(file, tree, content, helpers=None, aliases=None):
    """EnvReads of a Python file. A name that is a parameter of the function
    around the read makes the function an EnvHelper, appended to
    ``helpers``. ``aliases`` are the repository's names standing for the
    environment (``python_environment_aliases``)."""
    root = tree.root_node
    imports = python_imports_with_aliases(file, root, content, aliases)
    if (
        b"environ" not in content
        and b"getenv" not in content
        and not any(v in _PYTHON_ORIGINS for k, v in imports.items() if k)
    ):
        return []
    folder = Folder("python", root, content)

    def origin(node):
        if node is None or node.type not in ("identifier", "attribute"):
            return None
        written = text(node, content)
        head, _, rest = written.partition(".")
        bound = imports.get(head)
        if bound is None:
            return None
        return bound + ("." + rest if rest else "")

    def add(node, name_node, function):
        if name_node is None:
            return
        parameter = _python_parameter(name_node, content)
        if parameter is not None:
            if helpers is not None:
                scope, name, index = parameter
                helpers.append(
                    _python_helper(file, scope, name, index, function, content)
                )
            return
        name = folder.evaluate(name_node)
        if _known(name):
            found.append(
                EnvRead(
                    file,
                    node.start_point.row + 1,
                    node.start_point.column,
                    name,
                    function,
                )
            )

    found = []
    for node in _walk(root):
        if node.type == "call":
            function = _PYTHON_CALLS.get(origin(node.child_by_field_name("function")))
            arguments = node.child_by_field_name("arguments")
            if function is None or arguments is None:
                continue
            positional = [
                a
                for a in arguments.named_children
                if a.type not in ("keyword_argument", "comment")
            ]
            keyword = next(
                (
                    a.child_by_field_name("value")
                    for a in arguments.named_children
                    if a.type == "keyword_argument"
                    and text(a.child_by_field_name("name"), content) in ("key", "name")
                ),
                None,
            )
            add(node, positional[0] if positional else keyword, function)
        elif node.type == "subscript":
            if origin(node.child_by_field_name("value")) != "os.environ":
                continue
            parent = node.parent
            if (
                parent is not None
                and parent.type in ("assignment", "augmented_assignment")
                and parent.child_by_field_name("left") == node
            ):
                continue  # sets the variable
            if parent is not None and parent.type == "delete_statement":
                continue
            add(node, node.child_by_field_name("subscript"), "os.environ")
        elif node.type == "comparison_operator":
            operands = node.named_children
            operators = [c.type for c in node.children if not c.is_named]
            if (
                len(operands) == 2
                and operators in (["in"], ["not in"], ["not", "in"])
                and origin(operands[1]) == "os.environ"
            ):
                add(node, operands[0], "os.environ")
    return found


def _python_call(node):
    """The call whose callee ``node`` (a written name) is, or None."""
    callee = node
    parent = node.parent
    if (
        parent is not None
        and parent.type == "attribute"
        and parent.child_by_field_name("attribute") == node
    ):
        callee, parent = parent, parent.parent
    if (
        parent is not None
        and parent.type == "call"
        and parent.child_by_field_name("function") == callee
    ):
        return parent
    return None


def _python_argument(call, helper, content):
    arguments = call.child_by_field_name("arguments")
    if arguments is None or arguments.type != "argument_list":
        return None
    positional = []
    for argument in arguments.named_children:
        if argument.type == "keyword_argument":
            if text(argument.child_by_field_name("name"), content) == helper.parameter:
                return argument.child_by_field_name("value")
        elif argument.type in ("list_splat", "dictionary_splat"):
            return None
        elif argument.type != "comment":
            positional.append(argument)
    if helper.index is not None and helper.index < len(positional):
        return positional[helper.index]
    return None


def python_helper_reads(helpers, references, sources):
    """EnvReads at the calls of Python EnvHelpers. ``references`` is the
    SCIP view (``scip_calls.ScipReferences``) that resolves a written name to
    the helper's definition; ``sources`` maps a file to (tree, content). A
    call that passes on a parameter of its own function makes that function
    a helper too."""
    found = []
    known = {(h.file, h.line, h.column): h for h in helpers}
    pending = dict(known)
    folders = {}
    while pending:
        sites, pending = pending, {}
        for file, line, column, site in references.references_to(sites):
            helper = sites[site]
            if file not in sources:
                continue
            tree, content = sources[file]
            node = tree.root_node.descendant_for_point_range(
                (line - 1, column), (line - 1, column)
            )
            call = _python_call(node) if node is not None else None
            argument = (
                _python_argument(call, helper, content) if call is not None else None
            )
            if argument is None:
                continue
            parameter = _python_parameter(argument, content)
            if parameter is not None:
                scope, name, index = parameter
                outer = _python_helper(
                    file, scope, name, index, helper.function, content
                )
                key = (outer.file, outer.line, outer.column)
                if key not in known:
                    known[key] = pending[key] = outer
                continue
            if file not in folders:
                folders[file] = Folder("python", tree.root_node, content)
            name = folders[file].evaluate(argument)
            if _known(name):
                found.append(
                    EnvRead(
                        file,
                        call.start_point.row + 1,
                        call.start_point.column,
                        name,
                        helper.function,
                        helper.name,
                    )
                )
    return found


def _process_is_global(root, content):
    """Whether ``process`` in the file is Node's: nothing binds it, or an
    import of ``process``/``node:process`` does."""
    modules = _js_modules(root, content)
    if "process" in modules:
        return modules["process"] in _NODE_PROCESS
    for node in _walk(root):
        if node.type in (
            "variable_declarator",
            "required_parameter",
            "optional_parameter",
            "formal_parameters",
            "function_declaration",
            "class_declaration",
            "import_specifier",
            "namespace_import",
        ):
            for child in node.named_children:
                if child.type == "identifier" and text(child, content) == "process":
                    if node.type != "variable_declarator" or (
                        node.child_by_field_name("name") == child
                    ):
                        return False
    return True


def _env_object(node, content, process_global):
    """How ``node`` is the environment object: "process.env",
    "import.meta.env" or None."""
    if node is None or node.type != "member_expression":
        return None
    owner = node.child_by_field_name("object")
    if text(node.child_by_field_name("property"), content) != "env":
        return None
    if owner.type == "identifier" and text(owner, content) == "process":
        return "process.env" if process_global else None
    if owner.type == "meta_property" or text(owner, content) == "import.meta":
        return "import.meta.env"
    return None


def javascript_reads(file, language, tree, content, calls_of=None, externals=None):
    """EnvReads of a JavaScript or TypeScript file. ``calls_of`` finds the
    calls of a module-level function or method of the file
    (``ScriptCalls.calls`` with the file bound), for names that are its
    parameters."""
    root = tree.root_node
    if b".env" not in content:
        return []
    process_global = _process_is_global(root, content)
    folder = Folder(language, root, content, externals)
    found = []

    def add(node, name, function, via="", where=None):
        if _known(name):
            line, column = where or (node.start_point.row + 1, node.start_point.column)
            found.append(EnvRead(file, line, column, name, function, via))

    def add_folded(node, index, function):
        values = fold_through_calls(folder, lambda f: f.evaluate(index), calls_of)
        helper = next(iter(folder.parameters_seen.values()), None)
        name = None
        if helper is not None:
            name = function_name(helper) or method_name(helper)
        for value, calls in values:
            if not calls:
                add(node, value, function)
            for call in calls:
                caller, _, line = call.rpartition(":")
                if _known(value):
                    found.append(
                        EnvRead(
                            caller,
                            int(line),
                            0,
                            value,
                            function,
                            text(name, content) if name is not None else "",
                        )
                    )

    for node in _walk(root):
        if node.type == "member_expression":
            function = _env_object(
                node.child_by_field_name("object"), content, process_global
            )
            if function is None:
                continue
            parent = node.parent
            if (
                parent is not None
                and parent.type
                in ("assignment_expression", "augmented_assignment_expression")
                and parent.child_by_field_name("left") == node
            ):
                continue
            add(node, text(node.child_by_field_name("property"), content), function)
        elif node.type == "subscript_expression":
            function = _env_object(
                node.child_by_field_name("object"), content, process_global
            )
            index = node.child_by_field_name("index")
            if function is None or index is None:
                continue
            parent = node.parent
            if (
                parent is not None
                and parent.type
                in ("assignment_expression", "augmented_assignment_expression")
                and parent.child_by_field_name("left") == node
            ):
                continue
            add_folded(node, index, function)
        elif node.type == "variable_declarator":
            pattern = node.child_by_field_name("name")
            function = _env_object(
                node.child_by_field_name("value"), content, process_global
            )
            if function is None or pattern is None or pattern.type != "object_pattern":
                continue
            for item in pattern.named_children:
                if item.type == "shorthand_property_identifier_pattern":
                    add(item, text(item, content), function)
                elif item.type == "pair_pattern":
                    key = item.child_by_field_name("key")
                    if key is not None and key.type in (
                        "property_identifier",
                        "string",
                    ):
                        add(item, text(key, content).strip("'\""), function)
                elif item.type == "object_assignment_pattern":
                    left = item.child_by_field_name("left")
                    if left is not None and left.type in (
                        "shorthand_property_identifier_pattern",
                        "identifier",
                    ):
                        add(item, text(left, content), function)
    return found
