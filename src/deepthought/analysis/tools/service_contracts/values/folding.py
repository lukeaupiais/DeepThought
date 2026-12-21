"""Fold Python, JavaScript/TypeScript and Go string expressions.

Folded: string literals, ``+`` concatenation, template strings and f-strings
(each substitution is unknown text), Python ``str.format`` and ``%``
formatting (each field is unknown text), and names bound exactly once in
their scope to a foldable value before the use: a function's locals, else
the module's top-level names (Python assignments, JavaScript ``const``/
``let``/``var``, Go ``var``/``const``/``:=``), and Python ``self.NAME`` for a
class attribute assigned once in the class body and never through an
attribute assignment in the class. A name bound more than once in
that scope, or assigned anywhere else, is unknown text. In
JavaScript/TypeScript a name or member access the TypeScript compiler gives
a value (``ts_facts``: imports, re-exports, tsconfig paths, enum members,
const objects) takes that value first. A name no scope binds (a global a
bundler defines) takes the value ``externals`` gives it. JavaScript/
TypeScript ``this.NAME`` is the
initializer of the instance field NAME of the enclosing class, or of a base
class declared in the same file, when no class of the file assigns
``this.NAME``, no constructor parameter property is named NAME and no class
of the file that extends the enclosing class declares NAME again (a
subclass in another file is not seen). Within ``environment_values``, a
read of an environment variable folds to the value its reader gives.
Everything else is unknown text (PLACEHOLDER).
"""

from contextlib import contextmanager
import contextvars
import itertools
import re
import urllib.parse

from ..routes.http import HTTP_METHODS, PLACEHOLDER


class _Layers:
    """{id(file content): value} registrations in force within blocks
    (``entered``), the last block entered first. Entering a block costs the
    same however many files it registers: the {id: value} table of a
    registration entered before is built once (the same list of every
    Python file is entered for each file analysed, so an update and a pop
    of the whole table per file grew with the square of the files)."""

    # Tables of the registrations entered most recently, by object; the
    # object is held with its table so that its id names it.
    BUILT = 8

    def __init__(self):
        self._layers = []
        self._built = []

    def _table(self, entries):
        for index, (held, size, table) in enumerate(self._built):
            if held is entries and size == len(entries):
                if index:
                    self._built.insert(0, self._built.pop(index))
                return table
        table = {id(content): value for content, value in _pairs(entries)}
        self._built.insert(0, (entries, len(entries), table))
        del self._built[self.BUILT :]
        return table

    @contextmanager
    def entered(self, entries):
        table = self._table(entries)
        self._layers.append(table)
        try:
            yield
        finally:
            for index in range(len(self._layers) - 1, -1, -1):
                if self._layers[index] is table:
                    del self._layers[index]
                    break

    def get(self, key, default=None):
        for table in reversed(self._layers):
            if key in table:
                return table[key]
        return default


def _pairs(entries):
    """(content, value) pairs of a {content: value} mapping or of a list of
    pairs. Files with the same bytes (a module copied into each service)
    are equal keys of a mapping, so a registry of several files takes a
    list: each content object keeps its own entry."""
    return entries.items() if isinstance(entries, dict) else entries


# {id(file content): resolver}: the Python files whose names another module
# defines fold to that module's value (``module_constants``).
_MODULES = _Layers()


@contextmanager
def module_constants(resolvers):
    """Within the block, folders of the files whose contents are keys of
    ``resolvers`` ({content bytes: resolver}, or a list of those pairs) fold a name or attribute to
    ``resolver.value(node, folder, depth)`` when that is not None
    (``python_constants.ModuleConstants``)."""
    with _MODULES.entered(resolvers):
        yield


# {id(file content): reader}: the files whose calls of a web framework's
# URL builder (``reverse("name")``, ``app.url_path_for("name")``) fold to
# the named route (``url_builders``).
_URL_BUILDERS = _Layers()

# Marks the name of a route in folded text: ``ROUTE_NAME + name +
# ROUTE_NAME`` stands for the path of the route of that name, which the
# routes of every file give once they are read (``tool._named_route_requests``).
ROUTE_NAME = "\x02"


@contextmanager
def url_builders(readers):
    """Within the block, folders of the files whose contents are keys of
    ``readers`` ({content bytes: reader}) fold a call to
    ``reader.value(node, folder)`` when that is not None: the route name a
    URL builder call is given, marked with ROUTE_NAME."""
    with _URL_BUILDERS.entered(readers):
        yield


# {id(file content): reader}: the files whose environment variable reads
# fold to a value (``environment_values``).
_ENVIRONMENT = _Layers()


@contextmanager
def environment_values(readers):
    """Within the block, folders of the files whose contents are keys of
    ``readers`` ({content bytes: reader}) fold an expression that reads an
    environment variable to ``reader.value(node, folder, depth)``, which is
    None for an expression that is not such a read
    (``environment_reads.EnvironmentValues``)."""
    with _ENVIRONMENT.entered(readers):
        yield


# [function(content) -> reader or None]: the reader of a file no
# ``environment_values`` block names (a caller's file a value folds
# through), ``environment_readers``.
_ENVIRONMENT_OF = []


@contextmanager
def environment_readers(reader_of):
    """Within the block, folders of a file ``environment_values`` does not
    name fold its environment variable reads with ``reader_of(content)``
    (None: not read)."""
    _ENVIRONMENT_OF.append(reader_of)
    try:
        yield
    finally:
        _ENVIRONMENT_OF.remove(reader_of)


# {id(file content): reader}: the files whose reads of configuration
# values (a field chain through a struct decoded from configuration files)
# fold to the value the repository's configuration documents set.
_CONFIG = _Layers()


@contextmanager
def config_values(readers):
    """Within the block, folders of the files whose contents are keys of
    ``readers`` ({content bytes: reader}) fold an expression that reads a
    configuration value to ``reader.value(node)``, which is None for an
    expression that is not such a read (``config_documents.ConfigReads``).
    Looked up when an expression is folded, so folders made before the
    block (cached per file) take it too."""
    with _CONFIG.entered(readers):
        yield


def config_reader(content):
    """The reader of configuration values in force for the file whose
    contents are ``content`` (``config_values``), else None."""
    return _CONFIG.get(id(content))


# The environment values folds take from deployments and dotenv files
# (``environment_reads.environment_value``): within ``environment_sources``
# each is noted as (variable, value, source file, example).
_ENVIRONMENT_SOURCES = contextvars.ContextVar("environment_sources", default=None)
# {value text: {(variable, source file, example)}}: values remembered for
# the rest of an analysis (``environment_memory``), for texts folded once
# and used later (the base URL of an exported client).
_REMEMBERED = contextvars.ContextVar("remembered_environment", default=None)


@contextmanager
def environment_sources():
    """Within the block, the list it gives collects the environment values
    folds take: (variable, value, source file, example)."""
    found = []
    token = _ENVIRONMENT_SOURCES.set(found)
    try:
        yield found
    finally:
        _ENVIRONMENT_SOURCES.reset(token)


def note_environment(variable, value, source, example):
    """Note that a fold took ``value`` for ``variable`` from ``source``."""
    found = _ENVIRONMENT_SOURCES.get()
    if found is not None and value:
        found.append((variable, value, source, example))


@contextmanager
def environment_memory():
    """Within the block, ``remember_environment`` keeps values for
    ``environment_from``."""
    token = _REMEMBERED.set({})
    try:
        yield
    finally:
        _REMEMBERED.reset(token)


def remember_environment(text, noted):
    """Keep the noted environment values ``text`` (a folded text used
    later, such as a client's base URL) holds."""
    memory = _REMEMBERED.get()
    if memory is None or not text:
        return
    for each in alternatives(text):
        for variable, value, source, example in noted:
            if value in each:
                memory.setdefault(each, set()).add((variable, source, example))


def environment_from(text, noted):
    """(variable, source file, example) of the environment values in
    ``text``: those ``noted`` while folding it that it holds, and those
    remembered for a text it begins with."""
    found = {
        (variable, source, example)
        for variable, value, source, example in noted
        if value in text
    }
    for start, sources in (_REMEMBERED.get() or {}).items():
        if text.startswith(start):
            found |= sources
    return tuple(sorted(found))


# {id(file content): {(start byte, end byte): (variable, fallback)}}: the
# TypeScript compiler's environment reads of names, member accesses and
# calls (``ts_facts``), set by ``compiler_values``.
_COMPILER_ENVIRONMENT = {}

# {id(file content): {(start byte, end byte): value}}: the TypeScript
# compiler's values (``ts_facts``) of names and member accesses in the
# JavaScript/TypeScript files being analyzed, set by ``compiler_values``.
_COMPILER = {}


@contextmanager
def compiler_values(contents, environment=None):
    """Within the block, folders of the files whose contents are keys of
    ``contents`` ({content bytes: {(start, end): value}}, or a list of those
    pairs) take the compiler's
    value for a name, member access or call it gives one: the checker
    resolves imports, re-exports, tsconfig paths, enums, const objects and
    functions without parameters returning one value. ``environment``
    ({content bytes: {(start, end): (variable, fallback)}}) gives those
    whose value an environment variable gives, which a folder with an
    environment reader (``environment_values``) resolves."""
    contents = list(_pairs(contents))
    environment = list(_pairs(environment or {}))
    keep = [content for content, _ in contents + environment]
    _COMPILER.update({id(content): values for content, values in contents})
    _COMPILER_ENVIRONMENT.update({id(content): reads for content, reads in environment})
    try:
        yield
    finally:
        for content in keep:
            _COMPILER.pop(id(content), None)
            _COMPILER_ENVIRONMENT.pop(id(content), None)


_FUNCTIONS = {
    "python": ("function_definition", "lambda"),
    "javascript": (
        "function_declaration",
        "function_expression",
        "arrow_function",
        "method_definition",
        "generator_function_declaration",
    ),
    "go": ("function_declaration", "method_declaration", "func_literal"),
}
_FUNCTIONS["typescript"] = _FUNCTIONS["javascript"]
# Functions that bind their own ``this``.
_THIS_FUNCTIONS = (
    "function_declaration",
    "function_expression",
    "function",
    "generator_function_declaration",
    "generator_function",
)
_JS_CLASSES = ("class_declaration", "class", "abstract_class_declaration")
_JS_FIELDS = ("public_field_definition", "field_definition")
_JS_FUNCTION_VALUES = ("arrow_function", "function_expression", "function")
_MAX_DEPTH = 8
# The most texts a concatenation of alternatives gives (Folder.concat).
_CONCAT_CHOICES = 16
# Separates the items of a folded list of strings (a list literal, or text
# split on a fixed separator): a site given one takes each item.
ITEMS = "\x1e"

# String tests a condition can run on a known value, by (Python?, method).
_STRING_TESTS = {
    (False, "startsWith"): "startswith",
    (False, "endsWith"): "endswith",
    (False, "includes"): "includes",
    (True, "startswith"): "startswith",
    (True, "endswith"): "endswith",
}


def _settled(value):
    return isinstance(value, str) and ALTERNATIVES not in value and ITEMS not in value


def _string_test(test, value, written):
    """Whether ``value`` (PLACEHOLDER marking unknown text) passes a string
    test with the literal ``written``, or None where the unknown text could
    decide it."""
    if not _settled(value) or not _settled(written) or PLACEHOLDER in written:
        return None
    if not written:
        return True
    parts = value.split(PLACEHOLDER)
    if test == "includes":
        if any(written in part for part in parts):
            return True
        return False if len(parts) == 1 else None
    if test == "endswith":
        parts = [p[::-1] for p in reversed(parts)]
        written = written[::-1]
    known = parts[0]
    if len(parts) == 1 or len(known) >= len(written):
        return known.startswith(written)
    # Unknown text follows a known start shorter than the test.
    return None if written.startswith(known) else False


# Lists fold only where a list is a value a caller can use (a messaging
# site's destinations, ``lists_fold``); anywhere else a list is unknown
# text, as before.
_LISTS = contextvars.ContextVar("lists", default=False)


# Separates the values an expression may have, one of which it holds (a
# conditional's branches, the literals a type checker narrowed a name to):
# a site given them takes each. Unlike a list, they are no one text.
ALTERNATIVES = "\x1f"


def name_at(content, line, column):
    """The identifier that starts at 1-based ``line`` and UTF-8 byte
    ``column`` of ``content`` (a definition site the index gives), or None."""
    if content is None or line < 1:
        return None
    lines = content.split(b"\n")
    if line > len(lines):
        return None
    found = re.match(rb"[^\W\d]\w*", lines[line - 1][column:])
    return found.group(0).decode("utf-8", "replace") if found else None


def null_literals(arguments):
    """{index: "null" or "undefined"} of the arguments of a call's argument
    list (``arguments``) written as that literal."""
    found = {}
    for index, argument in enumerate(
        c
        for c in (arguments.named_children if arguments else ())
        if c.type != "comment"
    ):
        if argument.type in ("null", "undefined"):
            found[index] = argument.type
    return found


class Arguments(dict):
    """{parameter index: value} of one call, and whether it spreads a list
    into its arguments (``f(...args)``), which may then set any parameter
    from the first spread one on."""

    spread = False
    # Indexes given a value that is undefined: a property the object
    # literal its own caller passes lacks (``f(options.url)``).
    undefined = frozenset()
    # {index: "null" or "undefined"} of arguments written as that literal.
    nulls = {}
    # {index: {function id: parameter indexes}} of the parameters of
    # functions around the call each argument reads.
    reads = {}
    # Indexes given an array literal (``f([path])``).
    lists = frozenset()


# Values fold to their alternatives only where a value given them is used
# one at a time (a messaging site's destination, ``alternatives_fold``).
_CHOICES = contextvars.ContextVar("choices", default=False)


@contextmanager
def lists_fold():
    """Within the block, folders fold lists of strings (ITEMS) and the
    alternatives of a value (ALTERNATIVES)."""
    token = _LISTS.set(True)
    try:
        with alternatives_fold():
            yield
    finally:
        _LISTS.reset(token)


@contextmanager
def alternatives_fold():
    """Within the block, folders fold a value that may be one of several
    strings to them, joined by ALTERNATIVES."""
    token = _CHOICES.set(True)
    try:
        yield
    finally:
        _CHOICES.reset(token)


def alternatives(value):
    """The values ``value`` stands for: each of its alternatives, else
    itself."""
    if isinstance(value, str) and ALTERNATIVES in value:
        return list(dict.fromkeys(value.split(ALTERNATIVES)))
    return [value]


def lists_folding():
    """Whether folders fold lists of strings (and alternatives) here, or
    only alternatives (a cache key part)."""
    return _LISTS.get() or ("alternatives" if _CHOICES.get() else False)


_MISSING = object()
# What ``Folder.object_field`` gives for a key no part of the object sets.
MISSING = _MISSING
# How many method calls deep ``this.name(...)`` is folded.
_CALL_FOLD_DEPTH = 8


def _returned(body):
    """The expression a function body returns on every path: an arrow
    function's expression body, or the value of a block's last statement
    when it is the body's only ``return`` (nested functions aside)."""
    if body is None:
        return None
    if body.type != "statement_block":
        return body
    statements = [c for c in body.named_children if c.type != "comment"]
    if not statements or statements[-1].type != "return_statement":
        return None
    returns, stack = 0, list(statements)
    while stack:
        node = stack.pop()
        if node.type == "return_statement":
            returns += 1
        elif node.type not in _JS_FUNCTION_VALUES + (
            "arrow_function",
            "method_definition",
            "function_declaration",
            "generator_function_declaration",
            "class_declaration",
            "class",
        ):
            stack.extend(node.named_children)
    if returns != 1:
        return None
    values = [c for c in statements[-1].named_children if c.type != "comment"]
    return values[0] if len(values) == 1 else None


def _python_returned(body):
    """The expression a Python function body returns on every path: the
    value of its last statement when that is the body's only ``return``
    (nested functions, lambdas and classes aside)."""
    if body is None:
        return None
    statements = [c for c in body.named_children if c.type != "comment"]
    if not statements or statements[-1].type != "return_statement":
        return None
    returns, stack = 0, list(statements)
    while stack:
        node = stack.pop()
        if node.type == "return_statement":
            returns += 1
        elif node.type not in ("function_definition", "lambda", "class_definition"):
            stack.extend(node.named_children)
    if returns != 1:
        return None
    values = [c for c in statements[-1].named_children if c.type != "comment"]
    return values[0] if len(values) == 1 else None


class Fields(dict):
    """The folded properties of an object literal passed as an argument,
    {key: text}. ``open`` marks one that may have other keys (a spread of
    an object that is not known): a key it lacks is unknown, not missing."""

    open = False

    def lookup(self, key):
        """The key's text; ``_MISSING`` when the object has no such key;
        None when not known."""
        if key in self:
            return self[key]
        return None if self.open else _MISSING

    def without(self, keys):
        """The object a rest pattern (``{a, ...rest}``) takes: these keys
        left out."""
        rest = Fields((k, v) for k, v in self.items() if k not in keys)
        rest.open = self.open
        return rest


class StructFields(Fields):
    """The folded keyed fields of a Go struct literal passed as an
    argument (``Config{Topic: "orders"}``), {field: text}. Hashable, and
    ``text in fields`` asks whether a field's text holds ``text`` (the
    folding asks whether a value is still unknown)."""

    def __hash__(self):
        return hash(tuple(sorted(self.items())))

    def __contains__(self, part):
        return any(part in value for value in self.values())


class Methods(str):
    """A Go argument's text, with ``methods`` {name: text} of the methods
    of its type that take no arguments and return one string: a callee
    taking an interface calls them on its parameter."""

    def __new__(cls, value, methods):
        folded = super().__new__(cls, value)
        folded.methods = dict(methods)
        return folded


def text(node, content):
    return content[node.start_byte : node.end_byte].decode("utf-8")


def _python_string(node, content, folder=None, depth=0):
    """A Python string's text: an f-string's ``{expression}`` is the value
    ``folder`` folds it to (unknown with a conversion or format spec, or
    without a folder)."""
    start = next((c for c in node.children if c.type == "string_start"), None)
    prefix = text(start, content).lower() if start is not None else ""
    if "b" in prefix:
        return None
    parts = []
    for child in node.children:
        if child.type == "string_content":
            parts.append(text(child, content))
        elif child.type == "escape_sequence":
            value = text(child, content)
            parts.append(value if "r" in prefix else _unescape(value))
        elif child.type == "interpolation":
            inner = [c for c in child.named_children if c.type != "comment"]
            if folder is None or len(inner) != 1:
                parts.append(PLACEHOLDER)
            else:
                parts.append(folder.evaluate(inner[0], depth + 1))
    return folder.concat(parts) if folder is not None else "".join(parts)


