"""Redux actions as in-app messages.

An action is an object with a ``type`` property (the Flux standard action
Redux takes): an object literal ``{type: K, ...}`` in a file of a package
that depends on Redux (``redux``, ``@reduxjs/toolkit``) publishes ``K``, and
a reducer's ``case K:`` under ``switch (<x>.type)``, or an
``if (<x>.type === K)``, consumes it, where ``x`` is the reducer's second
parameter (Redux calls ``reducer(state, action)``). A reducer is a function
the store is built from: scip-typescript resolves a call to Redux's ``combineReducers``,
``createStore`` or ``legacy_createStore``, or Redux Toolkit's
``configureStore`` (its ``reducer`` option), and the function is a value
given to it (``reducers``); a ``.type`` test anywhere else (a form field's
type, a message from a worker) is not read. The destination is ``K``'s text when
the compiler folds it to a string (``"ADD_TODO"``, a string enum member, a
``const``), else the declaration scip-typescript resolves ``K`` to
(``keyMirror({RECEIVED_CHANNEL: null})`` gives a property with no string
value): the same declaration links a dispatch to the reducers handling it
whichever module each imports it through. A name SCIP gives only a local
symbol is not read.

Broker ``redux``; the tool keeps only destinations that both a publisher
and a consumer name (``matched``), so an object that is no action (``{type:
"button"}``) adds nothing.
"""

import json
from pathlib import Path, PurePosixPath
import re

from deepthought.analysis.tools.service_contracts.values.folding import (
    PLACEHOLDER,
    Folder,
)
from deepthought.analysis.tools.service_contracts.jobs.python_jobs import (
    _at as _at_any,
    _walk,
)


def _at(symbols, file, node):
    """The symbols SCIP gives the name at ``node``, without local ones: a
    local symbol (``local 3``) means nothing outside its document."""
    return tuple(s for s in _at_any(symbols, file, node) if not s.startswith("local "))


BROKER = "redux"
CLIENT = "redux"
_PACKAGES = frozenset({"redux", "@reduxjs/toolkit"})
_STORE_CALLS = frozenset(
    {"combineReducers", "createStore", "legacy_createStore", "configureStore"}
)
_FUNCTIONS = frozenset(
    {
        "function_declaration",
        "generator_function_declaration",
        "function_expression",
        "function",
        "arrow_function",
        "method_definition",
    }
)
_SYMBOL = re.compile(r"^scip-typescript npm (\S+) \S+ (.+)$")


def module_resolver(result, fallback):
    """``resolve(file, specifier)``: the analyzed file the TypeScript
    compiler resolves an import of ``result`` to (``paths``, ``baseUrl``
    and index files as the compiler reads them, from
    ``result.compiler_modules``), else what ``fallback`` gives."""
    compiled = result.compiler_modules
    targets = {}
    for item in result.imports if compiled is not None else ():
        target = compiled.runtime.get(item.id)
        if target:
            targets.setdefault((item.file, item.specifier), target[0])

    def resolve(file, specifier):
        return targets.get((file, specifier)) or fallback(file, specifier)

    return resolve