def _unescape(value):
    simple = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", "'": "'", '"': '"'}
    if len(value) == 2 and value[1] in simple:
        return simple[value[1]]
    return PLACEHOLDER


def _go_named_literal(function):
    """Whether a Go function literal is the one value a variable
    declaration binds (``ping := func(subject string) {...}``): its calls
    are those of that name (``IndexedCalls``)."""
    if function.type != "func_literal":
        return False
    holder = function.parent
    declaration = holder.parent if holder is not None else None
    return (
        holder is not None
        and holder.type == "expression_list"
        and len(holder.named_children) == 1
        and declaration is not None
        and declaration.type in ("short_var_declaration", "var_spec")
    )


class Folder:
    def __init__(self, language, root, content, externals=None):
        self.language = language
        self.content = content
        self.root = root
        self.externals = externals or {}
        script = language in ("javascript", "typescript")
        self.compiler = _COMPILER.get(id(content), {}) if script else {}
        self.compiler_environment = (
            _COMPILER_ENVIRONMENT.get(id(content), {}) if script else {}
        )
        self.environment = _ENVIRONMENT.get(id(content))
        if self.environment is None and _ENVIRONMENT_OF:
            self.environment = _ENVIRONMENT_OF[-1](content)
        self.modules = _MODULES.get(id(content))
        self._bindings = {}
        self._function_assigned = None
        self._active = set()
        # JavaScript/TypeScript parameters: {function id: {index: value}}
        # gives their values; a parameter without one is recorded in
        # ``parameters_seen`` as its function node.
        self.substitutions = {}
        self.parameters_seen = {}
        # {function id: {parameter index}} of the parameters read without a
        # value, beside ``parameters_seen``.
        self.indexes_seen = {}

    def with_arguments(self, function, values):
        """A folder of the same file in which the parameters of ``function``
        take ``values`` ({index: text}). A plain dict becomes ``Arguments``
        with nothing undefined, null or spread, so every reader of the
        substitutions finds the same type."""
        if type(values) is dict:
            values = Arguments(values)
        folder = Folder(self.language, self.root, self.content, self.externals)
        folder._bindings = self._bindings
        folder._function_assigned = self._function_assigned
        folder.substitutions = {**self.substitutions, function.id: values}
        return folder

    # -- bindings -----------------------------------------------------------

    def scope_of(self, node):
        """The function around ``node``, or the file's root."""
        return self._scope_of(node)

    def _scope_of(self, node):
        current = node.parent
        while current is not None:
            if current.type in _FUNCTIONS[self.language]:
                return current
            current = current.parent
        return self.root

    def _binding_scope(self, node, name):
        """The function whose own names include ``name``, from the one
        around ``node`` outwards: a function that neither declares nor
        assigns the name (a closure, a callback, ``go func() {...}()``)
        reads the variable of the code around it. The file's root when no
        function binds it."""
        scope = self._scope_of(node)
        while scope is not self.root and name not in self._collect(scope):
            scope = self._scope_of(scope)
        return scope

    def _collect(self, scope):
        """name -> list of (binding node, value node or None) in one scope."""
        if scope.id in self._bindings:
            return self._bindings[scope.id]
        found = {}
        functions = _FUNCTIONS[self.language]
        single = _single_parameter(scope)
        if single is not None:
            # ``url => ...``: one parameter without parentheses
            found[text(single, self.content)] = [(single, None)]
        stack = list(scope.named_children)
        while stack:
            node = stack.pop()
            if node.type in functions:
                if self.language == "python" and node.type == "function_definition":
                    name = node.child_by_field_name("name")
                    found.setdefault(text(name, self.content), []).append((node, None))
                continue  # inner scopes bind their own names
            for name, value in self._binds(node):
                found.setdefault(name, []).append((node, value))
            stack.extend(node.named_children)
        self._bindings[scope.id] = found
        return found

    def _binds(self, node):
        """(name, value node or None) pairs that a node binds."""
        content, kind = self.content, node.type
        if self.language == "python":
            if kind in ("assignment", "augmented_assignment"):
                left = node.child_by_field_name("left")
                if left.type == "identifier":
                    value = (
                        node.child_by_field_name("right")
                        if kind == "assignment"
                        else None
                    )
                    return [(text(left, content), value)]
                return [(text(n, content), None) for n in _python_targets(left)]
            if kind == "with_item":
                # Only the target after ``as`` is bound, not the names the
                # context expression reads.
                value = node.child_by_field_name("value")
                if value is None or value.type != "as_pattern":
                    return []
                target = value.child_by_field_name("alias")
                if target is None:
                    return []
                return [(text(n, content), None) for n in _python_targets(target)]
            if kind in (
                "for_statement",
                "parameters",
                "lambda_parameters",
            ):
                target = node.child_by_field_name("left") or node
                return [(text(n, content), None) for n in _identifiers(target)]
            return []
        if self.language in ("javascript", "typescript"):
            if kind == "variable_declarator":
                if (
                    node.parent is not None
                    and node.parent.parent is not None
                    and node.parent.parent.type == "ambient_declaration"
                ):
                    return []  # ``declare const X`` gives no value
                name = node.child_by_field_name("name")
                if name.type == "identifier":
                    return [(text(name, content), node.child_by_field_name("value"))]
                return [(text(n, content), None) for n in _identifiers(name)]
            if kind in ("assignment_expression", "augmented_assignment_expression"):
                left = node.child_by_field_name("left")
                if left.type == "identifier":
                    return [(text(left, content), None)]
            if kind in ("formal_parameters", "for_in_statement", "catch_clause"):
                target = node.child_by_field_name("left") or node
                if kind == "catch_clause":
                    target = node.child_by_field_name("parameter")
                return [(text(n, content), None) for n in _identifiers(target)]
            if kind == "update_expression":
                return [
                    (text(n, content), None)
                    for n in node.named_children
                    if n.type == "identifier"
                ]
            return []
        if self.language == "go":
            if kind in ("var_spec", "const_spec"):
                names = node.children_by_field_name("name")
                value = node.child_by_field_name("value")
                values = value.named_children if value is not None else []
                return [
                    (
                        text(n, content),
                        values[i] if len(values) == len(names) else None,
                    )
                    for i, n in enumerate(names)
                ]
            if kind in ("short_var_declaration", "assignment_statement"):
                left = node.child_by_field_name("left").named_children
                right = node.child_by_field_name("right").named_children
                operator = node.child_by_field_name("operator")
                plain = kind == "short_var_declaration" or (
                    operator is not None and text(operator, content) == "="
                )
                paired = plain and len(right) == len(left)
                return [
                    (text(n, content), right[i] if paired else None)
                    for i, n in enumerate(left)
                    if n.type == "identifier"
                    # ``t := t`` (a loop variable copied for a closure, as
                    # before Go 1.22) holds the value of the name it copies:
                    # no binding of its own.
                    and not (
                        paired
                        and right[i].type == "identifier"
                        and text(right[i], content) == text(n, content)
                    )
                ]
            if kind in ("parameter_list", "range_clause"):
                target = node.child_by_field_name("left") or node
                return [(text(n, content), None) for n in _identifiers(target)]
            if kind in ("inc_statement", "dec_statement"):
                return [
                    (text(n, content), None)
                    for n in node.named_children
                    if n.type == "identifier"
                ]
            return []
        return []

    def binding(self, node):
        """(binding node, value node) of the identifier ``node`` when its name
        is bound exactly once, to a value, in the nearest scope binding it,
        before this use unless at module level, and not assigned elsewhere."""
        name = text(node, self.content)
        scope = self._scope_of(node)
        while True:
            bindings = self._collect(scope).get(name)
            if bindings:
                if len(bindings) != 1:
                    return None
                binding, value = bindings[0]
                if value is None or (
                    scope is not self.root and binding.start_byte > node.start_byte
                ):
                    return None
                if self._assigned_elsewhere(name, scope):
                    return None
                return binding, value
            if scope is self.root:
                return None
            scope = self._scope_of(scope)

    def parameter(self, node, reassigned=False):
        """(function, index, key) when the JavaScript/TypeScript identifier
        ``node`` names a parameter of its function that nothing in the
        function assigns again, else None. ``key`` is the property a
        destructured object parameter (``{ method, path }``) takes the name
        from, None for a plain parameter. With ``reassigned``, a parameter
        the function writes again also counts (what it holds before the
        writes: ``_parameter_start``)."""
        if self.language == "python":
            return self._python_parameter(node, reassigned)
        if self.language == "go":
            return self._go_parameter(node, reassigned)
        if self.language not in ("javascript", "typescript"):
            return None
        name = text(node, self.content)
        scope = self._binding_scope(node, name)
        if scope is self.root:
            return None
        bindings = self._collect(scope).get(name)
        if bindings and reassigned:
            bindings = [b for b in bindings if b[0].type == "formal_parameters"]
        if (
            bindings
            and len(bindings) > 1
            and (
                self._guards(scope, name) is not None
                or self._self_default(scope, name) is not None
            )
        ):
            # Reassigned only to normalise what a call leaves out or gives
            # in another shape (``if (x === undefined) x = ...``): the
            # parameter, where the call's argument settles each guard.
            bindings = [b for b in bindings if b[0].type == "formal_parameters"]
        if not bindings or len(bindings) != 1:
            return None
        single = _single_parameter(scope)
        if single is not None and bindings[0][0].id == single.id:
            return scope, 0, None
        if bindings[0][0].type != "formal_parameters":
            return None
        positional = [p for p in bindings[0][0].named_children if p.type != "comment"]
        for index, parameter in enumerate(positional):
            target = parameter.child_by_field_name("pattern") or parameter
            if target.type == "assignment_pattern":
                target = target.child_by_field_name("left")
            if (
                target is not None
                and target.type == "identifier"
                and (text(target, self.content) == name)
            ):
                return scope, index, None
            if target is not None and target.type == "object_pattern":
                key = _pattern_key(target, name, self.content)
                if key is not None:
                    return scope, index, key
                rest = _pattern_rest(target, name, self.content)
                if rest is not None:
                    return scope, index, rest
            if target is not None and target.type == "array_pattern":
                # ``([path, target]) => ...``: the element at that position,
                # a key of ``Fields`` written by position ("0", "1", ...).
                # Positions count the commas before an element, holes too.
                position = 0
                for element in target.children:
                    if element.type == ",":
                        position += 1
                    elif element.type == "identifier" and (
                        text(element, self.content) == name
                    ):
                        return scope, index, str(position)
        return None

    def _self_default(self, scope, name):
        """The fallback of the one statement of the function's own body that
        reassigns its JavaScript/TypeScript parameter ``name`` only to fill
        in a value the call leaves out (``x = x || {}``, ``x = x ?? d``,
        ``x ||= d``, ``x ??= d``), when no other code reassigns it; else
        None. A call passing an object or non-empty text keeps it."""
        bindings = self._collect(scope).get(name) or ()
        if not any(b[0].type == "formal_parameters" for b in bindings):
            return None
        others = [b for b, _ in bindings if b.type != "formal_parameters"]
        if len(others) != 1:
            return None
        binding = others[0]
        statement = binding.parent
        body = scope.child_by_field_name("body")
        if (
            statement is None
            or statement.type != "expression_statement"
            or body is None
            or statement.parent is None
            or statement.parent.id != body.id
        ):
            return None
        left = binding.child_by_field_name("left")
        right = binding.child_by_field_name("right")
        if left is None or right is None or text(left, self.content) != name:
            return None
        if binding.type == "augmented_assignment_expression":
            operator = binding.child_by_field_name("operator")
            if operator is None or text(operator, self.content) not in ("||=", "??="):
                return None
            return right
        if binding.type != "assignment_expression" or right.type != "binary_expression":
            return None
        operator = right.child_by_field_name("operator")
        first = right.child_by_field_name("left")
        if (
            operator is None
            or text(operator, self.content) not in ("||", "??")
            or first is None
            or first.type != "identifier"
            or text(first, self.content) != name
        ):
            return None
        return right.child_by_field_name("right")

    def _guards(self, scope, name):
        """The conditions of the ``if`` statements whose body reassigns the
        JavaScript/TypeScript parameter ``name`` of ``scope``, when every
        reassignment is a statement of such a body and each condition tests
        only the parameter (``_guard``); else None."""
        bindings = self._collect(scope).get(name) or ()
        if not any(b[0].type == "formal_parameters" for b in bindings):
            return None
        conditions = []
        for binding, _ in bindings:
            if binding.type == "formal_parameters":
                continue
            if binding.type != "assignment_expression":
                return None
            statement = binding.parent
            block = statement.parent if statement is not None else None
            if statement is None or statement.type != "expression_statement":
                return None
            guarded = (
                block.parent
                if block is not None and block.type == "statement_block"
                else block
            )
            if guarded is None or guarded.type != "if_statement":
                return None
            consequence = guarded.child_by_field_name("consequence")
            if consequence is None or not (
                consequence.id == statement.id or consequence.id == block.id
            ):
                return None
            condition = guarded.child_by_field_name("condition")
            if condition is None or not self._guard_shape(condition, name):
                return None
            conditions.append(condition)
        return conditions

    def _guard_shape(self, node, name):
        return self._guard(node, name, None, None, shape=True)

    def _guard(self, node, name, passed, index, shape=False):
        """Whether a guard on the parameter ``name`` holds for the call's
        arguments ``passed`` (``index`` the parameter's): ``x === undefined``
        (``==``, ``!==``, ``!=``, ``null``, ``typeof x === "undefined"``),
        ``Array.isArray(x)``, ``x`` and their negation. True or False; None
        where the argument does not settle it. With ``shape``, whether the
        condition is such a guard at all."""
        while node is not None and node.type == "parenthesized_expression":
            inner = [c for c in node.named_children if c.type != "comment"]
            node = inner[0] if len(inner) == 1 else None
        if node is None:
            return False if shape else None
        content = self.content
        missing = None
        value = None
        if not shape:
            missing = index not in passed or index in passed.undefined
            value = passed.get(index)
        if node.type == "identifier":
            if text(node, content) != name:
                return False if shape else None
            if shape:
                return True
            if missing:
                return False
            if isinstance(value, Fields) or (
                isinstance(value, str) and value and PLACEHOLDER not in value
            ):
                return True
            return None
        if node.type == "unary_expression":
            operator = node.child_by_field_name("operator")
            if operator is None or text(operator, content) != "!":
                return False if shape else None
            decided = self._guard(
                node.child_by_field_name("argument"), name, passed, index, shape
            )
            if shape or decided is None:
                return decided
            return not decided
        if node.type == "call_expression":
            function = node.child_by_field_name("function")
            arguments = node.child_by_field_name("arguments")
            given = [
                c
                for c in (arguments.named_children if arguments else ())
                if c.type != "comment"
            ]
            if (
                function is None
                or text(function, content) != "Array.isArray"
                or len(given) != 1
                or given[0].type != "identifier"
                or text(given[0], content) != name
            ):
                return False if shape else None
            if shape:
                return True
            if index in getattr(passed, "lists", ()):
                return True
            if missing or isinstance(value, Fields):
                return False
            return None
        if node.type == "binary_expression":
            operator = node.child_by_field_name("operator")
            operator = text(operator, content) if operator is not None else None
            left = node.child_by_field_name("left")
            right = node.child_by_field_name("right")
            if (
                operator not in ("===", "==", "!==", "!=")
                or left is None
                or right is None
            ):
                return False if shape else None
            sides = [left, right]
            tested = None
            for this, other in (sides, sides[::-1]):
                if this.type == "identifier" and text(this, content) == name:
                    if other.type in ("undefined", "null") or text(other, content) in (
                        "undefined",
                        "null",
                    ):
                        tested = (
                            "null" if text(other, content) == "null" else "undefined"
                        )
                elif (
                    this.type == "unary_expression"
                    and text(this, content) == f"typeof {name}"
                    and other.type == "string"
                    and text(other, content)[1:-1] == "undefined"
                ):
                    tested = "undefined"
            if tested is None:
                return False if shape else None
            if shape:
                return True
            known = isinstance(value, Fields) or (
                isinstance(value, str) and value and PLACEHOLDER not in value
            )
            if operator in ("==", "!="):
                equal = True if missing else (False if known else None)
            elif tested == "undefined":
                equal = True if missing else (False if index in passed else None)
            else:
                equal = False if known else None
            if equal is None:
                return None
            return equal if operator in ("===", "==") else not equal
        return False if shape else None

    def _python_parameter(self, node, reassigned=False):
        """(function, index, None) when the Python identifier ``node`` names
        a positional parameter of the ``def`` around it that nothing in the
        function assigns again (index counted from the first parameter,
        ``self`` included), else None."""
        name = text(node, self.content)
        scope = self._binding_scope(node, name)
        if scope is self.root or scope.type != "function_definition":
            return None
        bindings = self._collect(scope).get(name)
        if bindings and reassigned:
            bindings = [b for b in bindings if b[0].type == "parameters"]
        if not bindings or len(bindings) != 1 or bindings[0][0].type != "parameters":
            return None
        for index, parameter in enumerate(python_parameters(scope, self.content)):
            if parameter is None:
                return None
            if parameter[0] == name:
                return scope, index, None
        return None

    def _go_parameter(self, node, reassigned=False):
        """(function, index, None) when the Go identifier ``node`` names a
        parameter (not the receiver or a result) of the function or method
        declaration around it, or of a function literal a function binds to
        a name (``_go_named_literal``), that nothing in the function assigns
        again (a closure reads it too: ``_binding_scope``)."""
        name = text(node, self.content)
        scope = self._binding_scope(node, name)
        if scope is self.root or (
            scope.type not in ("function_declaration", "method_declaration")
            and not _go_named_literal(scope)
        ):
            return None
        bindings = self._collect(scope).get(name)
        parameters = scope.child_by_field_name("parameters")
        if bindings and reassigned and parameters is not None:
            bindings = [b for b in bindings if b[0].id == parameters.id]
        if (
            not bindings
            or len(bindings) != 1
            or parameters is None
            or bindings[0][0].id != parameters.id
        ):
            return None
        for index, found in enumerate(go_parameters(scope, self.content)):
            if found is None:
                return None
            if found == name:
                return scope, index, None
        return None

    def _default(self, function, index):
        """The default value node of parameter ``index`` of ``function``."""
        if self.language == "python":
            found = python_parameters(function, self.content)
            if index < len(found) and found[index] is not None:
                return found[index][1]
            return None
        if _single_parameter(function) is not None:
            return None
        parameters = function.child_by_field_name("parameters")
        if parameters is None:
            return None
        positional = [p for p in parameters.named_children if p.type != "comment"]
        if index >= len(positional):
            return None
        parameter = positional[index]
        pattern = parameter.child_by_field_name("pattern") or parameter
        if pattern.type == "assignment_pattern":
            return pattern.child_by_field_name("right")
        return parameter.child_by_field_name("value")

    def _passed(self, node, depth, reassigned=False):
        """The value a call passes to the parameter ``node`` names: text,
        ``Fields`` for an object literal, None when not known."""
        parameter = self.parameter(node, reassigned)
        if parameter is None:
            return None
        function, index, key = parameter
        if function.id not in self.substitutions:
            self.parameters_seen[function.id] = function
            # A property destructured from an object parameter reads only
            # that property of the argument: (index, key).
            self.indexes_seen.setdefault(function.id, set()).add(
                (index, key) if isinstance(key, str) else index
            )
            return None
        passed = self.substitutions[function.id]
        name = text(node, self.content)
        for condition in self._guards(function, name) or ():
            if self._guard(condition, name, passed, index) is not False:
                # The guard may hold: the reassigned value is not folded.
                return None
        if key is not None:
            # A destructured property of the object the call passes.
            fields = passed.get(index)
            if not isinstance(fields, Fields):
                return None
            if isinstance(key, _Rest):
                return fields.without(key.keys)
            if key in fields:
                return fields[key]
            if fields.open:
                return None
            default = _pattern_default(function, index, key, self.content)
            return None if default is None else self.argument(default, depth + 1)
        fallback = self._self_default(function, name)
        if index in getattr(passed, "undefined", ()) and key is None:
            # The call passes a value that is undefined (a parameter its own
            # caller leaves out): as if left out.
            default = self._default(function, index)
            if default is None and fallback is not None:
                default = fallback
            return None if default is None else self.argument(default, depth + 1)
        if index in passed:
            given = passed[index]
            if (
                fallback is not None
                and not isinstance(given, Fields)
                and (not given or PLACEHOLDER in given)
            ):
                # Empty or unknown text may be replaced by the fallback.
                return None
            return given
        # An argument the call leaves out takes the default, then the
        # fallback the body fills it in with.
        default = self._default(function, index)
        if default is None and fallback is not None:
            return self.argument(fallback, depth + 1)
        return None if default is None else self.argument(default, depth + 1)

    def _omitted(self, node):
        """Whether ``node`` is a JavaScript/TypeScript parameter, without a
        default, that the call being folded leaves out (it is undefined):
        the call passes fewer arguments and spreads none
        (``Arguments.spread``)."""
        if (
            self.language not in ("javascript", "typescript")
            or node is None
            or node.type != "identifier"
            or self.binding(node) is not None
        ):
            return False
        parameter = self.parameter(node)
        if parameter is None:
            return False
        function, index, key = parameter
        passed = self.substitutions.get(function.id)
        if key is not None and passed is not None and not isinstance(key, _Rest):
            # A destructured property the passed object literal lacks.
            fields = passed.get(index)
            return (
                isinstance(fields, Fields)
                and not fields.open
                and key not in fields
                and _pattern_default(function, index, key, self.content) is None
            )
        if passed is not None and index in getattr(passed, "undefined", ()):
            return key is None and self._default(function, index) is None
        if (
            key is not None
            or passed is None
            or index in passed
            or getattr(passed, "spread", True)
        ):
            return False
        return self._default(function, index) is None

    def go_struct(self, node, depth=0):
        """``StructFields`` of a Go struct literal whose elements are all
        keyed by field name (``Config{Topic: t}``, ``&Config{...}``), each
        field's value folded; None for anything else."""
        if node is not None and node.type == "unary_expression":
            operator = node.child_by_field_name("operator")
            if operator is None or text(operator, self.content) != "&":
                return None
            node = node.child_by_field_name("operand")
        if node is None or node.type != "composite_literal":
            return None
        kind = node.child_by_field_name("type")
        body = node.child_by_field_name("body")
        if kind is None or kind.type not in ("type_identifier", "qualified_type"):
            return None
        fields = StructFields()
        for element in body.named_children if body is not None else ():
            if element.type == "comment":
                continue
            if element.type != "keyed_element" or len(element.named_children) != 2:
                return None
            key, value = element.named_children
            key = key.named_children[0] if key.named_children else key
            value = value.named_children[0] if value.named_children else value
            if key.type not in ("field_identifier", "identifier"):
                return None
            fields[text(key, self.content)] = self.evaluate(value, depth + 1)
        return fields

    def _parameter_field(self, node, depth):
        """``p.F`` with ``p`` a Go parameter that its function neither
        assigns, writes a field of, nor takes the address of: the text the
        call passes for field ``F`` of a struct literal (``StructFields``);
        PLACEHOLDER when not known, recording the parameter in
        ``parameters_seen`` when no call passes it here. None for any other
        selector."""
        operand = node.child_by_field_name("operand")
        field = node.child_by_field_name("field")
        if operand is None or field is None or operand.type != "identifier":
            return None
        parameter = self.parameter(operand)
        if parameter is None:
            return None
        function = parameter[0]
        name = text(operand, self.content)
        stack = [function.child_by_field_name("body")]
        while stack:
            current = stack.pop()
            if current is None:
                continue
            if current.type in (
                "assignment_statement",
                "inc_statement",
                "dec_statement",
            ):
                left = current.child_by_field_name("left") or current
                for target in left.named_children:
                    if (
                        target.type == "selector_expression"
                        and text(target.child_by_field_name("operand"), self.content)
                        == name
                    ):
                        return None
            if current.type == "unary_expression":
                operator = current.child_by_field_name("operator")
                inner = current.child_by_field_name("operand")
                if (
                    operator is not None
                    and text(operator, self.content) == "&"
                    and inner is not None
                    and text(inner, self.content).split(".")[0] == name
                ):
                    return None
            stack.extend(current.named_children)
        passed = self._passed(operand, depth)
        if isinstance(passed, StructFields):
            return passed.get(text(field, self.content), PLACEHOLDER)
        return PLACEHOLDER

    def _parameter_method(self, call, function):
        """``p.M()`` with ``p`` a Go parameter: the text method ``M`` of
        what the call passes returns (``Methods``); PLACEHOLDER when not
        known, recording the parameter in ``parameters_seen`` when no call
        passes it here. None for any other call."""
        arguments = call.child_by_field_name("arguments")
        if (
            function is None
            or function.type != "selector_expression"
            or arguments is None
            or any(c.type != "comment" for c in arguments.named_children)
        ):
            return None
        operand = function.child_by_field_name("operand")
        field = function.child_by_field_name("field")
        if operand is None or field is None or operand.type != "identifier":
            return None
        parameter = self.parameter(operand)
        if parameter is None:
            return None
        function_node, index, _ = parameter
        if function_node.id not in self.substitutions:
            self.parameters_seen[function_node.id] = function_node
            self.indexes_seen.setdefault(function_node.id, set()).add(index)
            return PLACEHOLDER
        passed = self.substitutions[function_node.id].get(index)
        methods = getattr(passed, "methods", None) or {}
        return methods.get(text(field, self.content), PLACEHOLDER)

    def argument(self, node, depth=0):
        """An argument's value: ``Fields`` for a JavaScript/TypeScript
        object literal of fixed keys, else its text."""
        while (
            node is not None
            and node.type
            in ("as_expression", "satisfies_expression", "non_null_expression")
            and self.language in ("javascript", "typescript")
        ):
            # ``{...} as Options``: the value under the type.
            node = next((c for c in node.named_children if c.type != "comment"), None)
        if node is not None and node.type == "object":
            fields = Fields()
            for pair in node.named_children:
                if pair.type == "comment":
                    continue
                if pair.type == "spread_element":
                    # ``{...given, key: value}``: the spread object's keys,
                    # which win over the keys written before it; one that is
                    # not known may hold any key.
                    spread = (
                        self.argument(pair.named_children[0], depth + 1)
                        if pair.named_children and depth <= _CALL_FOLD_DEPTH
                        else None
                    )
                    if isinstance(spread, Fields):
                        fields.update(spread)
                        fields.open = fields.open or spread.open
                    else:
                        fields.clear()
                        fields.open = True
                    continue
                if pair.type == "shorthand_property_identifier":
                    fields[text(pair, self.content)] = self.evaluate(pair, depth)
                    continue
                key = (
                    pair.child_by_field_name("key" if pair.type == "pair" else "name")
                    if pair.type in ("pair", "method_definition")
                    else None
                )
                if key is not None and key.type == "computed_property_name":
                    # ``{ [verb.toLowerCase()]: handler }``: the key its
                    # expression folds to; one not known may be any key.
                    inner = next(
                        (c for c in key.named_children if c.type != "comment"), None
                    )
                    name = self.evaluate(inner, depth) if inner is not None else None
                    if not isinstance(name, str) or any(
                        m in name for m in (PLACEHOLDER, ITEMS, ALTERNATIVES)
                    ):
                        fields.open = True
                        continue
                    fields[name] = self.evaluate(
                        pair.child_by_field_name("value"), depth
                    )
                    continue
                if key is None or key.type not in (
                    "property_identifier",
                    "string",
                    "number",
                ):
                    return PLACEHOLDER
                name = text(key, self.content)
                if key.type == "string":
                    name = name[1:-1]
                fields[name] = self.evaluate(pair.child_by_field_name("value"), depth)
                if pair.type == "method_definition":
                    fields[name] = PLACEHOLDER
            return fields
        if (
            node is not None
            and node.type == "identifier"
            and self.language in ("javascript", "typescript")
        ):
            bound = self.binding(node)
            if bound is None:
                # A parameter passed on whole: the object literal its own
                # caller gives it.
                passed = self._passed(node, depth)
                if isinstance(passed, Fields):
                    return passed
            elif (
                bound[1].type == "object"
                and depth <= _CALL_FOLD_DEPTH
                and not self._key_written(node, None)
            ):
                # A name bound once to an object literal no code writes a
                # property of.
                return self.argument(bound[1], depth + 1)
            elif (
                bound[1].type == "identifier"
                and depth <= _CALL_FOLD_DEPTH
                and not self._key_written(node, None)
            ):
                # Another name for an object (``const operations =
                # endpoints``).
                return self.argument(bound[1], depth + 1)
        return self.evaluate(node, depth)

    def _field(self, node, depth):
        """``param.key`` of a parameter given an object literal: its text,
        ``_MISSING`` when the literal has no such key, None when unknown."""
        if node.type != "member_expression":
            return None
        owner = node.child_by_field_name("object")
        key = node.child_by_field_name("property")
        if owner.type != "identifier" or key.type != "property_identifier":
            return None
        if self.binding(owner) is not None:
            return None
        fields = self._passed(owner, depth)
        if not isinstance(fields, Fields):
            return None
        return fields.lookup(text(key, self.content))

    def _format(self, template, arguments, depth):
        """``template.format(...)``: each ``{}``, ``{0}`` or ``{name}`` field
        takes the argument it names; a field with a conversion, a format
        spec, an attribute or an index, or naming no argument, is unknown."""
        positional, keywords = [], {}
        for argument in arguments.named_children if arguments is not None else ():
            if argument.type == "keyword_argument":
                name = text(argument.child_by_field_name("name"), self.content)
                keywords[name] = argument.child_by_field_name("value")
            elif argument.type in ("list_splat", "dictionary_splat"):
                return re.sub(r"\{[^{}]*\}", PLACEHOLDER, template)
            elif argument.type != "comment":
                positional.append(argument)
        automatic = iter(range(len(positional) + 1))

        def field(match):
            name = match.group(1)
            if name == "":
                index = next(automatic)
                chosen = positional[index] if index < len(positional) else None
            elif name.isdigit():
                index = int(name)
                chosen = positional[index] if index < len(positional) else None
            elif name.isidentifier():
                chosen = keywords.get(name)
            else:
                chosen = None
            if chosen is None:
                return PLACEHOLDER
            return self.part(self.evaluate(chosen, depth + 1))

        parts = re.split(r"(\{\{|\}\}|\{[^{}]*\})", template)
        out = []
        for part in parts:
            if part == "{{":
                out.append("{")
            elif part == "}}":
                out.append("}")
            elif part.startswith("{") and part.endswith("}"):
                inner = re.fullmatch(r"\{(\w*)\}", part)
                out.append(field(inner) if inner else PLACEHOLDER)
            else:
                out.append(part)
        return "".join(out)

    def _sprintf(self, template, arguments, depth):
        """``fmt.Sprintf(template, arguments...)``: a plain ``%s``, ``%v`` or
        ``%d`` takes the text of the argument it consumes; a verb with
        flags, width or precision, ``%q``, ``%x`` and a spread argument
        (``args...``) leave unknown text; ``%%`` is ``%``."""
        values = iter(arguments)
        spread = any(a.type == "variadic_argument" for a in arguments)

        def verb(match):
            written = match.group(0)
            if written == "%%":
                return "%"
            argument = next(values, None)
            if spread or argument is None or written not in ("%s", "%v", "%d"):
                return PLACEHOLDER
            return self.part(self.evaluate(argument, depth + 1))

        return re.sub(r"%%|%[-+# 0]*\d*(?:\.\d+)?[a-zA-Z]", verb, template)

    def _python_item(self, node, depth):
        """``name[key]`` of a name bound once to a dictionary literal and a
        key that folds to text one of its string keys has: that value; None
        when it is not such a lookup."""
        owner = node.child_by_field_name("value")
        if owner is None or owner.type != "identifier":
            return None
        found = self.binding(owner)
        if found is None or found[1].type != "dictionary":
            return None
        subscripts = node.children_by_field_name("subscript")
        if len(subscripts) != 1:
            return None
        key = self.evaluate(subscripts[0], depth + 1)
        if PLACEHOLDER in key:
            return None
        matched = [
            pair.child_by_field_name("value")
            for pair in found[1].named_children
            if pair.type == "pair"
            and pair.child_by_field_name("key").type == "string"
            and _python_string(pair.child_by_field_name("key"), self.content) == key
        ]
        if len(matched) != 1 or any(
            c.type == "dictionary_splat" for c in found[1].named_children
        ):
            return None
        if self._item_assigned(owner):
            return None
        return self.evaluate(matched[0], depth + 1)

    def _item_assigned(self, owner):
        """Some statement of the file assigns an item of the dictionary
        ``owner`` names (``name[key] = ...``) or calls a method on it that
        could change it (``update``, ``setdefault``, ``pop``)."""
        name = text(owner, self.content)
        for node in _python_nodes(self.root):
            if node.type in ("assignment", "augmented_assignment"):
                left = node.child_by_field_name("left")
                if (
                    left is not None
                    and left.type == "subscript"
                    and text(left.child_by_field_name("value"), self.content) == name
                ):
                    return True
            elif node.type == "attribute":
                if text(
                    node.child_by_field_name("object"), self.content
                ) == name and text(
                    node.child_by_field_name("attribute"), self.content
                ) in ("update", "setdefault", "pop", "popitem", "clear"):
                    return True
        return False

    def _decided(self, node, depth):
        """True or False where a condition tests a known string with
        ``startsWith``/``endsWith``/``includes`` (Python ``startswith``/
        ``endswith``, ``in``) or compares two known strings, None where the
        value does not settle it."""
        while node is not None and node.type == "parenthesized_expression":
            inner = [c for c in node.named_children if c.type != "comment"]
            node = inner[0] if len(inner) == 1 else None
        if node is None:
            return None
        content = self.content
        if node.type == "identifier":
            return self._truthy(node)
        if node.type in ("unary_expression", "not_operator"):
            operator = node.child_by_field_name("operator")
            argument = node.child_by_field_name("argument") or (
                node.named_children[-1] if node.named_children else None
            )
            if operator is not None and text(operator, content) not in ("!", "not"):
                return None
            decided = self._decided(argument, depth)
            return None if decided is None else not decided
        if node.type in ("call_expression", "call"):
            function = node.child_by_field_name("function")
            arguments = node.child_by_field_name("arguments")
            if function is None or arguments is None:
                return None
            if function.type == "member_expression":
                obj = function.child_by_field_name("object")
                method = function.child_by_field_name("property")
            elif function.type == "attribute":
                obj = function.child_by_field_name("object")
                method = function.child_by_field_name("attribute")
            else:
                return None
            given = [c for c in arguments.named_children if c.type != "comment"]
            if obj is None or method is None or len(given) != 1:
                return None
            if self.language in ("javascript", "typescript"):
                # ``text.match(/re/)``, ``/re/.test(text)``: whether the
                # regex finds a match in the known text.
                written = text(method, content)
                if written == "match" and given[0].type == "regex":
                    return self._regex_finds(given[0], obj, depth)
                if written == "test" and obj.type == "regex":
                    return self._regex_finds(obj, given[0], depth)
            test = _STRING_TESTS.get((self.language == "python", text(method, content)))
            if test is None:
                return None
            return _string_test(
                test, self.evaluate(obj, depth + 1), self.evaluate(given[0], depth + 1)
            )
        if node.type in ("binary_expression", "comparison_operator"):
            values = [c for c in node.named_children if c.type != "comment"]
            operators = [text(c, content) for c in node.children if not c.is_named]
            if len(values) != 2 or len(operators) != 1:
                return None
            operator = operators[0]
            if operator in ("in", "not in") and self.language == "python":
                found = _string_test(
                    "includes",
                    self.evaluate(values[1], depth + 1),
                    self.evaluate(values[0], depth + 1),
                )
                if found is None:
                    return None
                return found if operator == "in" else not found
            if operator not in ("===", "!==", "==", "!="):
                return None
            nullish = self._nullish_test(values, operator)
            if nullish is not None:
                return nullish
            left, right = (self.evaluate(v, depth + 1) for v in values)
            if not all(_settled(v) and PLACEHOLDER not in v for v in (left, right)):
                return None
            return (left == right) == (operator in ("===", "=="))
        return None

    def _nullish_test(self, values, operator):
        """True or False where a JavaScript/TypeScript comparison tests a
        parameter against ``null`` or ``undefined`` and the call settles
        it (see ``_parameter_holds``). None otherwise."""
        if self.language not in ("javascript", "typescript"):
            return None
        content = self.content
        for this, other in (values, values[::-1]):
            literal = text(other, content)
            if this.type != "identifier" or literal not in ("null", "undefined"):
                continue
            held = self._parameter_holds(this)
            if held is None:
                return None
            if operator in ("==", "!="):
                equal = held in ("null", "undefined")
            else:
                equal = held == literal
            return equal if operator in ("===", "==") else not equal
        return None

    def _truthy(self, node):
        """True or False where a JavaScript/TypeScript condition is a bare
        parameter the call settles: an omitted argument whose default is
        ``null``, ``undefined``, ``''``, ``0`` or ``false`` (or that has no
        default) is falsy, an argument with written text is truthy. None
        otherwise."""
        if self.language not in ("javascript", "typescript"):
            return None
        held = self._parameter_holds(node)
        if held is None:
            return None
        return held not in ("null", "undefined", "falsy")

    def _parameter_holds(self, identifier):
        """What a JavaScript/TypeScript parameter named by ``identifier``
        holds in the call being folded: ``"null"`` or ``"undefined"`` (an
        argument written as that literal, an omitted one without a default
        or with that default), ``"falsy"`` for a default of ``''``/``0``/
        ``false``, ``"value"`` for any other literal default or a passed
        argument with written text (a string, a template with fixed parts);
        None where the call does not settle it."""
        content = self.content
        parameter = self.parameter(identifier)
        if parameter is None or parameter[2] is not None:
            return None
        function, index, _ = parameter
        if function.id not in self.substitutions:
            return None
        passed = self.substitutions[function.id]
        written = getattr(passed, "nulls", {}).get(index)
        if written is not None:
            return written
        if index in passed and index not in passed.undefined:
            value = passed.get(index)
            if isinstance(value, Fields) or (
                # Text with a written part is neither empty nor null.
                isinstance(value, str) and value.replace(PLACEHOLDER, "")
            ):
                return "value"
            return None
        if getattr(passed, "spread", False):
            return None
        default = self._default(function, index)
        if default is None:
            return "undefined"
        written = text(default, content)
        if written in ("null", "undefined"):
            return written
        if written in ("''", '""', "``", "0", "false"):
            return "falsy"
        if default.type in ("string", "number", "true", "template_string"):
            return "value"
        return None

    def _regex_finds(self, regex, subject, depth):
        """Whether the JavaScript regex literal finds a match in the text
        ``subject`` folds to: True or False, None where the text does not
        settle it. Text with unknown parts settles only a pattern of plain
        characters anchored at the start (``/^http/``), by its known
        start."""
        compiled = _script_regex(regex, self.content)
        value = self.evaluate(subject, depth + 1)
        if compiled is None or not _settled(value):
            return None
        pattern = compiled[0]
        if PLACEHOLDER not in value:
            return pattern.search(value) is not None
        known = value.split(PLACEHOLDER, 1)[0]
        literal = pattern.pattern[1:] if pattern.pattern.startswith("^") else None
        if (
            literal is None
            or pattern.flags & re.IGNORECASE
            or not re.fullmatch(r"[A-Za-z0-9_/:-]+", literal)
        ):
            return None
        if known.startswith(literal):
            return True
        if literal.startswith(known):
            return None
        return False

    def _unwritten(self, node, depth):
        """Whether the JavaScript/TypeScript variable ``node`` reads is still
        undefined there: declared without a value (``let path;``), and every
        assignment of it either comes later, sits in a branch the read is
        not in, or sits under ``if`` conditions the folded values decide
        against (``if (method === "GET") path = ...`` read with method
        "POST"). Not in a loop."""
        if (
            self.language not in ("javascript", "typescript")
            or node is None
            or node.type != "identifier"
        ):
            return False
        name = text(node, self.content)
        scope = self._binding_scope(node, name)
        bindings = self._collect(scope).get(name) or ()
        declared = [b for b, _ in bindings if b.type == "variable_declarator"]
        if len(declared) != 1 or declared[0].child_by_field_name("value") is not None:
            return False
        holder = declared[0].parent
        if holder is None or holder.type not in (
            "lexical_declaration",
            "variable_declaration",
        ):
            return False
        position = node.start_byte
        for binding, _ in bindings:
            if self._in_loop(binding, scope):
                return False
            if binding.type == "variable_declarator":
                continue
            if binding.type != "assignment_expression":
                return False
            if binding.start_byte >= position:
                continue
            statement = self._statement_at(binding, scope, position)
            if statement is None:
                continue
            current = binding
            skipped = False
            while current.id != statement.id and not skipped:
                parent = current.parent
                if parent.type == "else_clause":
                    parent, current = parent.parent, parent
                if parent.type == "if_statement":
                    taken = self._decided(
                        parent.child_by_field_name("condition"), depth
                    )
                    in_else = current.type == "else_clause"
                    # An undecided condition may run the write; one further
                    # out may still decide against it.
                    skipped = taken is not None and taken == in_else
                current = parent
            if not skipped:
                return False
        return True

    def _name(self, node, depth):
        found = self.binding(node)
        if found is None:
            value = self._destructured(node, depth)
            if value is not None:
                return value
            name = text(node, self.content)
            if name in self.externals and not self._bound(node):
                return self.externals[name]
            element = self._loop_element(node, depth)
            if element is None:
                element = self._iterated_element(node, depth)
            if element is not None:
                return element
            invoked = self._invoked_argument(node)
            if invoked is not None:
                return self.evaluate(invoked, depth + 1)
            value = self._reassigned(node, depth)
            if value is not None:
                return value
            value = self._passed(node, depth)
            return PLACEHOLDER if value is None or isinstance(value, Fields) else value
        return self._fold(found[0].id, found[1], depth)

    def _destructured(self, node, depth):
        """The value of a JavaScript/TypeScript name an object pattern
        declares once (``const { url, init } = value``, also ``{ url: u =
        fallback }``): the property of the value it takes, read as
        ``object_field`` reads one (object literals, names bound to them,
        parameters given them, ``this`` methods returning one, awaited).
        None when this does not apply or the value is not known."""
        if self.language not in ("javascript", "typescript"):
            return None
        name = text(node, self.content)
        scope = self._binding_scope(node, name)
        bindings = self._collect(scope).get(name, [])
        if len(bindings) != 1 or self._assigned_elsewhere(name, scope):
            return None
        declarator, value = bindings[0]
        if declarator.type != "variable_declarator" or value is not None:
            return None
        if scope is not self.root and declarator.start_byte > node.start_byte:
            return None
        pattern = declarator.child_by_field_name("name")
        given = declarator.child_by_field_name("value")
        if pattern is None or pattern.type != "object_pattern" or given is None:
            return None
        for key, local, default in _pattern_entries(pattern, self.content):
            if text(local, self.content) != name:
                continue
            found = self.object_field(given, key, depth + 1)
            if found is _MISSING:
                return PLACEHOLDER if default is None else self.evaluate(default, depth)
            return found if isinstance(found, str) else None
        return None

    def _bound_locally(self, node):
        """Whether the identifier ``node`` is bound once, in a function."""
        return self.binding(node) is not None and (
            self._binding_scope(node, text(node, self.content)) is not self.root
        )

    def _bound_to_call(self, node):
        """Whether the identifier ``node`` is bound once to what a call, or
        an awaited call, returns."""
        found = self.binding(node)
        if found is None:
            return False
        value = found[1]
        while value.type in ("await_expression", "parenthesized_expression"):
            value = next((c for c in value.named_children if c.type != "comment"), None)
            if value is None:
                return False
        return value.type == "call_expression"

    def _kept_or_replaced(self, node):
        """(first value, replacements) of the local variable ``node`` names
        when a function gives it a value once and otherwise only writes it
        as ``name = other || name`` (``?? name``, Python ``other or name``),
        as hooks run in a loop do (``params = (await hook(params)) ||
        params``): each such write keeps the value or replaces it with
        ``other``, wherever it runs, so the variable holds the first value
        or one of the replacements. None for any other name."""
        if self.language not in ("javascript", "typescript", "python"):
            return None
        name = text(node, self.content)
        scope = self._binding_scope(node, name)
        if scope is self.root:
            return None
        bindings = sorted(
            self._collect(scope).get(name, []), key=lambda b: b[0].start_byte
        )
        if len(bindings) < 2:
            return None
        (first, value), rest = bindings[0], bindings[1:]
        if value is None or self._in_loop(first, scope):
            return None
        if self._fallback_to(first, name) is not None:
            return None
        replacements = []
        for binding, _ in rest:
            other = self._fallback_to(binding, name)
            if other is None:
                return None
            replacements.append(other)
        return value, replacements

    def _fallback_to(self, binding, name):
        """``other`` when the write ``binding`` is ``name = other || name``
        (``??``; Python ``other or name``), else None."""
        if binding.type not in ("assignment_expression", "assignment"):
            return None
        right = binding.child_by_field_name("right")
        while right is not None and right.type == "parenthesized_expression":
            right = next((c for c in right.named_children if c.type != "comment"), None)
        if right is None or right.type not in ("binary_expression", "boolean_operator"):
            return None
        operator = right.child_by_field_name("operator")
        if operator is None or operator.type not in ("||", "??", "or"):
            return None
        kept = right.child_by_field_name("right")
        if (
            kept is None
            or kept.type != "identifier"
            or text(kept, self.content) != name
        ):
            return None
        return right.child_by_field_name("left")

    def _either_field(self, kept, key, depth):
        """``key`` of a variable ``_kept_or_replaced`` reads: the first
        value's, when every replacement gives the same; the alternatives,
        unknown ones included, where alternatives fold; else None."""
        first, replacements = kept
        found = self.object_field(first, key, depth + 1)
        if not isinstance(found, str):
            return None
        values = [found]
        for other in replacements:
            value = self.object_field(other, key, depth + 1)
            values.append(value if isinstance(value, str) else PLACEHOLDER)
        values = list(dict.fromkeys(v for value in values for v in alternatives(value)))
        if len(values) == 1:
            return values[0]
        if _CHOICES.get() and all(v and ITEMS not in v for v in values):
            return ALTERNATIVES.join(values)
        return None

    def _reassigned(self, node, depth):
        """The value of a function's local variable written more than once
        (``let url = base; if (q) url = `${url}?${q}```, ``path += "/x"``)
        where ``node`` reads it, from the writes before the read in source
        order: a write in the statement list the read is in, or one around
        it, replaces what came before; a write in a branch the read is not
        in adds what it writes to the values. The values are the
        alternatives of what the variable may hold (``alternatives_fold``),
        else their one text, else PLACEHOLDER. None when this does not
        apply: a name bound once, at module level, as a parameter, in a
        loop or by any write the folder cannot read."""
        name = text(node, self.content)
        scope = self._binding_scope(node, name)
        if scope is self.root:
            return None
        bindings = self._collect(scope).get(name, [])
        if len(bindings) < 2:
            return None
        return self._value_before(name, scope, bindings, node, depth)

    def _value_before(self, name, scope, bindings, node, depth, position=None):
        """What ``name`` holds at ``position`` (``node``'s start by default):
        writes are taken statement by statement in the statement lists
        around the position. A write that is itself such a statement
        replaces the values; a compound statement holding writes adds what
        they write, or replaces the values with what its branches end with
        when it is an ``if`` with an ``else`` and every branch writes."""
        if position is None:
            position = node.start_byte
        key = ("reassigned", name, scope.id, position)
        if key in self._active or depth >= _MAX_DEPTH:
            return PLACEHOLDER
        for binding, _ in bindings:
            if self._in_loop(binding, scope):
                return None
        groups = []
        for binding, value in sorted(bindings, key=lambda b: b[0].start_byte):
            if binding.start_byte >= position:
                continue
            if binding.start_byte <= position < binding.end_byte:
                continue  # the read is part of this write's value
            statement = self._statement_at(binding, scope, position)
            if statement is None:
                continue  # another branch than the one the read is in
            if groups and groups[-1][0].id == statement.id:
                groups[-1][1].append((binding, value))
            else:
                groups.append((statement, [(binding, value)]))
        values = None
        self._active.add(key)
        try:
            for statement, writes in groups:
                direct = len(writes) == 1 and self._wraps(statement, writes[0][0])
                if direct:
                    binding, value = writes[0]
                    if binding.type in ("variable_declarator", "var_spec") and (
                        value is None
                    ):
                        continue  # ``let url;``: written later
                    written = self._written(
                        name, scope, bindings, binding, value, depth
                    )
                    if written is None:
                        return None
                    values = list(alternatives(written))
                    continue
                ends = self._branch_ends(statement)
                if ends is not None and len(ends) == 2:
                    # An ``if``/``else`` whose condition the folded values
                    # decide runs one branch.
                    taken = self._decided(
                        statement.child_by_field_name("condition"), depth + 1
                    )
                    if taken is not None:
                        ends = [ends[0]] if taken else [ends[1]]
                if ends is not None:
                    found = []
                    for end in ends:
                        held = self._value_before(
                            name, scope, bindings, None, depth + 1, end
                        )
                        if held is None:
                            return None
                        found.extend(alternatives(held))
                    values = found
                    continue
                if (
                    statement.type == "if_statement"
                    and statement.child_by_field_name("alternative") is None
                    and not any(
                        c.type in ("elif_clause", "else_clause")
                        for c in statement.named_children
                    )
                ):
                    # An ``if`` without ``else`` whose condition the
                    # folded values decide either never writes or always
                    # runs its writes; the last one is what is held.
                    taken = self._decided(
                        statement.child_by_field_name("condition"), depth + 1
                    )
                    if taken is False:
                        continue
                    if taken:
                        writes, values = writes[-1:], []
                for binding, value in writes:
                    written = self._written(
                        name, scope, bindings, binding, value, depth
                    )
                    if written is None:
                        return None
                    values = (values or []) + alternatives(written)
        finally:
            self._active.discard(key)
        if values is None:
            return None
        values = list(dict.fromkeys(values))
        if len(values) == 1:
            return values[0]
        if _CHOICES.get() and all(
            isinstance(v, str) and v and ITEMS not in v for v in values
        ):
            return ALTERNATIVES.join(values)
        return PLACEHOLDER

    def _written(self, name, scope, bindings, binding, value, depth):
        """The text one write of ``name`` gives it, None when unreadable."""
        kind = binding.type
        if kind in ("formal_parameters", "parameters", "parameter_list"):
            return self._parameter_start(name, scope, depth)
        if value is not None:
            return self.evaluate(value, depth + 1)
        if kind == "assignment_expression":
            return self.evaluate(binding.child_by_field_name("right"), depth + 1)
        operator = binding.child_by_field_name("operator")
        if (
            kind
            in (
                "augmented_assignment_expression",
                "augmented_assignment",
                "assignment_statement",
            )
            and operator is not None
            and text(operator, self.content) == "+="
        ):
            left = binding.child_by_field_name("left")
            right = binding.child_by_field_name("right")
            if kind == "assignment_statement":
                if len(left.named_children) != 1 or len(right.named_children) != 1:
                    return None
                left, right = left.named_children[0], right.named_children[0]
            before = self._value_before(name, scope, bindings, left, depth + 1)
            if before is None:
                return None
            return self.concat([before, self.evaluate(right, depth + 1)])
        return None

    def _parameter_start(self, name, scope, depth):
        """What the parameter ``name`` of ``scope`` holds before the function
        writes it again (``path = `${host}${path}```): the value the call
        passes, PLACEHOLDER (noted for ``fold_through_calls``) when no call
        is folded; None for an object, and where the writes only fill in
        what a call leaves out (``_guards``, ``_self_default``: those
        parameters are read by ``_passed``)."""
        if self.language in ("javascript", "typescript") and (
            self._guards(scope, name) is not None
            or self._self_default(scope, name) is not None
        ):
            return None
        declared = self._parameter_name(scope, name)
        if declared is None:
            return None
        value = self._passed(declared, depth, reassigned=True)
        if isinstance(value, Fields):
            return None
        if value is None:
            return PLACEHOLDER if self.parameter(declared, True) else None
        return value

    def _parameter_name(self, scope, name):
        """The identifier declaring the parameter ``name`` of ``scope``."""
        parameters = scope.child_by_field_name("parameters")
        if parameters is None:
            single = _single_parameter(scope)
            return (
                single
                if single is not None and text(single, self.content) == name
                else None
            )
        stack = [parameters]
        while stack:
            node = stack.pop()
            if node.type == "identifier" and text(node, self.content) == name:
                return node
            if node.type in ("type_annotation", "type"):
                continue
            stack.extend(node.named_children)
        return None

    _STATEMENT_WRAPPERS = (
        "expression_statement",
        "lexical_declaration",
        "variable_declaration",
        "variable_declarator",
        "assignment_expression",
        "augmented_assignment_expression",
        "assignment",
        "augmented_assignment",
        "short_var_declaration",
        "assignment_statement",
        "var_declaration",
        "var_spec",
        "expression_list",
        "await_expression",
    )

    _STATEMENT_LISTS = (
        "statement_block",
        "block",
        "program",
        "module",
        "source_file",
        "statement_list",
    )

    def _statement_at(self, binding, scope, position):
        """The statement holding ``binding`` that is in a statement list
        around ``position`` (or is a branch reaching to it), None when the
        write is in a branch the position is not in."""
        current = binding
        while current.parent is not None and current.id != scope.id:
            parent = current.parent
            if parent.id == scope.id or (
                parent.type in self._STATEMENT_LISTS
                and parent.start_byte <= position <= parent.end_byte
            ):
                if current.start_byte <= position < current.end_byte:
                    return None  # a compound statement the read is in
                return current
            current = parent
        return None

    def _wraps(self, statement, binding):
        """Whether ``statement`` is the write ``binding`` itself."""
        current = binding
        while current.id != statement.id:
            if current.type not in self._STATEMENT_WRAPPERS:
                return False
            current = current.parent
        return statement.type in self._STATEMENT_WRAPPERS

    def _branch_ends(self, statement):
        """The end positions of the branches of an ``if`` with a final
        ``else``, when each branch is a block; None otherwise."""
        if statement.type != "if_statement":
            return None
        ends = []
        current = statement
        while current is not None:
            consequence = current.child_by_field_name("consequence")
            if consequence is None:
                return None
            ends.append(consequence)
            alternative = None
            if self.language == "python":
                for child in current.named_children:
                    if child.type == "elif_clause":
                        branch = child.child_by_field_name("consequence")
                        if branch is None:
                            return None
                        ends.append(branch)
                    elif child.type == "else_clause":
                        alternative = child.child_by_field_name("body")
                if alternative is None:
                    return None
                ends.append(alternative)
                break
            alternative = current.child_by_field_name("alternative")
            if alternative is None:
                return None
            if alternative.type == "else_clause":
                inner = [c for c in alternative.named_children if c.type != "comment"]
                if len(inner) != 1:
                    return None
                alternative = inner[0]
            if alternative.type == "if_statement":
                current = alternative
                continue
            ends.append(alternative)
            break
        if any(b.type not in self._STATEMENT_LISTS for b in ends):
            return None
        return [b.end_byte for b in ends]

    def _in_loop(self, binding, scope):
        current = binding.parent
        while current is not None and current.id != scope.id:
            if current.type in (
                "for_statement",
                "for_in_statement",
                "while_statement",
                "do_statement",
                "for_clause",
                "range_clause",
            ):
                return True
            current = current.parent
        return False

    def _loop_element(self, node, depth):
        """The items of the list a loop variable ``node`` names takes, one
        per pass (``for _, t := range topics``, ``for t in topics``,
        ``for (const t of topics)``), where lists fold (``lists_fold``):
        a site in the loop's body is one for each item. None for any other
        name. In Go only a list of strings gives a string element; in
        Python and JavaScript the iterable must fold to a list (a string
        iterates over its characters)."""
        if not _LISTS.get():
            return None
        name = text(node, self.content)
        loop = self._comprehension_clause(node, name)
        if loop is None:
            scope = self._binding_scope(node, name)
            bindings = self._collect(scope).get(name)
            if not bindings or len(bindings) != 1:
                return None
            loop = bindings[0][0]
        iterable = None
        if self.language == "go" and loop.type == "range_clause":
            left = loop.child_by_field_name("left")
            names = left.named_children if left is not None else []
            if len(names) == 2 and text(names[1], self.content) == name:
                iterable = loop.child_by_field_name("right")
        elif self.language == "python" and loop.type in (
            "for_statement",
            "for_in_clause",
        ):
            left = loop.child_by_field_name("left")
            if left is not None and left.type == "identifier":
                iterable = loop.child_by_field_name("right")
        elif self.language in ("javascript", "typescript") and (
            loop.type == "for_in_statement"
        ):
            operator = loop.child_by_field_name("operator")
            left = loop.child_by_field_name("left")
            if (
                operator is not None
                and text(operator, self.content) == "of"
                and left is not None
                and left.type == "identifier"
            ):
                iterable = loop.child_by_field_name("right")
        # The use is in the loop (a Go range clause's loop is its parent, a
        # comprehension's clause the comprehension, whose element comes
        # first).
        around = loop.parent if loop.type in ("range_clause", "for_in_clause") else loop
        if iterable is None or not (
            around.start_byte <= node.start_byte
            and node.end_byte <= around.end_byte
            and not (
                iterable.start_byte <= node.start_byte
                and node.end_byte <= iterable.end_byte
            )
            and (loop.type == "for_in_clause" or iterable.end_byte <= node.start_byte)
        ):
            return None
        value = self.evaluate(iterable, depth + 1)
        if not isinstance(value, str) or PLACEHOLDER in value:
            return PLACEHOLDER
        if self.language != "go" and ITEMS not in value:
            return PLACEHOLDER
        return value

    def _comprehension_clause(self, node, name):
        """The ``for name in ...`` clause of the nearest Python comprehension
        around ``node`` that binds ``name``, or None."""
        if self.language != "python":
            return None
        around = node.parent
        while around is not None and around.type not in _FUNCTIONS[self.language]:
            if around.type in (
                "list_comprehension",
                "set_comprehension",
                "dictionary_comprehension",
                "generator_expression",
            ):
                for clause in around.named_children:
                    left = clause.child_by_field_name("left")
                    if (
                        clause.type == "for_in_clause"
                        and left is not None
                        and text(left, self.content) == name
                    ):
                        return clause
            around = around.parent
        return None

    def _iterated_element(self, node, depth):
        """The items of the list a callback's element parameter ``node``
        takes when the callback is given to an array iteration method of
        JavaScript (``topics.forEach((t) => ...)``, ``topics.map(function
        (t) {...})``): one per call, as a loop variable's (see
        ``_loop_element``). None for any other name."""
        if not _LISTS.get() or self.language not in ("javascript", "typescript"):
            return None
        name = text(node, self.content)
        scope = self._binding_scope(node, name)
        if scope is self.root or scope.type not in (
            "arrow_function",
            "function_expression",
        ):
            return None
        bindings = self._collect(scope).get(name)
        if not bindings or len(bindings) != 1:
            return None
        single = _single_parameter(scope)
        if single is not None:
            first = single
        else:
            parameters = scope.child_by_field_name("parameters")
            if parameters is None or bindings[0][0].id != parameters.id:
                return None
            given = [p for p in parameters.named_children if p.type != "comment"]
            if not given:
                return None
            first = given[0].child_by_field_name("pattern") or given[0]
        if first.type != "identifier" or text(first, self.content) != name:
            return None
        arguments = scope.parent
        if arguments is None or arguments.type != "arguments":
            return None
        passed = [a for a in arguments.named_children if a.type != "comment"]
        call = arguments.parent
        method = call.child_by_field_name("function") if call is not None else None
        if (
            not passed
            or passed[0].id != scope.id
            or call.type != "call_expression"
            or method is None
            or method.type != "member_expression"
        ):
            return None
        prop = method.child_by_field_name("property")
        if prop is None or text(prop, self.content) not in _ARRAY_ITERATION:
            return None
        value = self.evaluate(method.child_by_field_name("object"), depth + 1)
        # A string has no array iteration methods: a plain text is the
        # one item of a list (``[path].forEach(...)``).
        if not isinstance(value, str) or PLACEHOLDER in value:
            return PLACEHOLDER
        return value

    def _invoked_argument(self, node):
        """The argument a function literal called where it is written
        passes to its parameter ``node`` names (``go func(t string)
        {...}(topic)``, ``((t) => ...)(topic)``), the literal neither
        assigning it nor being called anywhere else. None otherwise."""
        if self.language not in ("go", "javascript", "typescript"):
            return None
        name = text(node, self.content)
        scope = self._binding_scope(node, name)
        if scope is self.root or scope.type not in (
            "func_literal",
            "arrow_function",
            "function_expression",
        ):
            return None
        bindings = self._collect(scope).get(name)
        parameters = scope.child_by_field_name("parameters")
        single = _single_parameter(scope)
        if not bindings or len(bindings) != 1:
            return None
        if single is not None:
            names = (
                [text(single, self.content)] if bindings[0][0].id == single.id else []
            )
        elif parameters is None or bindings[0][0].id != parameters.id:
            return None
        elif self.language == "go":
            names = go_parameters(scope, self.content)
        else:
            names = [
                text(p.child_by_field_name("pattern") or p, self.content)
                if (p.child_by_field_name("pattern") or p).type == "identifier"
                else None
                for p in parameters.named_children
                if p.type != "comment"
            ]
        if name not in names:
            return None
        index = names.index(name)
        callee, call = scope, scope.parent
        while call is not None and call.type == "parenthesized_expression":
            callee, call = call, call.parent
        if (
            call is None
            or call.type != "call_expression"
            or call.child_by_field_name("function") is None
            or call.child_by_field_name("function").id != callee.id
        ):
            return None
        arguments = call.child_by_field_name("arguments")
        found = (
            [a for a in arguments.named_children if a.type != "comment"]
            if arguments is not None
            else []
        )
        if index >= len(found) or found[index].type in (
            "spread_element",
            "variadic_argument",
        ):
            return None
        return found[index]

    def _bound(self, node):
        """Some scope around ``node`` binds its name."""
        name = text(node, self.content)
        scope = self._scope_of(node)
        while True:
            if self._collect(scope).get(name):
                return True
            if scope is self.root:
                return False
            scope = self._scope_of(scope)

    # -- JavaScript/TypeScript instance fields ------------------------------

    def _top_classes(self):
        """name -> class nodes declared at the top level of the file."""
        if not hasattr(self, "_classes"):
            self._classes = {}
            for node in self.root.named_children:
                if node.type == "export_statement":
                    node = node.child_by_field_name("declaration") or node
                if node.type in _JS_CLASSES:
                    name = node.child_by_field_name("name")
                    if name is not None:
                        self._classes.setdefault(text(name, self.content), []).append(
                            node
                        )
        return self._classes

    def _base_class(self, cls):
        """The class of this file that ``cls`` extends, or None."""
        heritage = next(
            (c for c in cls.named_children if c.type == "class_heritage"), None
        )
        if heritage is None:
            return None
        clause = next(
            (c for c in heritage.named_children if c.type == "extends_clause"),
            heritage,
        )
        base = clause.child_by_field_name("value") or next(
            iter(clause.named_children), None
        )
        if base is None or base.type != "identifier":
            return None
        found = self._top_classes().get(text(base, self.content), [])
        return found[0] if len(found) == 1 else None

    def _fields(self, cls, name):
        """Instance field definitions of ``name`` in a class body, and the
        constructor parameter property named ``name`` (or None)."""
        body = cls.child_by_field_name("body")
        fields, parameter = [], None
        for member in body.named_children if body is not None else ():
            if member.type in _JS_FIELDS:
                key = member.child_by_field_name("name") or member.child_by_field_name(
                    "property"
                )
                static = any(c.type == "static" for c in member.children)
                if key is not None and text(key, self.content) == name and not static:
                    fields.append(member)
            elif (
                member.type == "method_definition"
                and text(member.child_by_field_name("name"), self.content)
                == "constructor"
            ):
                parameters = member.child_by_field_name("parameters")
                for p in parameters.named_children if parameters is not None else ():
                    pattern = p.child_by_field_name("pattern")
                    if (
                        pattern is not None
                        and text(pattern, self.content) == name
                        and any(
                            c.type in ("accessibility_modifier", "readonly")
                            for c in p.children
                        )
                    ):
                        parameter = p
        return fields, parameter

    def _this_assigned(self, name):
        """Some code of the file assigns ``this.NAME``."""
        if not hasattr(self, "_this_targets"):
            self._this_targets = set()
            stack = [self.root]
            while stack:
                node = stack.pop()
                target = None
                if node.type in (
                    "assignment_expression",
                    "augmented_assignment_expression",
                ):
                    target = node.child_by_field_name("left")
                elif node.type == "update_expression":
                    target = node.child_by_field_name("argument") or next(
                        iter(node.named_children), None
                    )
                if (
                    target is not None
                    and target.type == "member_expression"
                    and target.child_by_field_name("object").type == "this"
                ):
                    self._this_targets.add(
                        text(target.child_by_field_name("property"), self.content)
                    )
                stack.extend(node.named_children)
        return name in self._this_targets

    def _redeclared_below(self, cls, name):
        """A class of this file extending ``cls`` (at any depth) declares
        ``name``."""
        classes = [c for found in self._top_classes().values() for c in found]
        below, frontier = set(), {cls.id}
        while frontier:
            frontier = {
                c.id
                for c in classes
                if c.id not in below
                and (base := self._base_class(c)) is not None
                and base.id in frontier
            }
            below |= frontier
        for c in classes:
            if c.id in below:
                fields, parameter = self._fields(c, name)
                if fields or parameter is not None:
                    return True
        return False

    def enclosing_class(self, node):
        """The class whose instance ``this`` is at ``node``, or None."""
        current = node.parent
        while current is not None and current.type != "class_body":
            if current.type in _THIS_FUNCTIONS or current.type == "class_static_block":
                return None
            if current.type in ("method_definition", *_JS_FIELDS) and any(
                c.type == "static" for c in current.children
            ):
                return None
            current = current.parent
        return None if current is None else current.parent

    def instance_member(self, node):
        """The field definition or constructor parameter property that
        declares ``this.NAME`` (``node`` is the member expression), or None:
        declared once in the enclosing class or its same-file bases, never
        assigned through ``this.NAME`` and not declared again by a same-file
        subclass."""
        name = text(node.child_by_field_name("property"), self.content)
        cls = self.enclosing_class(node)
        if cls is None or self._this_assigned(name):
            return None
        if self._redeclared_below(cls, name):
            return None
        while cls is not None:
            fields, parameter = self._fields(cls, name)
            if len(fields) + (parameter is not None) > 1:
                return None
            if fields:
                return fields[0]
            if parameter is not None:
                return parameter
            cls = self._base_class(cls)
        return None

    def instance_field(self, node):
        """The field definition of ``this.NAME`` and its initializer, or
        None (also for a constructor parameter property)."""
        member = self.instance_member(node)
        if member is None or member.type not in _JS_FIELDS:
            return None
        return member, member.child_by_field_name("value")

    def _methods(self, cls, name):
        """The instance methods named ``name`` in a class body: method
        definitions (not static, get or set) and fields whose value is a
        function."""
        body = cls.child_by_field_name("body")
        found = []
        for member in body.named_children if body is not None else ():
            if any(c.type == "static" for c in member.children):
                continue
            if member.type == "method_definition":
                if any(c.type in ("get", "set") for c in member.children):
                    continue
                if text(member.child_by_field_name("name"), self.content) == name:
                    found.append(member)
            elif member.type in _JS_FIELDS:
                key = member.child_by_field_name("name") or member.child_by_field_name(
                    "property"
                )
                value = member.child_by_field_name("value")
                if (
                    key is not None
                    and text(key, self.content) == name
                    and value is not None
                    and value.type in _JS_FUNCTION_VALUES
                ):
                    found.append(value)
        return found

    def _this_returned(self, node, depth):
        """``this.name(...)`` of a method of the enclosing class (or a
        same-file base) that returns one expression: (a folder in which the
        method's parameters take the call's arguments, that expression);
        None otherwise.
        A method another class of the file declares again, or code assigns
        through ``this.name``, is not fixed."""
        function = node.child_by_field_name("function")
        if (
            function is None
            or function.type != "member_expression"
            or function.child_by_field_name("object").type != "this"
            or depth > _CALL_FOLD_DEPTH
        ):
            return None
        name = text(function.child_by_field_name("property"), self.content)
        cls = self.enclosing_class(function)
        if cls is None or self._this_assigned(name):
            return None
        if self._redeclared_below(cls, name) or self._methods_below(cls, name):
            return None
        method = None
        while cls is not None and method is None:
            found = self._methods(cls, name)
            fields, parameter = self._fields(cls, name)
            # A field holding a function is one of the methods found.
            fields = [
                f
                for f in fields
                if getattr(f.child_by_field_name("value"), "type", None)
                not in _JS_FUNCTION_VALUES
            ]
            if len(found) + len(fields) + (parameter is not None) > 1:
                return None
            if fields or parameter is not None:
                return None
            method = found[0] if found else None
            cls = self._base_class(cls)
        if method is None:
            return None
        returned = _returned(method.child_by_field_name("body"))
        if returned is None:
            returned = several_returned(method)
        if returned is None:
            return None
        arguments = node.child_by_field_name("arguments")
        values = Arguments()
        undefined = set()
        for index, argument in enumerate(
            c
            for c in (arguments.named_children if arguments else ())
            if c.type != "comment"
        ):
            if argument.type == "spread_element":
                return None
            values[index] = self.argument(argument, depth + 1)
            if self._omitted(argument):
                undefined.add(index)
        values.undefined = frozenset(undefined)
        values.nulls = null_literals(arguments)
        return self.with_arguments(method, values), returned

    def _object_keys(self, call, depth):
        """``Object.keys(o)`` where lists fold: the keys of an object
        literal ``o`` is, is bound once to, or a call passes for the
        parameter ``o``, as a list (ITEMS); unknown text for an object that
        may hold other keys or one not known; None for any other call."""
        function = call.child_by_field_name("function")
        arguments = call.child_by_field_name("arguments")
        if (
            function is None
            or function.type != "member_expression"
            or text(function, self.content) != "Object.keys"
            or arguments is None
        ):
            return None
        given = [c for c in arguments.named_children if c.type != "comment"]
        if len(given) != 1 or not _LISTS.get():
            return PLACEHOLDER
        fields = self.argument(given[0], depth + 1)
        if not isinstance(fields, Fields) or fields.open or not fields:
            return PLACEHOLDER
        return ITEMS.join(fields)

    def _replace(self, function, arguments, depth):
        """The value of ``s.replace(old, new)`` (``replaceAll``, Python's
        ``str.replace``) with two string arguments: the replaced text of
        ``s``, or unknown text where ``s`` has unknown parts, which may
        hold the pattern; None for any other call."""
        name = function.child_by_field_name(
            "attribute" if self.language == "python" else "property"
        )
        count_of = _REPLACEMENTS.get(self.language, {})
        written = text(name, self.content) if name is not None else None
        if written not in count_of or arguments is None:
            return None
        given = [c for c in arguments.named_children if c.type != "comment"]
        if len(given) != 2:
            return None
        if given[0].type == "identifier" and self.language != "python":
            # A name bound once to a regular expression literal.
            bound = self.binding(given[0])
            if bound is not None and bound[1] is not None and bound[1].type == "regex":
                given = [bound[1], given[1]]
        literal = given[1].type == "string"
        if not literal and (given[0].type != "regex" or self.language == "python"):
            return None
        count = count_of[written]
        if given[0].type == "regex" and self.language != "python":
            # A regular expression literal: its matches, the first or (with
            # the g flag) every one; a replacement with $ patterns, or a
            # pattern Python's engine reads differently, is not followed.
            # A replacement the source does not fix (a function computing
            # each one: ``path.replace(/\$(\w+)/g, (_, k) => params[k])``)
            # puts unknown text where each match was.
            old = _script_regex(given[0], self.content)
            new = self.evaluate(given[1], depth) if literal else PLACEHOLDER
            if old is None or not isinstance(new, str) or "$" in new:
                return None
            old, every = old
            if count is None and not every:
                return None  # replaceAll throws without the g flag
            count = 0 if every else 1
        elif given[0].type == "string":
            old, new = (self.evaluate(c, depth) for c in given)
            if not old:
                return None
        else:
            return None
        subject = self.evaluate(function.child_by_field_name("object"), depth)
        if not isinstance(subject, str) or not isinstance(new, str):
            return None
        if any(m in subject for m in (ITEMS, ALTERNATIVES)):
            return PLACEHOLDER
        if PLACEHOLDER in subject:
            return _replaced_around_unknown(subject, old)
        if isinstance(old, re.Pattern):
            return old.sub(lambda _: new, subject, count=count)
        return (
            subject.replace(old, new)
            if count is None
            else subject.replace(old, new, count)
        )

    def _this_call(self, node, depth):
        """``this.name(...)`` folded: see ``_this_returned``. A subclass that
        declares ``name`` again as a field holding a function gives its
        instances what that function returns (``_SubclassFields.called``);
        when nothing here fixes the value, each subclass may."""
        function = node.child_by_field_name("function")
        cls = None
        if (
            function is not None
            and function.type == "member_expression"
            and function.child_by_field_name("object").type == "this"
            and depth <= _CALL_FOLD_DEPTH
        ):
            cls = self.enclosing_class(function)
        if cls is not None and cls.id in self.substitutions:
            called = getattr(self.substitutions[cls.id], "called", None)
            arguments = self._call_arguments(node, depth)
            if called is not None and arguments is not None:
                value = called(
                    text(function.child_by_field_name("property"), self.content),
                    arguments,
                    depth + 1,
                )
                if value is not None:
                    return value
        seen = dict(self.parameters_seen)
        seen_indexes = {k: set(v) for k, v in self.indexes_seen.items()}
        value = None
        inner = None
        found = self._this_returned(node, depth)
        if found is not None:
            inner, returned = found
            if isinstance(returned, list):
                value = inner.returned_value(returned, depth + 1)
            else:
                value = inner.evaluate(returned, depth + 1)
                value = value if isinstance(value, str) else None
        if (
            cls is not None
            and cls.id not in self.substitutions
            and (
                value is None
                or value == PLACEHOLDER
                or (inner is not None and cls.id in inner.parameters_seen)
            )
            and self.language in ("javascript", "typescript")
            and (
                inner is None
                or cls.id in self.parameters_seen
                or cls.id in inner.parameters_seen
            )
        ):
            # Nothing here fixes any of it (no body here, or the body reads
            # instance members only subclasses give): what the call's
            # arguments read matters only once a subclass gives the function.
            self.parameters_seen = {**seen, cls.id: cls}
            self.indexes_seen = {**seen_indexes, cls.id: set()}
        return value

    def _call_arguments(self, node, depth):
        """The call's arguments folded (``Arguments``), None when one is
        spread."""
        arguments = node.child_by_field_name("arguments")
        values = Arguments()
        undefined = set()
        for index, argument in enumerate(
            c
            for c in (arguments.named_children if arguments else ())
            if c.type != "comment"
        ):
            if argument.type == "spread_element":
                return None
            values[index] = self.argument(argument, depth + 1)
            if self._omitted(argument):
                undefined.add(index)
        values.undefined = frozenset(undefined)
        values.nulls = null_literals(arguments)
        return values

    def function_value(self, node, depth=0):
        """The function node an expression names: a function or arrow
        expression, a name bound once to one, or the property of an object
        literal bound once to a name (``routes.itemOf``); None otherwise."""
        while node is not None and depth <= _CALL_FOLD_DEPTH:
            if node.type in (
                "parenthesized_expression",
                "as_expression",
                "satisfies_expression",
                "non_null_expression",
            ):
                node = next(
                    (c for c in node.named_children if c.type != "comment"), None
                )
            elif node.type in _JS_FUNCTION_VALUES:
                return node
            elif node.type == "identifier":
                bound = self.binding(node)
                node = bound[1] if bound is not None else None
            elif node.type == "member_expression":
                owner = node.child_by_field_name("object")
                key = text(node.child_by_field_name("property"), self.content)
                bound = self.binding(owner) if owner.type == "identifier" else None
                literal = bound[1] if bound is not None else None
                while literal is not None and literal.type in (
                    "as_expression",
                    "satisfies_expression",
                ):
                    literal = literal.named_children[0]
                if literal is None or literal.type != "object":
                    return None
                node = next(
                    (
                        p.child_by_field_name("value")
                        for p in literal.named_children
                        if p.type == "pair"
                        and text(p.child_by_field_name("key"), self.content) == key
                    ),
                    None,
                )
            else:
                return None
            depth += 1
        return None

    def returned_value(self, returns, depth):
        """The value a function with several ``return`` expressions gives,
        folded here (see ``one_of``); a parameter the call leaves out (an
        early ``return options.url`` when given one) returns undefined and
        gives no URL."""
        values = [
            self.evaluate(r, depth)
            for r in returns
            if not (r.type == "identifier" and self._omitted(r))
        ]
        if not values or not all(isinstance(v, str) for v in values):
            return None
        return one_of(values)

    def object_field(self, node, key, depth=0):
        """The ``key`` property of the object ``node`` evaluates to, for a
        JavaScript/TypeScript object built from literals: through spreads
        (the last one setting the key wins), names bound once to an object
        no code writes the key of, parameters given an object literal by the
        call, and ``this.name(...)`` methods returning one expression. Its
        text, ``MISSING`` when no part sets the key, None when unknown."""
        if node is None or depth > _CALL_FOLD_DEPTH:
            return None
        if node.type in (
            "parenthesized_expression",
            "as_expression",
            "satisfies_expression",
            "non_null_expression",
            "await_expression",
        ):
            # ``await this.params()``: what an async method resolves to.
            inner = next((c for c in node.named_children if c.type != "comment"), None)
            return self.object_field(inner, key, depth + 1)
        if node.type == "object":
            for child in reversed(node.named_children):
                if child.type == "comment":
                    continue
                if child.type == "spread_element":
                    spread = next(
                        (c for c in child.named_children if c.type != "comment"), None
                    )
                    value = self.object_field(spread, key, depth + 1)
                    if value is _MISSING:
                        continue
                    return value
                if child.type == "shorthand_property_identifier":
                    if text(child, self.content) == key:
                        return self.evaluate(child, depth + 1)
                    continue
                name = (
                    child.child_by_field_name("key" if child.type == "pair" else "name")
                    if child.type in ("pair", "method_definition")
                    else None
                )
                if name is None or name.type not in (
                    "property_identifier",
                    "string",
                    "number",
                ):
                    return None
                written = text(name, self.content)
                if name.type == "string":
                    written = written[1:-1]
                if written != key:
                    continue
                if child.type == "method_definition":
                    return None
                return self.evaluate(child.child_by_field_name("value"), depth + 1)
            return _MISSING
        if node.type == "identifier":
            bound = self.binding(node)
            if bound is not None:
                if self._key_written(node, key):
                    return None
                return self.object_field(bound[1], key, depth + 1)
            kept = self._kept_or_replaced(node)
            if kept is not None:
                if self._key_written(node, key):
                    return None
                return self._either_field(kept, key, depth)
            rest = self._rest_of(node)
            if rest is not None:
                # ``const { headers, ...rest } = options``: the object without
                # the keys the pattern names.
                pattern, value = rest
                if (
                    key
                    in _Rest(
                        k for k, _, _ in _pattern_entries(pattern, self.content)
                    ).keys
                ):
                    return _MISSING
                return self.object_field(value, key, depth + 1)
            passed = self._passed(node, depth)
            if isinstance(passed, Fields):
                if self._key_written(node, key):
                    return None
                return passed.lookup(key)
            return None
        if node.type == "call_expression":
            found = self._this_returned(node, depth)
            if found is None:
                return None
            inner, returned = found
            if isinstance(returned, list):
                return None
            return inner.object_field(returned, key, depth + 1)
        return None

    def _rest_of(self, node):
        """(object pattern, value) when the JavaScript/TypeScript identifier
        ``node`` is the rest element of an object pattern a declaration
        destructures a value with (``const { a, ...rest } = value``), the
        name bound only there and not assigned again; None otherwise."""
        if self.language not in ("javascript", "typescript"):
            return None
        name = text(node, self.content)
        scope = self._binding_scope(node, name)
        bindings = self._collect(scope).get(name)
        if not bindings or len(bindings) != 1:
            return None
        declarator = bindings[0][0]
        if declarator.type != "variable_declarator":
            return None
        pattern = declarator.child_by_field_name("name")
        value = declarator.child_by_field_name("value")
        if pattern is None or pattern.type != "object_pattern" or value is None:
            return None
        if _pattern_rest(pattern, name, self.content) is None:
            return None
        if self._assigned_elsewhere(name, scope) or self._key_written(node, None):
            return None
        return pattern, value

    def _key_written(self, node, key):
        """Code in the scope binding ``node`` writes its ``key`` property (any
        property when ``key`` is None: ``x.key = ...``, ``x[...] = ...``, ``delete x.key``) or hands it to
        ``Object.assign`` as the target."""
        name = text(node, self.content)
        stack = [self._scope_of(node)]
        while stack:
            current = stack.pop()
            stack.extend(current.named_children)
            target = None
            if current.type in (
                "assignment_expression",
                "augmented_assignment_expression",
            ):
                target = current.child_by_field_name("left")
            elif current.type == "unary_expression" and text(
                current.child_by_field_name("operator") or current, self.content
            ).startswith("delete"):
                target = current.child_by_field_name("argument")
            elif current.type == "call_expression":
                function = current.child_by_field_name("function")
                arguments = current.child_by_field_name("arguments")
                first = next(
                    (
                        c
                        for c in (arguments.named_children if arguments else ())
                        if c.type != "comment"
                    ),
                    None,
                )
                if (
                    function is not None
                    and text(function, self.content) == "Object.assign"
                    and first is not None
                    and first.type == "identifier"
                    and text(first, self.content) == name
                ):
                    return True
            if target is None or target.type not in (
                "member_expression",
                "subscript_expression",
            ):
                continue
            owner = target.child_by_field_name("object")
            if owner is None or owner.type != "identifier":
                continue
            if text(owner, self.content) != name:
                continue
            if target.type == "subscript_expression":
                return True
            if key is None or (
                text(target.child_by_field_name("property"), self.content) == key
            ):
                return True
        return False

    def _self_call(self, node, depth):
        """``self.name(...)`` of a method the enclosing Python class defines
        once, undecorated, whose body returns one expression: that
        expression, with the call's arguments for the method's parameters
        (``self`` is index 0); None otherwise. A method another class of the
        file defines too (an override), or a ``self.name`` code assigns, is
        not fixed."""
        function = node.child_by_field_name("function")
        if function is None or function.type != "attribute" or depth > _CALL_FOLD_DEPTH:
            return None
        owner = function.child_by_field_name("object")
        if owner.type != "identifier" or text(owner, self.content) != "self":
            return None
        name = text(function.child_by_field_name("attribute"), self.content)
        cls = node.parent
        while cls is not None and cls.type != "class_definition":
            cls = cls.parent
        if cls is None:
            return None
        defined = {}
        assigned = False
        for found in _python_nodes(self.root):
            if found.type == "function_definition":
                if text(found.child_by_field_name("name"), self.content) != name:
                    continue
                around = found.parent
                while around is not None and around.type not in (
                    "class_definition",
                    "function_definition",
                ):
                    around = around.parent
                if around is not None and around.type == "class_definition":
                    defined.setdefault(around.id, []).append(found)
            elif found.type in ("assignment", "augmented_assignment"):
                left = found.child_by_field_name("left")
                if (
                    left is not None
                    and left.type == "attribute"
                    and text(left.child_by_field_name("attribute"), self.content)
                    == name
                ):
                    assigned = True
        methods = defined.get(cls.id, [])
        if assigned or len(defined) != 1 or len(methods) != 1:
            return None
        method = methods[0]
        if method.parent is not None and method.parent.type == "decorated_definition":
            return None
        returned = _python_returned(method.child_by_field_name("body"))
        if returned is None:
            return None
        parameters = python_parameters(method, self.content)
        if any(p is None for p in parameters):
            return None
        index_of = {p[0]: i for i, p in enumerate(parameters)}
        arguments = node.child_by_field_name("arguments")
        values = {}
        position = 1
        for argument in arguments.named_children if arguments is not None else ():
            if argument.type == "comment":
                continue
            if argument.type in ("list_splat", "dictionary_splat"):
                return None
            if argument.type == "keyword_argument":
                index = index_of.get(
                    text(argument.child_by_field_name("name"), self.content)
                )
                if index is None:
                    return None
                values[index] = self.argument(
                    argument.child_by_field_name("value"), depth + 1
                )
                continue
            values[position] = self.argument(argument, depth + 1)
            position += 1
        inner = self.with_arguments(method, values)
        value = inner.evaluate(returned, depth + 1)
        return value if isinstance(value, str) else None

    def part(self, value):
        """``value`` as part of a text: a list of strings (ITEMS) is joined
        by a comma in JavaScript and TypeScript, as an array converts to a
        string, and is unknown text elsewhere (Python writes a list's
        repr, Go's fmt brackets a slice)."""
        if isinstance(value, str) and ALTERNATIVES in value:
            # One of several values is no one text.
            return PLACEHOLDER
        if not isinstance(value, str) or ITEMS not in value:
            return value
        if self.language in ("javascript", "typescript"):
            return value.replace(ITEMS, ",")
        return PLACEHOLDER

    def concat(self, values):
        """The text of ``values`` written one after another. A value that is
        one of several texts (ALTERNATIVES) gives the texts each choice
        makes, up to _CONCAT_CHOICES of them; past that, unknown text."""
        options = [
            [self.part(a) for a in alternatives(v)]
            if isinstance(v, str) and ALTERNATIVES in v
            else [self.part(v)]
            for v in values
        ]
        count = 1
        for option in options:
            count *= len(option)
        if count == 1:
            return "".join(o[0] for o in options)
        if count > _CONCAT_CHOICES:
            return "".join(self.part(v) for v in values)
        texts = ["".join(chosen) for chosen in itertools.product(*options)]
        return ALTERNATIVES.join(dict.fromkeys(texts))

    def _items(self, elements, depth):
        """A list of strings: its items' values joined by ITEMS; unknown
        text when an item is not a string or is itself a list."""
        if not _LISTS.get():
            return PLACEHOLDER
        values = []
        for element in elements:
            if element.type == "comment":
                continue
            if element.type in ("list_splat", "spread_element", "variadic_argument"):
                return PLACEHOLDER
            value = self.evaluate(element, depth + 1)
            if not isinstance(value, str) or ITEMS in value or ALTERNATIVES in value:
                return PLACEHOLDER
            values.append(value)
        if not values:
            return PLACEHOLDER
        return ITEMS.join(values)

    def _split(self, subject, separator, depth):
        """Text split on a fixed separator (``strings.Split(s, ",")``,
        ``s.split(",")``): its parts as a list of strings. ``separator`` is
        the separator's node or the call's argument list; Python's
        ``split()`` without one splits on runs of whitespace."""
        if not _LISTS.get():
            return PLACEHOLDER
        if separator is not None and separator.type in ("argument_list", "arguments"):
            given = [c for c in separator.named_children if c.type != "comment"]
            if len(given) > 1:
                return PLACEHOLDER
            separator = given[0] if given else None
        whole = self.evaluate(subject, depth + 1)
        if (
            not isinstance(whole, str)
            or PLACEHOLDER in whole
            or ITEMS in whole
            or ALTERNATIVES in whole
        ):
            return PLACEHOLDER
        if separator is None:
            if self.language != "python":
                return PLACEHOLDER
            parts = whole.split()
        else:
            if separator.type == "keyword_argument":
                return PLACEHOLDER
            by = self.evaluate(separator, depth + 1)
            if not isinstance(by, str) or not by or PLACEHOLDER in by:
                return PLACEHOLDER
            parts = whole.split(by)
        if not parts:
            return PLACEHOLDER
        return ITEMS.join(parts)

    def _methods_below(self, cls, name):
        """A class of this file extending ``cls`` declares the method
        ``name`` again."""
        classes = [c for found in self._top_classes().values() for c in found]
        below, frontier = set(), {cls.id}
        while frontier:
            frontier = {
                c.id
                for c in classes
                if c.id not in below
                and (base := self._base_class(c)) is not None
                and base.id in frontier
            }
            below |= frontier
        return any(c.id in below and self._methods(c, name) for c in classes)

    def _new_url(self, node, depth):
        """The text of a WHATWG ``new URL(input, base)`` (the global URL
        class): ``input`` when absolute, else resolved against a known
        absolute ``base``; a path under an unknown base (a page's
        location) stays the path, as a browser-relative URL does. None for
        any other constructor."""
        constructor = node.child_by_field_name("constructor")
        if (
            constructor is None
            or constructor.type != "identifier"
            or text(constructor, self.content) != "URL"
            or self._bound(constructor)
            or "URL" in self._top_classes()
        ):
            return None
        arguments = node.child_by_field_name("arguments")
        given = [
            c
            for c in (arguments.named_children if arguments is not None else ())
            if c.type != "comment"
        ]
        if not given or any(c.type == "spread_element" for c in given):
            return PLACEHOLDER
        value = self.evaluate(given[0], depth + 1)
        if not isinstance(value, str):
            return PLACEHOLDER
        if _ABSOLUTE.match(value) or len(given) == 1:
            return value
        base = self.evaluate(given[1], depth + 1)
        if (
            isinstance(base, str)
            and _ABSOLUTE.match(base)
            and PLACEHOLDER not in base
            and ALTERNATIVES not in base
            and ITEMS not in base
            and not value.startswith(PLACEHOLDER)
        ):
            return urllib.parse.urljoin(base, value)
        if value.startswith(PLACEHOLDER) and value.lstrip(PLACEHOLDER).startswith("/"):
            # An unknown start before a path: whether it is an address or a
            # path under the base, the URL ends with that path, as the
            # concatenation it is written as does.
            return value
        return value if value.startswith("/") else PLACEHOLDER

    def _url_part(self, node, part, depth):
        """A part of the URL object ``node`` is (``new URL(...)``, or a name
        bound once to one): ``href``/``toString()`` its text, ``pathname``
        its path, ``search`` an unknown query (code may set it). None when
        ``node`` is no URL object or ``part`` is not one of these."""
        if part not in _URL_PARTS or node is None:
            return None
        made = node
        if node.type == "identifier":
            found = self.binding(node)
            made = None if found is None else found[1]
        if made is None or made.type != "new_expression":
            return None
        value = self._new_url(made, depth)
        if value is None:
            return None
        if part in ("href", "toString()", "toJSON()"):
            return value
        if part == "search":
            return "?" + PLACEHOLDER
        # pathname: the path, without the origin, query and fragment.
        path = re.split(r"[?#]", value, maxsplit=1)[0]
        absolute = _ABSOLUTE.match(path)
        if absolute:
            rest = path[absolute.end() :]
            if PLACEHOLDER in rest.split("/", 1)[0]:
                return PLACEHOLDER
            path = "/" + rest.split("/", 1)[1] if "/" in rest else "/"
        return path

    def _this_field(self, node, depth):
        found = self.instance_field(node)
        if found is not None and found[1] is not None:
            return self._fold(found[0].id, found[1], depth)
        assigned = self._constructor_assigned(node)
        if assigned is not None:
            # The class whose code reads it: its subclasses give the value.
            cls = self.enclosing_class(node)
            if cls.id in self.substitutions:
                # A subclass that declares the field again with an
                # initializer gives its instances that value: class field
                # initializers run after the base constructor returns.
                given = self.substitutions[cls.id].get(
                    text(node.child_by_field_name("property"), self.content)
                )
                if given is not None:
                    return given
                return self._constructed_field(*assigned, depth)
            seen = dict(self.parameters_seen)
            value = self._constructed_field(*assigned, depth)
            if PLACEHOLDER in value and self.parameters_seen == seen:
                # Nothing the module itself constructs gives it a value: each
                # subclass that declares it again may (``ScriptCalls.calls``
                # of the class, through ``fold_through_calls``).
                self.parameters_seen[cls.id] = cls
                self.indexes_seen.setdefault(cls.id, set())
            return value
        unset = self.unset_member(node)
        if unset is None:
            return PLACEHOLDER
        cls, name = unset
        if cls.id not in self.substitutions:
            # Each subclass gives it a value (``ScriptCalls.calls`` of the
            # class, through ``fold_through_calls``). Recorded as read, so
            # an argument built from it is told apart from others that
            # other parameters leave unknown.
            self.parameters_seen[cls.id] = cls
            self.indexes_seen.setdefault(cls.id, set())
            return PLACEHOLDER
        value = self.substitutions[cls.id].get(name)
        return PLACEHOLDER if value is None else value

    def _constructor_assigned(self, node):
        """The value the constructor gives ``this.NAME`` (``node``), when that
        is the only assignment of it: one ``this.NAME = value`` statement
        directly in the body of the constructor of the enclosing class, or of
        the nearest same-file base declaring the field, no other
        ``this.NAME`` assignment or update anywhere in the file, the field
        declared at most once and without an initializer, and no same-file
        subclass declaring it again. The constructor runs before any method
        reads the field, so the value holds there. None otherwise."""
        name = text(node.child_by_field_name("property"), self.content)
        cls = self.enclosing_class(node)
        if cls is None or self._redeclared_below(cls, name):
            return None
        while True:
            fields, parameter = self._fields(cls, name)
            if (
                fields
                or parameter is not None
                or self._methods(cls, name)
                or self._accessor(cls, name)
            ):
                break
            above = self._base_class(cls)
            if above is None:
                break
            cls = above
        fields, parameter = self._fields(cls, name)
        if parameter is not None or len(fields) > 1:
            return None
        if fields and fields[0].child_by_field_name("value") is not None:
            return None
        if self._methods(cls, name) or self._accessor(cls, name):
            return None
        body = cls.child_by_field_name("body")
        constructor = next(
            (
                m
                for m in (body.named_children if body is not None else ())
                if m.type == "method_definition"
                and text(m.child_by_field_name("name"), self.content) == "constructor"
            ),
            None,
        )
        block = (
            constructor.child_by_field_name("body") if constructor is not None else None
        )
        if block is None:
            return None
        found = []
        for statement in block.named_children:
            expression = (
                statement.named_children[0]
                if statement.type == "expression_statement" and statement.named_children
                else None
            )
            if expression is None or expression.type != "assignment_expression":
                continue
            target = expression.child_by_field_name("left")
            if (
                target is not None
                and target.type == "member_expression"
                and target.child_by_field_name("object").type == "this"
                and text(target.child_by_field_name("property"), self.content) == name
            ):
                found.append(expression.child_by_field_name("right"))
        if len(found) != 1 or found[0] is None:
            return None
        if self._this_assignments(name) != 1:
            return None
        return cls, constructor, found[0]

    def _constructed_field(self, cls, constructor, value, depth):
        """The value the constructor gives a field (``_constructor_assigned``).
        Built from the constructor's parameters, it is what the module's own
        ``new Class(...)`` calls pass, when the module does not export the
        class (so no other module constructs it) and every such call gives
        one value; unknown otherwise."""
        seen, indexes = dict(self.parameters_seen), dict(self.indexes_seen)
        found = self._fold(value.id, value, depth)
        if constructor.id not in self.parameters_seen or constructor.id in seen:
            return found
        self.parameters_seen, self.indexes_seen = seen, indexes
        values = set()
        for arguments in self._own_constructions(cls) or ():
            folder = self.with_arguments(constructor, arguments)
            folder._active = set(self._active)
            folded = folder._fold(value.id, value, depth)
            if folder.parameters_seen:
                return PLACEHOLDER
            values.add(folded)
        return values.pop() if len(values) == 1 else PLACEHOLDER

    def _own_constructions(self, cls):
        """[Arguments] of the ``new Class(...)`` calls of the module, when the
        class is declared at its top level under a name nothing exports and
        nothing else in the module rebinds; None otherwise (also when a call
        spreads its arguments)."""
        named = cls.child_by_field_name("name")
        if named is None or cls.parent is None or cls.parent.type != "program":
            return None
        name = text(named, self.content)
        found = []
        stack = [self.root]
        while stack:
            current = stack.pop()
            stack.extend(current.named_children)
            if current.type == "export_statement":
                exported = current.child_by_field_name("value")
                if exported is not None and text(exported, self.content) == name:
                    return None
                clause = next(
                    (c for c in current.named_children if c.type == "export_clause"),
                    None,
                )
                if clause is not None and any(
                    text(spec.child_by_field_name("name"), self.content) == name
                    for spec in clause.named_children
                    if spec.type == "export_specifier"
                ):
                    return None
                continue
            if current.type != "new_expression":
                continue
            called = current.child_by_field_name("constructor")
            if called is None or called.type != "identifier":
                continue
            if text(called, self.content) != name:
                continue
            bound = self.binding(called)
            if bound is not None and bound[1].id != cls.id:
                continue
            arguments = Arguments()
            given = current.child_by_field_name("arguments")
            for index, item in enumerate(
                c
                for c in (given.named_children if given is not None else ())
                if c.type != "comment"
            ):
                if item.type == "spread_element":
                    return None
                folded = self.argument(item)
                arguments[index] = PLACEHOLDER if folded is None else folded
            found.append(arguments)
        return found

    def _this_assignments(self, name):
        """How many assignments and updates of ``this.NAME`` the file has."""
        count = 0
        stack = [self.root]
        while stack:
            current = stack.pop()
            stack.extend(current.named_children)
            target = None
            if current.type in (
                "assignment_expression",
                "augmented_assignment_expression",
            ):
                target = current.child_by_field_name("left")
            elif current.type == "update_expression":
                target = current.child_by_field_name("argument") or next(
                    iter(current.named_children), None
                )
            if (
                target is not None
                and target.type == "member_expression"
                and target.child_by_field_name("object").type == "this"
                and text(target.child_by_field_name("property"), self.content) == name
            ):
                count += 1
        return count

    def _accessor(self, cls, name):
        """The class body has a getter, setter or method signature ``name``."""
        body = cls.child_by_field_name("body")
        return any(
            member.type
            in ("method_definition", "method_signature", "abstract_method_signature")
            and text(member.child_by_field_name("name"), self.content) == name
            for member in (body.named_children if body is not None else ())
        )

    def unset_member(self, node):
        """(class, NAME) for ``this.NAME`` that the class around ``node``
        reads but never gives a value: a field of it or of a same-file base
        declared abstract or without an initializer, or no declaration at
        all, and nothing in the file assigns ``this.NAME``. The value is the
        one each subclass declares; None otherwise (also for a constructor
        parameter property or a method)."""
        name = text(node.child_by_field_name("property"), self.content)
        cls = self.enclosing_class(node)
        if cls is None or self._this_assigned(name):
            return None
        current = cls
        while current is not None:
            fields, parameter = self._fields(current, name)
            if (
                parameter is not None
                or len(fields) > 1
                or self._methods(current, name)
                or self._accessor(current, name)
            ):
                return None
            if fields:
                if fields[0].child_by_field_name("value") is not None:
                    return None
                return cls, name
            above = self._base_class(current)
            if above is None and _heritage(current) is not None:
                # A base of another module may give it a value: what the
                # class's own instances hold (``ScriptCalls.calls`` of the
                # class) or what each subclass gives.
                return cls, name
            current = above
        return cls, name

    def _class_attribute(self, node, depth):
        """``self.NAME``/``cls.NAME`` inside a class whose body assigns NAME
        once, when nothing in the class assigns ``<anything>.NAME``."""
        owner = node.child_by_field_name("object")
        attribute = text(node.child_by_field_name("attribute"), self.content)
        if owner.type != "identifier" or text(owner, self.content) not in (
            "self",
            "cls",
        ):
            return PLACEHOLDER
        current = node.parent
        while current is not None and current.type != "class_definition":
            current = current.parent
        if current is None:
            return PLACEHOLDER
        cls = current
        body = current.child_by_field_name("body")
        values = [
            child
            for statement in body.named_children
            if statement.type == "expression_statement"
            for child in statement.named_children
            if child.type == "assignment"
            and child.child_by_field_name("left").type == "identifier"
            and text(child.child_by_field_name("left"), self.content) == attribute
        ]
        # ``NAME: str`` declares the attribute without a value.
        values = [v for v in values if v.child_by_field_name("right") is not None]
        instance = None
        unset = False
        if not values and text(owner, self.content) == "self":
            # An instance attribute that __init__ sets once among its own
            # statements and nothing else in the class assigns: the value
            # it is set to there (__init__'s parameters are not fixed).
            instance = self._initialised(body, attribute)
            unset = instance is None
        elif not values:
            unset = True
        elif len(values) != 1:
            return PLACEHOLDER
        if unset and self._defines(body, attribute):
            return PLACEHOLDER
        stack = [body]
        while stack:
            current = stack.pop()
            if current.type in ("assignment", "augmented_assignment"):
                left = current.child_by_field_name("left")
                targets = [left, *left.named_children]
                if instance is not None and current.id == instance.id:
                    pass
                elif any(
                    t.type == "attribute"
                    and text(t.child_by_field_name("attribute"), self.content)
                    == attribute
                    for t in targets
                ):
                    return PLACEHOLDER
            stack.extend(current.named_children)
        if unset:
            # Nothing in the class gives it a value: each subclass that
            # assigns it in its body does (``IndexedCalls.calls`` of the
            # class, through ``fold_through_calls``).
            if cls.id not in self.substitutions:
                self.parameters_seen[cls.id] = cls
                return PLACEHOLDER
            value = self.substitutions[cls.id].get(attribute)
            return PLACEHOLDER if value is None else value
        if instance is not None:
            return self._fold(instance.id, instance.child_by_field_name("right"), depth)
        return self._fold(values[0].id, values[0].child_by_field_name("right"), depth)

    def _defines(self, body, name):
        """The class body defines a method or property ``name``."""
        for statement in body.named_children:
            if statement.type == "decorated_definition":
                statement = statement.child_by_field_name("definition")
            if (
                statement is not None
                and statement.type == "function_definition"
                and text(statement.child_by_field_name("name"), self.content) == name
            ):
                return True
        return False

    def _initialised(self, body, attribute):
        """The one ``self.<attribute> = value`` among the top-level
        statements of the class's ``__init__``, else None."""
        found = []
        for statement in body.named_children:
            function = statement
            if function.type == "decorated_definition":
                function = function.child_by_field_name("definition")
            if (
                function is None
                or function.type != "function_definition"
                or text(function.child_by_field_name("name"), self.content)
                != "__init__"
            ):
                continue
            block = function.child_by_field_name("body")
            for line in block.named_children if block is not None else ():
                if line.type != "expression_statement":
                    continue
                for child in line.named_children:
                    if child.type != "assignment":
                        continue
                    left = child.child_by_field_name("left")
                    if (
                        left.type == "attribute"
                        and text(left.child_by_field_name("object"), self.content)
                        == "self"
                        and text(left.child_by_field_name("attribute"), self.content)
                        == attribute
                        and child.child_by_field_name("right") is not None
                    ):
                        found.append(child)
        return found[0] if len(found) == 1 else None

    def _assigned_elsewhere(self, name, scope):
        """A module name rebound inside a function (``global``) is not fixed."""
        if scope is not self.root:
            return False
        if self.language != "python":
            return name in self._assigned_in_functions()
        stack = [self.root]
        while stack:
            node = stack.pop()
            if node.type in _FUNCTIONS[self.language]:
                # A Python function assigning the name has its own local
                # unless it declares it global.
                if self._collect(node).get(name) and _declares_global(
                    node, name, self.content
                ):
                    return True
            stack.extend(node.named_children)
        return False

    def _assigned_in_functions(self):
        """The names some function assigns without binding them itself
        (JavaScript/TypeScript, Go): found in one walk of the file, since a
        large file asks for many names."""
        if self._function_assigned is not None:
            return self._function_assigned
        own = ("assignment_expression", "assignment_statement")
        kinds = (*own, "augmented_assignment_expression")
        functions = _FUNCTIONS[self.language]
        found = set()
        stack = [self.root]
        while stack:
            node = stack.pop()
            stack.extend(node.named_children)
            if node.type not in kinds:
                continue
            left = node.child_by_field_name("left")
            if left is None:
                continue
            targets = left.named_children if left.type == "expression_list" else [left]
            for target in targets:
                if target.type != "identifier":
                    continue
                name = text(target, self.content)
                if name in found:
                    continue
                function = node.parent
                while function is not None:
                    if function.type in functions and not any(
                        binding[0].type not in kinds
                        for binding in self._collect(function).get(name, [])
                    ):
                        found.add(name)
                        break
                    function = function.parent
        self._function_assigned = found
        return found

    def _fold(self, key, node, depth):
        if key in self._active or depth >= _MAX_DEPTH:
            return PLACEHOLDER
        self._active.add(key)
        try:
            return self.evaluate(node, depth + 1)
        finally:
            self._active.discard(key)

    # -- expressions --------------------------------------------------------

    def evaluate(self, node, depth=0):
        """The expression's text with PLACEHOLDER for what is not fixed."""
        if node is None:
            return PLACEHOLDER
        if self.environment is not None:
            value = self.environment.value(node, self, depth)
            if value is not None:
                return value
        configuration = _CONFIG.get(id(self.content))
        if configuration is not None:
            value = configuration.value(node, self)
            if value is not None:
                return value
        content, kind = self.content, node.type
        if kind in ("call", "call_expression"):
            builder = _URL_BUILDERS.get(id(content))
            if builder is not None:
                value = builder.value(node, self)
                if value is not None:
                    return value
        if self.modules is not None and kind in (
            "identifier",
            "attribute",
            "call",
            "call_expression",
        ):
            value = self.modules.value(node, self, depth)
            if value is not None:
                return value
        if kind in (
            "identifier",
            "member_expression",
            "subscript_expression",
            "call_expression",
        ):
            span = (node.start_byte, node.end_byte)
            value = self.compiler.get(span)
            if isinstance(value, tuple):
                # The literals the checker narrowed the name to here.
                value = ALTERNATIVES.join(value) if _CHOICES.get() else None
            if value is not None:
                return value
            read = self.compiler_environment.get(span)
            if read is not None:
                if self.environment is None:
                    return PLACEHOLDER
                return self.environment.resolve(*read)
        # TypeScript's type assertions and checks (``x as T``,
        # ``x satisfies T``, ``x!``) have the value of their expression.
        if kind in (
            "parenthesized_expression",
            "as_expression",
            "satisfies_expression",
            "non_null_expression",
        ):
            return (
                self.evaluate(node.named_children[0], depth)
                if node.named_children
                else PLACEHOLDER
            )
        if kind in ("identifier", "shorthand_property_identifier"):
            return self._name(node, depth)
        # A conditional whose branches have the same value has that value,
        # whatever the condition (``prod ? "//host:1" : "//host:1"``).
        branches = condition = None
        if kind == "ternary_expression":
            branches = (
                node.child_by_field_name("consequence"),
                node.child_by_field_name("alternative"),
            )
            condition = node.child_by_field_name("condition")
        elif kind == "conditional_expression" and self.language == "python":
            values = [c for c in node.named_children if c.type != "comment"]
            if len(values) == 3:
                branches, condition = (values[0], values[2]), values[1]
        if branches is not None:
            decided = self._decided(condition, depth)
            if decided is not None:
                # A condition the known value settles (a helper adding a
                # leading "/" only where the path it is given lacks one).
                return self.evaluate(branches[0] if decided else branches[1], depth)
            first, second = (self.evaluate(b, depth) for b in branches)
            if first == second and PLACEHOLDER not in first:
                return first
            if (
                isinstance(first, str)
                and isinstance(second, str)
                and _shared_resource(first, second)
            ):
                # Branches that differ only in a query or fragment (``q ?
                # `${path}?${q}` : path``) address the same resource.
                return _shared_resource(first, second)
            if _CHOICES.get() and all(
                isinstance(v, str) and v.strip(PLACEHOLDER) and ITEMS not in v
                for v in (first, second)
            ):
                # Where a value is used one at a time: either branch's, also
                # a branch with unknown parts beside its literal text (``base
                # + path``), as a variable written in a branch is.
                return ALTERNATIVES.join(
                    dict.fromkeys(alternatives(first) + alternatives(second))
                )
            return PLACEHOLDER
        if self.language == "python":
            if kind == "string":
                value = _python_string(node, content, self, depth)
                return PLACEHOLDER if value is None else value
            if kind == "concatenated_string":
                return self.concat(
                    [self.evaluate(c, depth) for c in node.named_children]
                )
            if kind == "binary_operator":
                operator = text(node.child_by_field_name("operator"), content)
                left = self.evaluate(node.child_by_field_name("left"), depth)
                if operator == "+":
                    return self.concat(
                        [left, self.evaluate(node.child_by_field_name("right"), depth)]
                    )
                left = self.part(left)
                if operator == "%":
                    return re.sub(
                        r"%(?:\([^)]*\))?[-#0 +]*\d*(?:\.\d+)?[sdifr]",
                        PLACEHOLDER,
                        left,
                    )
                return PLACEHOLDER
            if kind == "attribute":
                return self._class_attribute(node, depth)
            if kind == "list":
                return self._items(node.named_children, depth)
            if kind == "call":
                value = self._self_call(node, depth)
                if value is not None:
                    return value
                function = node.child_by_field_name("function")
                if function.type == "attribute":
                    replaced = self._replace(
                        function, node.child_by_field_name("arguments"), depth
                    )
                    if replaced is not None:
                        return replaced
                    converted = _CASE_CONVERSIONS[self.language].get(
                        text(function.child_by_field_name("attribute"), content)
                    )
                    arguments = node.child_by_field_name("arguments")
                    if converted is not None and not (
                        arguments is not None and arguments.named_children
                    ):
                        return converted(
                            self.evaluate(function.child_by_field_name("object"), depth)
                        )
                if (
                    function.type == "attribute"
                    and text(function.child_by_field_name("attribute"), content)
                    == "split"
                ):
                    return self._split(
                        function.child_by_field_name("object"),
                        node.child_by_field_name("arguments"),
                        depth,
                    )
                if (
                    function.type == "attribute"
                    and text(function.child_by_field_name("attribute"), content)
                    == "format"
                ):
                    template = self.evaluate(
                        function.child_by_field_name("object"), depth
                    )
                    return self._format(
                        template, node.child_by_field_name("arguments"), depth
                    )
            if kind == "subscript":
                value = self._python_item(node, depth)
                if value is not None:
                    return value
            return PLACEHOLDER
        if self.language in ("javascript", "typescript"):
            if kind == "string":
                parts = []
                for child in node.named_children:
                    if child.type == "string_fragment":
                        parts.append(text(child, content))
                    elif child.type == "escape_sequence":
                        parts.append(_unescape(text(child, content)))
                return "".join(parts)
            if kind == "template_string":
                parts = []
                for child in node.named_children:
                    if child.type == "string_fragment":
                        parts.append(text(child, content))
                    elif child.type == "template_substitution":
                        inner = child.named_children
                        parts.append(
                            self.evaluate(inner[0], depth) if inner else PLACEHOLDER
                        )
                    elif child.type == "escape_sequence":
                        parts.append(_unescape(text(child, content)))
                return self.concat(parts)
            if kind == "binary_expression":
                operator = node.child_by_field_name("operator")
                if operator is not None and operator.type == "+":
                    return self.concat(
                        [
                            self.evaluate(node.child_by_field_name("left"), depth),
                            self.evaluate(node.child_by_field_name("right"), depth),
                        ]
                    )
                if operator is not None and operator.type in ("??", "||"):
                    # options.key ?? fallback, with options an object literal;
                    # a parameter the call leaves out (undefined) takes the
                    # fallback, a known text (never null or undefined) is
                    # itself, and an empty one is falsy for ||.
                    operand = node.child_by_field_name("left")
                    left = self._field(operand, depth)
                    if left is None and (
                        self._omitted(operand) or self._unwritten(operand, depth)
                    ):
                        left = _MISSING
                    if left is None:
                        left = self.evaluate(operand, depth)
                        if PLACEHOLDER in left:
                            left = None
                    if left is _MISSING or (operator.type == "||" and left == ""):
                        return self.evaluate(node.child_by_field_name("right"), depth)
                    return PLACEHOLDER if left is None else left
            if kind == "new_expression":
                value = self._new_url(node, depth)
                if value is not None:
                    return value
            if kind == "member_expression":
                value = self._url_part(
                    node.child_by_field_name("object"),
                    text(node.child_by_field_name("property"), content),
                    depth,
                )
                if value is not None:
                    return value
                value = self._field(node, depth)
                if value is not None:
                    return PLACEHOLDER if value is _MISSING else value
                owner = node.child_by_field_name("object")
                key = node.child_by_field_name("property")
                if (
                    owner.type == "identifier"
                    and key is not None
                    and key.type == "property_identifier"
                    and (
                        self._bound_to_call(owner)
                        or self._bound_locally(owner)
                        or self._kept_or_replaced(owner) is not None
                    )
                ):
                    # A name bound to an object some call returns
                    # (``const p = this.params(); p.url``), or a function's
                    # own object (``const p = { url, init }``, also one
                    # hooks may replace). A module-level object is left
                    # alone: other functions may write its members.
                    value = self.object_field(owner, text(key, content), depth + 1)
                    if isinstance(value, str):
                        return value
            if (
                kind == "member_expression"
                and node.child_by_field_name("object").type == "this"
                and node.child_by_field_name("property").type == "property_identifier"
            ):
                return self._this_field(node, depth)
            if kind == "array":
                return self._items(node.named_children, depth)
            if kind == "call_expression":
                value = self._this_call(node, depth)
                if value is not None:
                    return value
                value = self._object_keys(node, depth)
                if value is not None:
                    return value
                function = node.child_by_field_name("function")
                if function is not None and function.type == "member_expression":
                    converted = _CASE_CONVERSIONS[self.language].get(
                        text(function.child_by_field_name("property"), content)
                    )
                    arguments = node.child_by_field_name("arguments")
                    if converted is not None and not (
                        arguments is not None and arguments.named_children
                    ):
                        return converted(
                            self.evaluate(function.child_by_field_name("object"), depth)
                        )
                    replaced = self._replace(function, arguments, depth)
                    if replaced is not None:
                        return replaced
                    if not (arguments is not None and arguments.named_children):
                        value = self._url_part(
                            function.child_by_field_name("object"),
                            text(function.child_by_field_name("property"), content)
                            + "()",
                            depth,
                        )
                        if value is not None:
                            return value
                if (
                    function is not None
                    and function.type == "member_expression"
                    and text(function.child_by_field_name("property"), content)
                    == "split"
                ):
                    return self._split(
                        function.child_by_field_name("object"),
                        node.child_by_field_name("arguments"),
                        depth,
                    )
            return PLACEHOLDER
        if self.language == "go":
            if kind == "interpreted_string_literal":
                parts = []
                for child in node.named_children:
                    if child.type == "interpreted_string_literal_content":
                        parts.append(text(child, content))
                    elif child.type == "escape_sequence":
                        parts.append(_unescape(text(child, content)))
                return "".join(parts)
            if kind == "raw_string_literal":
                return "".join(
                    text(c, content)
                    for c in node.named_children
                    if c.type == "raw_string_literal_content"
                )
            if kind == "binary_expression":
                operator = node.child_by_field_name("operator")
                if operator is not None and operator.type == "+":
                    return self.concat(
                        [
                            self.evaluate(node.child_by_field_name("left"), depth),
                            self.evaluate(node.child_by_field_name("right"), depth),
                        ]
                    )
            if kind == "composite_literal":
                # []string{a, b}: its elements.
                kind_of = node.child_by_field_name("type")
                body = node.child_by_field_name("body")
                if (
                    kind_of is not None
                    and kind_of.type == "slice_type"
                    and text(kind_of, content) == "[]string"
                    and body is not None
                ):
                    return self._items(
                        [
                            c.named_children[0] if c.type == "literal_element" else c
                            for c in body.named_children
                        ],
                        depth,
                    )
                return PLACEHOLDER
            if kind == "selector_expression":
                found = self._parameter_field(node, depth)
                if found is not None:
                    return found
                # net/http's method constants (http.MethodPost is "POST").
                written = text(node, content)
                if written.startswith("http.Method"):
                    method = written[len("http.Method") :].upper()
                    if method in HTTP_METHODS:
                        return method
            if kind == "call_expression":
                function = node.child_by_field_name("function")
                value = self._parameter_method(node, function)
                if value is not None:
                    return value
                converted = _CASE_CONVERSIONS[self.language].get(
                    text(function, content)
                )
                if converted is not None:
                    arguments = [
                        c
                        for c in node.child_by_field_name("arguments").named_children
                        if c.type != "comment"
                    ]
                    if len(arguments) == 1:
                        return converted(self.evaluate(arguments[0], depth))
                    return PLACEHOLDER
                if text(function, content) == "strings.Split":
                    arguments = [
                        c
                        for c in node.child_by_field_name("arguments").named_children
                        if c.type != "comment"
                    ]
                    if len(arguments) == 2:
                        return self._split(arguments[0], arguments[1], depth)
                    return PLACEHOLDER
                if text(function, content) == "fmt.Sprintf":
                    arguments = [
                        c
                        for c in node.child_by_field_name("arguments").named_children
                        if c.type != "comment"
                    ]
                    if arguments:
                        template = self.evaluate(arguments[0], depth)
                        return self._sprintf(template, arguments[1:], depth)
            return PLACEHOLDER
        return PLACEHOLDER


# A URL with a scheme (``https://host``) or protocol-relative (``//host``):
# the match ends where its host begins.
_ABSOLUTE = re.compile(r"^(?:[a-zA-Z][a-zA-Z0-9+.-]*:)?//")
_URL_PARTS = frozenset(("href", "toString()", "toJSON()", "pathname", "search"))


# The standard library's string replacements given two strings, by
# language: how many occurrences each replaces (None: every one).
# JavaScript's ``replace`` with a string pattern replaces the first.
_REPLACEMENTS = {
    "javascript": {"replace": 1, "replaceAll": None},
    "python": {"replace": None},
}
_REPLACEMENTS["typescript"] = _REPLACEMENTS["javascript"]


# The JavaScript regular expression syntax that Python's ``re`` reads the
# same way: escapes, classes, groups (no named or lookbehind groups),
# quantifiers and anchors; flags i, m, s and u map, g says every match.
# JavaScript's \d, \w and \b are ASCII (Python's re.ASCII reads them so);
# its \s takes Unicode spaces Python's sets differ on, so it is refused.
_SCRIPT_REGEX_FLAGS = {"i": re.IGNORECASE, "m": re.MULTILINE, "s": re.DOTALL, "u": 0}
_SCRIPT_ONLY_SYNTAX = re.compile(r"\(\?<|\\[ckuSs]|\$\{|\\0\d|\[\^?\]")