def uses_redux(root, file, cache):
    """Whether the package.json nearest above ``file`` depends on Redux."""
    for directory in PurePosixPath(file).parents:
        key = directory.as_posix()
        if key in cache:
            return cache[key]
        manifest = Path(root) / key / "package.json"
        if manifest.is_file():
            try:
                data = json.loads(manifest.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = {}
            listed = set()
            for field in ("dependencies", "devDependencies", "peerDependencies"):
                if isinstance(data, dict) and isinstance(data.get(field), dict):
                    listed.update(data[field])
            cache[key] = bool(listed & _PACKAGES)
            return cache[key]
    return False


def _named(node):
    """The identifier a reference ends with: itself, or a member access's
    property."""
    if node.type == "member_expression":
        return node.child_by_field_name("property")
    if node.type in ("identifier", "property_identifier"):
        return node
    return None


def _symbol_name(symbol):
    """A readable, unique name for a non-local scip-typescript symbol:
    package and descriptor path, backticks dropped."""
    match = _SYMBOL.match(symbol)
    if match is None:
        return None
    package, descriptor = match.groups()
    return f"{package}:{descriptor.replace('`', '').rstrip('.')}"


def _is_type_access(node, content):
    """``<x>.type`` (a member access of the property ``type``) where ``x``
    is the action parameter of the function around it: Redux calls a
    reducer as ``reducer(state, action)``, so only the second parameter is
    the action; ``state.type`` (a state shaped as a tagged union) is not."""
    while node is not None and node.type == "parenthesized_expression":
        node = next(iter(node.named_children), None)
    if node is None or node.type != "member_expression":
        return False
    name = node.child_by_field_name("property")
    if name is None or content[name.start_byte : name.end_byte] != b"type":
        return False
    target = node.child_by_field_name("object")
    if target is None or target.type != "identifier":
        return False
    action = _action_parameter(node)
    return action is not None and action == content[target.start_byte : target.end_byte]


def _action_parameter(node):
    """The name of the second parameter of the function around ``node``,
    None when it has no plain named second parameter."""
    while node is not None and node.type not in _FUNCTIONS:
        node = node.parent
    if node is None:
        return None
    parameters = node.child_by_field_name("parameters")
    if parameters is None:
        return None
    listed = [c for c in parameters.named_children if c.type != "comment"]
    if len(listed) < 2:
        return None
    second = listed[1]
    if second.type in ("required_parameter", "optional_parameter"):
        second = second.child_by_field_name("pattern")
    if second is not None and second.type == "assignment_pattern":
        second = second.child_by_field_name("left")
    if second is None or second.type != "identifier":
        return None
    return second.text


def _library_call(symbols):
    """(package, function) of the library function a callee resolves to."""
    for symbol in symbols:
        match = _SYMBOL.match(symbol)
        if match is None:
            continue
        name = match.group(2).rstrip(".").rsplit("/", 1)[-1].removesuffix("()")
        package = match.group(1)
        if package.startswith("@types/"):
            # DefinitelyTyped declarations of a package: @types/a__b is @a/b.
            package = package.removeprefix("@types/")
            if "__" in package:
                package = "@" + package.replace("__", "/", 1)
        return package, name
    return None


def _store_call(symbols):
    """The Redux store function a call's callee resolves to, or None."""
    call = _library_call(symbols)
    if call is None or call[0] not in _PACKAGES or call[1] not in _STORE_CALLS:
        return None
    return call[1]


def _key(pair, content):
    key = pair.child_by_field_name("key")
    if key is None or key.type not in ("property_identifier", "string"):
        return None
    return content[key.start_byte : key.end_byte].strip(b"'\"")


def _values(node, content):
    """The reducers an object of reducers (``{a, b: f}``) gives, or the
    node itself."""
    if node is None:
        return []
    if node.type != "object":
        return [node]
    found = []
    for child in node.named_children:
        if child.type == "shorthand_property_identifier":
            found.append(child)
        elif child.type == "pair":
            found.append(child.child_by_field_name("value"))
    return [n for n in found if n is not None]


def _default_imports(root, content):
    """{local name: module specifier} of a file's default imports."""
    found = {}
    for node in root.named_children:
        if node.type != "import_statement":
            continue
        source = node.child_by_field_name("source")
        clause = next(
            (c for c in node.named_children if c.type == "import_clause"), None
        )
        if source is None or clause is None:
            continue
        for child in clause.named_children:
            if child.type == "identifier":
                text = content[child.start_byte : child.end_byte].decode()
                found[text] = content[source.start_byte : source.end_byte].decode()[
                    1:-1
                ]
    return found


def reducers(file, tree, content, indexed, resolve):
    """The symbols, inline function positions ``(file, byte)`` and default
    exports ``(file, "default")`` of the functions one file builds a Redux
    store from; ``resolve(file, specifier)`` is the repository file a module
    specifier names. SCIP gives an anonymous default export no symbol, so
    one imported by default is found through its module."""
    found = set()
    imports = None
    for node in _walk(tree.root_node):
        if node.type != "call_expression":
            continue
        callee = _named(node.child_by_field_name("function") or node)
        if callee is None:
            continue
        call = _store_call(_at(indexed.symbols, file, callee))
        arguments = node.child_by_field_name("arguments")
        first = next(iter(arguments.named_children), None) if arguments else None
        if call is None or first is None:
            continue
        if call == "configureStore":
            # configureStore({reducer: rootReducer | {a, b: f}})
            values = [
                v
                for c in (first.named_children if first.type == "object" else ())
                if c.type == "pair" and _key(c, content) == b"reducer"
                for v in _values(c.child_by_field_name("value"), content)
            ]
        else:
            values = _values(first, content)
        for value in values:
            if value.type in _FUNCTIONS:
                found.add((file, value.start_byte))
                continue
            named = _named(value) or (
                value if value.type == "shorthand_property_identifier" else None
            )
            if named is None:
                continue
            symbols = [
                s
                for s in _at(indexed.symbols, file, named)
                if not s.startswith("local ")
            ]
            found.update(symbols)
            if not symbols:
                if imports is None:
                    imports = _default_imports(tree.root_node, content)
                specifier = imports.get(
                    content[named.start_byte : named.end_byte].decode()
                )
                target = resolve(file, specifier) if specifier else None
                if target is not None:
                    found.add((target, "default"))
                # An import renamed with `as`: the module's export.
                module, exported = _named_imports(tree.root_node, content).get(
                    content[named.start_byte : named.end_byte].decode(), (None, None)
                )
                target = resolve(file, module) if module else None
                if target is not None:
                    found.add((target, exported))
    return found


def _reducer(node, file, indexed, known):
    """Whether the function ``node`` is in is one of the store's reducers."""
    while node is not None and node.type not in _FUNCTIONS:
        node = node.parent
    if node is None:
        return False
    if (file, node.start_byte) in known:
        return True
    if (
        node.parent is not None
        and node.parent.type == "export_statement"
        and (file, "default") in known
        and any(c.type == "default" for c in node.parent.children)
    ):
        return True
    name = node.child_by_field_name("name")
    if name is None and node.parent is not None:
        if node.parent.type == "variable_declarator":
            name = node.parent.child_by_field_name("name")
        elif node.parent.type == "pair":
            name = node.parent.child_by_field_name("key")
    if name is None:
        return False
    if (file, "default") in known and name.text in _default_names(node):
        return True
    return bool(
        known.intersection((*_at(indexed.defined, file, name), *_exported(name, file)))
    )


def _default_names(function):
    """The names a module's default export gives as a reducer, read from
    the file of ``function``: ``export default reducer``, or the arguments
    of a higher-order reducer ``export default wrap(reducer)`` (nested
    calls too) when ``function`` takes a reducer's (state, action)."""
    root = function
    while root.parent is not None:
        root = root.parent
    parameters = function.child_by_field_name("parameters")
    takes_action = parameters is not None and (
        len([c for c in parameters.named_children if c.type != "comment"]) >= 2
    )
    found = set()
    for statement in root.named_children:
        if statement.type != "export_statement" or not any(
            c.type == "default" for c in statement.children
        ):
            continue
        value = statement.child_by_field_name("value")
        if value is None:
            continue
        if value.type == "identifier":
            found.add(value.text)
            continue
        calls = [value] if value.type == "call_expression" and takes_action else []
        while calls:
            call = calls.pop()
            arguments = call.child_by_field_name("arguments")
            for argument in arguments.named_children if arguments else ():
                if argument.type == "identifier":
                    found.add(argument.text)
                elif argument.type == "call_expression":
                    calls.append(argument)
    return found


def endpoints(
    file, tree, content, indexed, repository_id, definitions, language, known
):
    """(MessageEndpoints, MessageUnreads) of one JavaScript or TypeScript
    file's Redux action sites; ``known`` is what ``reducers`` found across
    the repository."""
    from deepthought.analysis.tools.service_contracts.brokers.messaging import (
        MessageUnread,
        _Sites,
    )

    sites = _Sites(tree, content, repository_id, file, definitions)
    folder = Folder(language, tree.root_node, content)

    def destination(value):
        if value is None:
            return None
        text = folder.evaluate(value)
        if isinstance(text, str) and text and PLACEHOLDER not in text:
            return text
        named = _named(value)
        if named is None:
            return None
        for symbol in _at(indexed.symbols, file, named):
            name = _symbol_name(symbol)
            if name is not None:
                return name
        # A property no declaration names (an object built at run time,
        # APP.INIT of createTypes('APP', ['INIT'])): the same property of
        # the same declared object holds the same value.
        target = (
            value.child_by_field_name("object")
            if value.type == "member_expression"
            else None
        )
        if target is not None and target.type == "identifier":
            for symbol in _at(indexed.symbols, file, target):
                name = _symbol_name(symbol)
                if name is not None:
                    return (
                        f"{name}.{content[named.start_byte : named.end_byte].decode()}"
                    )
        return None

    def add(node, role, value, scope=()):
        name = destination(value)
        if name is None and role == "publish":
            # Most objects with a type property are no actions.
            return
        if name is None:
            sites.unread.append(
                MessageUnread(
                    file, node.start_point[0] + 1, role, "destination_not_literal"
                )
            )
            return
        sites.add(node, role, BROKER, name, CLIENT, scope=scope)

    for node in _walk(tree.root_node):
        if node.type == "pair":
            if (
                _key(node, content) == b"type"
                and node.parent is not None
                and node.parent.type == "object"
            ):
                add(node, "publish", node.child_by_field_name("value"))
        elif node.type == "switch_statement":
            if not _reducer(node, file, indexed, known):
                continue
            if not _is_type_access(node.child_by_field_name("value"), content):
                continue
            body = node.child_by_field_name("body")
            for case in body.named_children if body is not None else ():
                if case.type == "switch_case":
                    add(
                        case,
                        "consume",
                        case.child_by_field_name("value"),
                        _case_lines(case),
                    )
        elif node.type == "binary_expression":
            operator = node.child_by_field_name("operator")
            if operator is None or operator.type not in ("===", "=="):
                continue
            if not _reducer(node, file, indexed, known):
                continue
            left = node.child_by_field_name("left")
            right = node.child_by_field_name("right")
            branch = _lines(_branch(node))
            if _is_type_access(left, content):
                add(node, "consume", right, branch)
            elif _is_type_access(right, content):
                add(node, "consume", left, branch)
    return sites.endpoints, sites.unread


def _returned_lines(function, content):
    """The lines whose values reach what ``function`` returns (its return
    statements' own lines and the assignments they read, element by
    element); () for anything but a function."""
    from deepthought.analysis.tools.tree_sitter.syntax import (
        _return_sources,
        _value_sources,
    )

    if function.type not in _FUNCTIONS:
        return ()
    found = set()
    for entry in _return_sources(function, content, _value_sources(function, content)):
        _, _, tokens = entry.partition(":")
        found.update(int(t) for t in tokens.split(",") if t.isdigit())
    return tuple(sorted(found))


def _lines(node):
    """(first line, last line) of ``node``, () without one."""
    if node is None:
        return ()
    return (node.start_point[0] + 1, node.end_point[0] + 1)


def _case_lines(case):
    """(first line, last line) of a switch case with the cases that fall
    through into it: up to the case that has statements of its own."""
    end = case
    while not any(c.type != "comment" for c in end.named_children[1:]):
        following = end.next_named_sibling
        if following is None or following.type not in ("switch_case", "switch_default"):
            break
        end = following
    return (case.start_point[0] + 1, end.end_point[0] + 1)


def _branch(test):
    """The code a condition guards: the consequence of the ``if`` or the
    conditional expression the test is the condition of (through ``&&``,
    ``||`` and parentheses); None elsewhere."""
    node = test
    while node.parent is not None and (
        node.parent.type == "parenthesized_expression"
        or (
            node.parent.type == "binary_expression"
            and node.parent.child_by_field_name("operator").type in ("&&", "||")
        )
    ):
        node = node.parent
    parent = node.parent
    if parent is None:
        return None
    if (
        parent.type == "if_statement"
        and parent.child_by_field_name("condition") == node
    ):
        return parent.child_by_field_name("consequence")
    if (
        parent.type == "ternary_expression"
        and parent.child_by_field_name("condition") == node
    ):
        return parent.child_by_field_name("consequence")
    return None


def matched(endpoints):
    """The Redux endpoints whose destination both a publisher and a consumer
    name; every other endpoint as it is."""
    brokers = (BROKER, "redux-state")
    roles = {}
    for e in endpoints:
        if e.broker in brokers:
            roles.setdefault((e.broker, e.destination), set()).add(e.role)
    return [
        e
        for e in endpoints
        if e.broker not in brokers
        or roles[(e.broker, e.destination)] >= {"publish", "consume"}
    ]


def _named_imports(root, content):
    """{local name: (module, imported name)} of a file's named imports."""
    found = {}
    for node in root.named_children:
        if node.type != "import_statement":
            continue
        source = node.child_by_field_name("source")
        if source is None:
            continue
        module = content[source.start_byte : source.end_byte].decode()[1:-1]
        for spec in _walk(node):
            if spec.type != "import_specifier":
                continue
            name = spec.child_by_field_name("name")
            alias = spec.child_by_field_name("alias") or name
            if name is not None:
                found[content[alias.start_byte : alias.end_byte].decode()] = (
                    module,
                    content[name.start_byte : name.end_byte].decode(),
                )
    return found


def _exported(name, file):
    """``(file, name)`` for a name an export statement declares (``export
    const a``, ``export const {a} = b``, ``export function a``): how a
    module importing it with ``as`` names it."""
    node = name
    while node is not None and node.type not in (
        "export_statement",
        "statement_block",
        "program",
    ):
        node = node.parent
    if node is None or node.type != "export_statement":
        return ()
    text = (
        name.text.decode()
        if name.type
        in (
            "identifier",
            "shorthand_property_identifier_pattern",
        )
        else None
    )
    return ((file, text),) if text else ()


_TOOLKIT = "@reduxjs/toolkit"
_THUNK_STATES = ("pending", "fulfilled", "rejected")


class Toolkit:
    """Redux Toolkit's generated actions. ``createSlice({name: N, reducers:
    {K: f}})`` handles the type ``N/K`` in ``f`` and makes an action creator
    for it (``slice.actions.K``, often destructured), ``createAction(T)``
    one of type ``T``, and ``createAsyncThunk(P, ...)`` a thunk dispatching
    ``P/pending`` then ``P/fulfilled`` or ``P/rejected`` (its ``.pending``,
    ``.fulfilled`` and ``.rejected`` creators). A call of a creator (or a
    thunk) publishes its types; a slice's case reducer, and a
    ``builder.addCase(creator, ...)`` (or ``{[creator]: f}``) of a slice's
    ``extraReducers`` or of ``createReducer``, consumes them."""

    def __init__(self, resolve):
        # resolve(file, specifier): the repository file a module names.
        self.resolve = resolve
        self.slices = {}  # slice symbol -> name
        self.creators = {}  # creator symbol -> type
        self.thunks = {}  # thunk symbol -> type prefix
        self.pending = []  # (binding symbols, slice symbols, key)
        # Names bound to a Toolkit function, or to a createSlice that
        # buildCreateSlice() builds (an app's createAppSlice).
        self.aliases = {}

    def _call(self, node, file, indexed):
        """The Redux Toolkit function a call's callee resolves to, through
        names an app binds to one."""
        callee = _named(node.child_by_field_name("function") or node)
        if callee is None:
            return None
        symbols = _at(indexed.symbols, file, callee)
        call = _library_call(symbols)
        if call is not None and call[0] == _TOOLKIT:
            return call[1]
        for symbol in symbols:
            if symbol in self.aliases:
                return self.aliases[symbol]
        return None

    def read_aliases(self, file, tree, content, indexed):
        """Record names a file binds to a Toolkit function: ``const
        createAppSlice = buildCreateSlice({...})``, ``const make =
        createSlice``. Run on every file before ``read``."""
        for node in _walk(tree.root_node):
            if node.type != "variable_declarator":
                continue
            name = node.child_by_field_name("name")
            value = node.child_by_field_name("value")
            if name is None or value is None or name.type != "identifier":
                continue
            if value.type == "call_expression":
                if self._call(value, file, indexed) != "buildCreateSlice":
                    continue
                target = "createSlice"
            elif value.type == "identifier":
                call = _library_call(_at(indexed.symbols, file, value))
                if call is None or call[0] != _TOOLKIT:
                    continue
                target = call[1]
            else:
                continue
            for symbol in (*_at(indexed.defined, file, name), *_exported(name, file)):
                self.aliases[symbol] = target

    @staticmethod
    def _declared(node, file, indexed):
        parent = node.parent
        while parent is not None and parent.type in (
            "parenthesized_expression",
            "as_expression",
            "satisfies_expression",
        ):
            parent = parent.parent
        if parent is None or parent.type != "variable_declarator":
            return set()
        name = parent.child_by_field_name("name")
        if name is None:
            return set()
        return {*_at(indexed.defined, file, name), *_exported(name, file)}

    def read(self, file, tree, content, indexed, language):
        """Record one file's slices, creators and thunks."""
        folder = Folder(language, tree.root_node, content)

        def text(node):
            value = folder.evaluate(node) if node is not None else None
            if isinstance(value, str) and value and PLACEHOLDER not in value:
                return value
            return None

        for node in _walk(tree.root_node):
            if node.type == "call_expression":
                call = self._call(node, file, indexed)
                arguments = node.child_by_field_name("arguments")
                first = (
                    next(iter(arguments.named_children), None) if arguments else None
                )
                if call is None or first is None:
                    continue
                declared = self._declared(node, file, indexed)
                if call == "createSlice" and first.type == "object":
                    name = text(_option(first, content, b"name"))
                    if name is not None:
                        for symbol in declared:
                            self.slices[symbol] = name
                elif call == "createAction":
                    kind = text(first)
                    for symbol in declared if kind else ():
                        self.creators[symbol] = kind
                elif call == "createAsyncThunk":
                    kind = text(first)
                    for symbol in declared if kind else ():
                        self.thunks[symbol] = kind
            elif node.type == "variable_declarator":
                # const {added, removed: drop} = slice.actions
                pattern = node.child_by_field_name("name")
                value = node.child_by_field_name("value")
                if (
                    pattern is None
                    or pattern.type != "object_pattern"
                    or value is None
                    or value.type != "member_expression"
                    or _member_name(value, content) != b"actions"
                ):
                    continue
                owner = value.child_by_field_name("object")
                if owner is None or owner.type != "identifier":
                    continue
                slices = set(
                    self._known(
                        owner, file, indexed, _named_imports(tree.root_node, content)
                    )
                )
                for child in pattern.named_children:
                    if child.type == "shorthand_property_identifier_pattern":
                        key, binding = content[child.start_byte : child.end_byte], child
                    elif child.type == "pair_pattern":
                        key = _key(child, content)
                        binding = child.child_by_field_name("value")
                    else:
                        continue
                    if key is None or binding is None:
                        continue
                    self.pending.append(
                        (
                            {
                                *_at(indexed.defined, file, binding),
                                *_exported(binding, file),
                            },
                            slices,
                            key.decode(),
                        )
                    )

    def finish(self):
        for bindings, slices, key in self.pending:
            for symbol in slices:
                if symbol in self.slices:
                    for binding in bindings:
                        self.creators[binding] = f"{self.slices[symbol]}/{key}"
        return bool(self.slices or self.creators or self.thunks)

    def _known(self, node, file, indexed, imported):
        """The symbols a name resolves to, and ``(file, name)`` of the
        export it imports (scip-typescript gives a destructured export,
        and its imports, only local symbols)."""
        found = list(_at(indexed.symbols, file, node))
        text = node.text.decode()
        module, exported = imported.get(text, (None, None))
        target = self.resolve(file, module) if module else None
        found.append((target, exported) if target else (file, text))
        return found

    def types(self, node, file, indexed, content, imported=None):
        """The action types a creator expression makes: a creator's, a
        thunk's three, ``slice.actions.K``'s, ``thunk.fulfilled``'s."""
        if imported is None:
            imported = {}
        while node is not None and node.type == "parenthesized_expression":
            node = next(iter(node.named_children), None)
        if node is None:
            return ()
        if node.type == "identifier":
            for symbol in self._known(node, file, indexed, imported):
                if symbol in self.creators:
                    return (self.creators[symbol],)
                if symbol in self.thunks:
                    return tuple(f"{self.thunks[symbol]}/{s}" for s in _THUNK_STATES)
            return ()
        if node.type != "member_expression":
            return ()
        prop = _member_name(node, content)
        owner = node.child_by_field_name("object")
        if prop == b"type":
            return self.types(owner, file, indexed, content, imported)
        if owner is not None and owner.type == "identifier":
            for symbol in self._known(owner, file, indexed, imported):
                if symbol in self.thunks and prop.decode() in _THUNK_STATES:
                    return (f"{self.thunks[symbol]}/{prop.decode()}",)
        if (
            owner is not None
            and owner.type == "member_expression"
            and _member_name(owner, content) == b"actions"
        ):
            target = owner.child_by_field_name("object")
            if target is None or target.type != "identifier":
                return ()
            for symbol in self._known(target, file, indexed, imported):
                if symbol in self.slices:
                    return (f"{self.slices[symbol]}/{prop.decode()}",)
        # A creator reached as a member (an imported namespace's export).
        for symbol in _at(indexed.symbols, file, node.child_by_field_name("property")):
            if symbol in self.creators:
                return (self.creators[symbol],)
            if symbol in self.thunks:
                return tuple(f"{self.thunks[symbol]}/{s}" for s in _THUNK_STATES)
        return ()

    def endpoints(
        self, file, tree, content, indexed, repository_id, definitions, language
    ):
        """(MessageEndpoints, MessageUnreads) of one file's creator calls
        and Redux Toolkit case reducers."""
        from deepthought.analysis.tools.service_contracts.brokers.messaging import (
            _Sites,
        )

        sites = _Sites(tree, content, repository_id, file, definitions)
        folder = Folder(language, tree.root_node, content)
        imported = _named_imports(tree.root_node, content)
        for node in _walk(tree.root_node):
            if node.type != "call_expression":
                continue
            callee = node.child_by_field_name("function")
            for kind in self.types(callee, file, indexed, content, imported):
                sites.add(node, "publish", BROKER, kind, CLIENT)
            call = self._call(node, file, indexed)
            arguments = node.child_by_field_name("arguments")
            first = next(iter(arguments.named_children), None) if arguments else None
            if call == "createAsyncThunk" and first is not None:
                # The payload creator's result (or failure) is what the
                # thunk's fulfilled (rejected) action carries.
                value = folder.evaluate(first)
                creator = arguments.named_children[1:2]
                if isinstance(value, str) and value and PLACEHOLDER not in value:
                    # A failure anywhere in it rejects; only what reaches
                    # its returns is the fulfilled payload.
                    sites.add(
                        node,
                        "publish",
                        BROKER,
                        f"{value}/fulfilled",
                        CLIENT,
                        value_lines=_returned_lines(creator[0], content)
                        if creator
                        else (),
                        scope=()
                        if creator and creator[0].type in _FUNCTIONS
                        else _lines(creator[0])
                        if creator
                        else (),
                    )
                    sites.add(
                        node,
                        "publish",
                        BROKER,
                        f"{value}/rejected",
                        CLIENT,
                        scope=_lines(creator[0]) if creator else (),
                    )
            if first is None or call not in ("createSlice", "createReducer"):
                continue
            if call == "createSlice" and first.type == "object":
                value = folder.evaluate(_option(first, content, b"name") or first)
                reducers = _option(first, content, b"reducers")
                if isinstance(value, str) and PLACEHOLDER not in value and reducers:
                    for key, handler in _entries(reducers, content):
                        sites.add(
                            handler,
                            "consume",
                            BROKER,
                            f"{value}/{key}",
                            CLIENT,
                            scope=_lines(handler),
                        )
                extra = _option(first, content, b"extraReducers")
            else:
                extra = node
            for case, creator in _cases(extra, content):
                for kind in self.types(creator, file, indexed, content, imported):
                    sites.add(case, "consume", BROKER, kind, CLIENT, scope=_lines(case))
        return sites.endpoints, sites.unread


def _member_name(node, content):
    prop = node.child_by_field_name("property")
    return content[prop.start_byte : prop.end_byte] if prop is not None else b""


def _option(obj, content, name):
    """The value of an object literal's property ``name``."""
    for child in obj.named_children:
        if child.type == "pair" and _key(child, content) == name:
            return child.child_by_field_name("value")
        if child.type == "method_definition":
            key = child.child_by_field_name("name")
            if key is not None and content[key.start_byte : key.end_byte] == name:
                return child
        if (
            child.type == "shorthand_property_identifier"
            and content[child.start_byte : child.end_byte] == name
        ):
            return child
    return None


def _entries(obj, content):
    """(key, handler node) of an object of case reducers."""
    if obj is None or obj.type != "object":
        return
    for child in obj.named_children:
        if child.type == "pair":
            key = _key(child, content)
            value = child.child_by_field_name("value")
            if key is not None and value is not None:
                yield key.decode(), value
        elif child.type == "method_definition":
            key = child.child_by_field_name("name")
            if key is not None:
                yield content[key.start_byte : key.end_byte].decode(), child
        elif child.type == "shorthand_property_identifier":
            yield content[child.start_byte : child.end_byte].decode(), child


def _cases(node, content):
    """(case node, creator expression) of ``builder.addCase(creator, f)``
    calls under ``node``, and computed keys of an object form
    (``{[creator.type]: f}``)."""
    if node is None:
        return
    for child in _walk(node):
        if child.type == "call_expression":
            callee = child.child_by_field_name("function")
            if (
                callee is not None
                and callee.type == "member_expression"
                and _member_name(callee, content) == b"addCase"
            ):
                arguments = child.child_by_field_name("arguments")
                first = (
                    next(iter(arguments.named_children), None) if arguments else None
                )
                if first is not None:
                    yield child, first
        elif child.type == "pair" and child.parent is not None:
            key = child.child_by_field_name("key")
            if key is not None and key.type == "computed_property_name":
                inner = next(iter(key.named_children), None)
                if inner is not None:
                    yield child, inner