def _replaced_around_unknown(subject, old):
    """``subject`` (text with unknown parts) after replacing the fixed text
    ``old``: unchanged when ``old`` cannot occur in its known parts or run
    across where an unknown part meets one (the unknown parts stay
    unknown, whatever is replaced inside them), else unknown."""
    if not isinstance(old, str):
        return PLACEHOLDER
    parts = subject.split(PLACEHOLDER)
    for index, known in enumerate(parts):
        if old in known:
            return PLACEHOLDER
        for size in range(1, min(len(old), len(known) + 1)):
            # The start of ``old`` ends this part before an unknown one, or
            # its end starts this part after one.
            if index < len(parts) - 1 and known.endswith(old[:size]):
                return PLACEHOLDER
            if index > 0 and known.startswith(old[-size:]):
                return PLACEHOLDER
    return subject


def _script_regex(node, content):
    """(compiled pattern, every match) of a JavaScript regex literal, or
    None when Python cannot read it the same way."""
    pattern = node.child_by_field_name("pattern")
    flags = node.child_by_field_name("flags")
    if pattern is None:
        return None
    written = text(pattern, content)
    letters = text(flags, content) if flags is not None else ""
    if _SCRIPT_ONLY_SYNTAX.search(written):
        return None
    bits = re.ASCII
    for letter in letters:
        if letter == "g":
            continue
        if letter not in _SCRIPT_REGEX_FLAGS:
            return None
        bits |= _SCRIPT_REGEX_FLAGS[letter]
    try:
        return re.compile(written, bits), "g" in letters
    except re.error:
        return None


# The standard library's case conversions of a string, by language:
# JavaScript's String.prototype methods and Python's str methods (called on
# the string, without arguments), Go's strings functions (given it). The
# markers for unknown text, items and alternatives have no case, so a
# value's known text is converted and the rest stays as it is.
_CASE_CONVERSIONS = {
    "javascript": {"toLowerCase": str.lower, "toUpperCase": str.upper},
    "python": {"lower": str.lower, "upper": str.upper},
    "go": {"strings.ToLower": str.lower, "strings.ToUpper": str.upper},
}
_CASE_CONVERSIONS["typescript"] = _CASE_CONVERSIONS["javascript"]


def _identifiers(node):
    if node is None:
        return []
    if node.type in ("identifier", "shorthand_property_identifier_pattern"):
        return [node]
    found = []
    for child in node.named_children:
        if child.type == "assignment_pattern" or (
            child.type == "object_assignment_pattern"
        ):
            # A default value binds nothing.
            found.extend(_identifiers(child.child_by_field_name("left")))
            continue
        if child.type in ("required_parameter", "optional_parameter"):
            found.extend(_identifiers(child.child_by_field_name("pattern")))
            continue
        found.extend(_identifiers(child))
    return found


def _declares_global(function, name, content):
    stack = [function]
    while stack:
        node = stack.pop()
        if node.type in ("global_statement", "nonlocal_statement") and any(
            text(c, content) == name for c in node.named_children
        ):
            return True
        stack.extend(node.named_children)
    return False


def go_parameters(function, content):
    """The names of a Go function's parameters in order, each name of a
    ``a, b string`` declaration counted; ending with None at a variadic
    parameter (``args ...T``), whose call arguments are not one value."""
    parameters = function.child_by_field_name("parameters")
    found = []
    for declaration in parameters.named_children if parameters is not None else ():
        if declaration.type == "parameter_declaration":
            names = declaration.children_by_field_name("name")
            if not names:
                found.append(None)  # an unnamed parameter
                continue
            found.extend(text(n, content) for n in names)
        elif declaration.type == "variadic_parameter_declaration":
            found.append(None)
            break
    return found


def python_parameters(function, content):
    """[(name, default node or None)] of the positional parameters of a
    Python ``def``, in order, ending with None at the first parameter that
    is not one (``*args``, a bare ``*``, ``**kwargs``); a ``/`` marker is
    skipped."""
    parameters = function.child_by_field_name("parameters")
    found = []
    for parameter in parameters.named_children if parameters is not None else ():
        kind = parameter.type
        if kind == "comment" or kind == "positional_separator":
            continue
        if kind == "identifier":
            found.append((text(parameter, content), None))
        elif kind == "typed_parameter":
            inner = parameter.named_children[0] if parameter.named_children else None
            if inner is None or inner.type != "identifier":
                found.append(None)
                break
            found.append((text(inner, content), None))
        elif kind in ("default_parameter", "typed_default_parameter"):
            name = parameter.child_by_field_name("name")
            if name is None or name.type != "identifier":
                found.append(None)
                break
            found.append((text(name, content), parameter.child_by_field_name("value")))
        else:
            found.append(None)
            break
    return found


def _python_nodes(root):
    stack = [root]
    while stack:
        node = stack.pop()
        yield node
        stack.extend(node.named_children)


def _python_targets(node):
    """The names a Python assignment target rebinds: ``a, b = ...`` binds
    both, ``app[key] = ...`` and ``self.x = ...`` bind none."""
    if node is None or node.type in ("subscript", "attribute"):
        return []
    if node.type == "identifier":
        return [node]
    found = []
    for child in node.named_children:
        found.extend(_python_targets(child))
    return found


def _heritage(cls):
    """The expression a class extends, or None."""
    heritage = next((c for c in cls.named_children if c.type == "class_heritage"), None)
    if heritage is None:
        return None
    clause = next(
        (c for c in heritage.named_children if c.type == "extends_clause"), heritage
    )
    return clause.child_by_field_name("value") or next(
        iter(clause.named_children), None
    )


# Array.prototype methods that call their callback with each element first.
_ARRAY_ITERATION = frozenset(
    ("forEach", "map", "flatMap", "filter", "find", "findIndex", "some", "every")
)


def _single_parameter(function):
    """The parameter of a JavaScript/TypeScript arrow function written
    without parentheses (``url => ...``), or None."""
    if function.type != "arrow_function":
        return None
    parameter = function.child_by_field_name("parameter")
    if parameter is None or parameter.type != "identifier":
        return None
    return parameter


def _pattern_entries(pattern, content):
    """(key, local name node, default node or None) of the properties an
    object pattern destructures by plain name."""
    for item in pattern.named_children:
        if item.type == "shorthand_property_identifier_pattern":
            yield text(item, content), item, None
        elif item.type == "object_assignment_pattern":
            left = item.child_by_field_name("left")
            if (
                left is not None
                and left.type == "shorthand_property_identifier_pattern"
            ):
                yield text(left, content), left, item.child_by_field_name("right")
        elif item.type == "pair_pattern":
            key = item.child_by_field_name("key")
            value = item.child_by_field_name("value")
            default = None
            if value is not None and value.type == "assignment_pattern":
                default = value.child_by_field_name("right")
                value = value.child_by_field_name("left")
            if (
                key is not None
                and key.type == "property_identifier"
                and value is not None
                and value.type == "identifier"
            ):
                yield text(key, content), value, default


def several_returned(function):
    """The expressions of a function's ``return`` statements, outside the
    functions and classes it declares, when its body is a block with
    several and each returns one; else None."""
    body = function.child_by_field_name("body")
    if body is None or body.type != "statement_block":
        return None
    found, stack = [], list(body.named_children)
    while stack:
        node = stack.pop()
        if node.type in _NESTED_SCOPES:
            continue
        if node.type == "return_statement":
            values = [c for c in node.named_children if c.type != "comment"]
            if len(values) != 1:
                return None
            found.append(values[0])
            continue
        stack.extend(node.named_children)
    return found if len(found) > 1 else None


_NESTED_SCOPES = frozenset(
    (
        "arrow_function",
        "function_expression",
        "function",
        "function_declaration",
        "generator_function",
        "generator_function_declaration",
        "method_definition",
        "class",
        "class_declaration",
    )
)


def _shared_resource(first, second):
    """The resource two texts share when they differ only after a query or
    fragment mark, else None."""
    resources = {re.split(r"[?#]", v, maxsplit=1)[0] for v in (first, second)}
    if len(resources) != 1:
        return None
    resource = resources.pop()
    return resource if resource and ITEMS not in resource else None


def one_of(values):
    """The value of several returned texts: their one value; the same path
    under an unknown base when they differ only in whether one is joined in
    front (``path`` beside ``${base}${path}``); the resource they share when
    they differ only after a query or fragment (``path``,
    ``url.pathname + url.search``); or, where a value is used one at a time
    (``alternatives_fold``), each of them; else unknown text."""
    distinct = list(dict.fromkeys(values))
    if len(distinct) == 1:
        return distinct[0]
    rests = {v[1:] if v.startswith(PLACEHOLDER) else v for v in distinct}
    if len(rests) == 1:
        # The same text, under a base not known in some of them (a
        # configured address joined in front, or none): an unknown base.
        rest = rests.pop()
        if rest and rest.startswith("/") and ITEMS not in rest:
            return PLACEHOLDER + rest
    resources = {re.split(r"[?#]", v, maxsplit=1)[0] for v in distinct}
    if len(resources) == 1:
        resource = resources.pop()
        if resource and ITEMS not in resource:
            return resource
    if _CHOICES.get() and all(
        v.strip(PLACEHOLDER) and ITEMS not in v for v in distinct
    ):
        return ALTERNATIVES.join(
            dict.fromkeys(a for v in distinct for a in alternatives(v))
        )
    return PLACEHOLDER


class _Rest:
    """The key of a parameter a rest pattern binds (``{a, b, ...rest}``):
    the passed object without ``keys``."""

    def __init__(self, keys):
        self.keys = frozenset(keys)


def _pattern_rest(pattern, name, content):
    """``_Rest`` of the object pattern's ``...name``, or None."""
    for item in pattern.named_children:
        if item.type == "rest_pattern" and item.named_children:
            local = item.named_children[0]
            if local.type == "identifier" and text(local, content) == name:
                return _Rest(key for key, _, _ in _pattern_entries(pattern, content))
    return None


def _pattern_key(pattern, name, content):
    """The property of an object pattern that binds ``name``, or None."""
    for key, local, _ in _pattern_entries(pattern, content):
        if text(local, content) == name:
            return key
    return None


def _pattern_default(function, index, key, content):
    """The default of property ``key`` of the object pattern that is
    parameter ``index`` of ``function``, or None."""
    parameters = function.child_by_field_name("parameters")
    if parameters is None:
        return None
    positional = [p for p in parameters.named_children if p.type != "comment"]
    if index >= len(positional):
        return None
    pattern = positional[index].child_by_field_name("pattern") or positional[index]
    if pattern.type != "object_pattern":
        return None
    for found, _, default in _pattern_entries(pattern, content):
        if found == key:
            return default
    return None
