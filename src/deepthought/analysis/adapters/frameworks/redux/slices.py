"""Redux store slices: the reducer that writes a slice of the state, and the
selectors that read it.

A Redux store's state is a tree its reducers build: ``combineReducers({a:
f, b: combineReducers({c: g})})`` gives ``f`` the slice ``a`` and ``g`` the
slice ``b.c``. A reducers map (an object literal of reducers, the
``ReducersMapObject`` Redux combines) nests the same way, so a map merged
into the store at run time still names its keys. Values are followed by
the declaration scip-typescript resolves them to, an anonymous default
export by its module; a map or combined reducer that no other one holds is
a root of the state.

A selector is a function the store's read API is given: the first argument
of a call scip-typescript resolves to react-redux's ``useSelector`` or
``connect``, or reselect's (Redux Toolkit's) ``createSelector`` inputs; in
TypeScript also every function whose first parameter has the type one of
those functions annotates its state with (``(state: GlobalState)``). A
property chain on a selector's state parameter (``state.b.c.items``) reads
the longest slice its path starts with.

Broker ``redux-state``: the reducer publishes its slice, a reader consumes
it; the destination is the slice path, prefixed with the directory of the
package (nearest ``package.json``) the code is in, since each package
builds its own store.
"""

from deepthought.analysis.tools.service_contracts.jobs.python_jobs import _walk
from deepthought.analysis.adapters.frameworks.redux.actions import (
    _FUNCTIONS,
    _at,
    _cases,
    _default_imports,
    _entries,
    _exported,
    _key,
    _library_call,
    _named,
    _named_imports,
    _option,
)

BROKER = "redux-state"
CLIENT = "redux"
_COMBINE = frozenset({"combineReducers"})
_STORE = frozenset({"createStore", "legacy_createStore", "configureStore"})
_SELECTOR_CALLS = {
    ("react-redux", "useSelector"): "first",
    ("react-redux", "connect"): "first",
    ("reselect", "createSelector"): "inputs",
    ("@reduxjs/toolkit", "createSelector"): "inputs",
}
_REDUX = frozenset({"redux", "@reduxjs/toolkit"})
_REDUCER_OF = "reducer of"
_WRAPPERS = frozenset(
    {"parenthesized_expression", "as_expression", "satisfies_expression"}
)


class Facts:
    """What every file of a Redux package says about its store: combined
    reducers and reducers maps with their entries, the reducers given to a
    store, selector functions and the state types they annotate."""

    def __init__(self):
        # identity -> {key: [identities]}; identities of one node share
        # the node's own (file, byte).
        self.maps = {}
        self.aliases = {}
        self.held = set()
        self.stores = set()
        self.selectors = set()
        self.state_types = set()
        self.annotated = []
        self.plain = set()
        self.calls = []
        # Names an app binds to a Redux Toolkit function (Toolkit.aliases).
        self.toolkit_aliases = {}
        # Redux Toolkit: identities of a createSlice call -> the call, and
        # names bound to a slice's reducer -> (_REDUCER_OF, slice symbol).
        self.slice_of = {}
        self.reducer_alias = {}
        self.hooks = set()
        self.paths = {}

    def bound(self, node, file, indexed):
        """The identities a node is bound to: itself, the name a
        declaration gives it, the default export, or the function that
        returns it."""
        found = {(file, node.start_byte)}
        while node.parent is not None and node.parent.type in _WRAPPERS:
            node = node.parent
        parent = node.parent
        if parent is None:
            return found
        if parent.type == "variable_declarator":
            name = parent.child_by_field_name("name")
            if name is not None:
                found.update(_at(indexed.defined, file, name))
                found.update(_exported(name, file))
        elif parent.type == "export_statement" and any(
            c.type == "default" for c in parent.children
        ):
            found.add((file, "default"))
        elif node.type in _FUNCTIONS:
            pass
        elif parent.type in ("return_statement", "arrow_function"):
            function = parent
            while function is not None and function.type not in _FUNCTIONS:
                function = function.parent
            if function is not None:
                found |= self.bound(function, file, indexed)
        if node.type in _FUNCTIONS:
            name = node.child_by_field_name("name")
            if name is not None:
                found.update(_at(indexed.defined, file, name))
                found.update(_exported(name, file))
        return found

    def read(self, file, tree, content, indexed, resolve):
        """Record one file's facts; ``resolve(file, specifier)`` is the
        repository file a module specifier names."""
        cache = {}

        def imports():
            if "imports" not in cache:
                cache["imports"] = _default_imports(tree.root_node, content)
            return cache["imports"]

        def identities(node):
            while node is not None and node.type in _WRAPPERS:
                node = next(iter(node.named_children), None)
            if node is None:
                return set()
            if node.type == "shorthand_property_identifier" or node.type in (
                "identifier",
                "member_expression",
            ):
                named = _named(node) or node
                found = {
                    s
                    for s in _at(indexed.symbols, file, named)
                    if not s.startswith("local ")
                }
                target = (
                    node.child_by_field_name("object")
                    if node.type == "member_expression"
                    else None
                )
                if (
                    target is not None
                    and target.type == "identifier"
                    and content[named.start_byte : named.end_byte] == b"reducer"
                ):
                    # slice.reducer of a Redux Toolkit slice.
                    found = {
                        (_REDUCER_OF, s)
                        for s in _at(indexed.symbols, file, target)
                        if not s.startswith("local ")
                    }
                text = content[named.start_byte : named.end_byte].decode()
                specifier = imports().get(text) if named is node else None
                target = resolve(file, specifier) if specifier else None
                if target is not None:
                    # A default import names the module's default export
                    # (SCIP may resolve it to the type of the exported
                    # value instead, such as a library's Slice#reducer).
                    found.add((target, "default"))
                if not found:
                    # SCIP gives an import renamed with `as` a local
                    # symbol: the module's export of that name.
                    if "named" not in cache:
                        cache["named"] = _named_imports(tree.root_node, content)
                    module, exported = cache["named"].get(text, (None, None))
                    target = resolve(file, module) if module else None
                    if target is not None:
                        found.add((target, exported))
                return found
            if node.type in ("object", "call_expression", *_FUNCTIONS):
                return {(file, node.start_byte)}
            return set()

        def entries(obj):
            found = {}
            for child in obj.named_children:
                if child.type == "shorthand_property_identifier":
                    key, value = content[child.start_byte : child.end_byte], child
                elif child.type == "pair":
                    key, value = (
                        _key(child, content),
                        child.child_by_field_name("value"),
                    )
                else:
                    continue
                if key is None or value is None:
                    continue
                found[key.decode()] = identities(value)
            return found

        def add_map(node, obj, plain=False):
            mapped = entries(obj)
            if not mapped:
                return
            own = (file, node.start_byte)
            self.maps[own] = mapped
            if plain:
                self.plain.add(own)
            for identity in self.bound(node, file, indexed):
                self.aliases.setdefault(identity, set()).add(own)
            for values in mapped.values():
                self.held.update(values)

        for node in _walk(tree.root_node):
            if node.type == "call_expression":
                callee = _named(node.child_by_field_name("function") or node)
                arguments = node.child_by_field_name("arguments")
                if callee is None or arguments is None:
                    continue
                call = _library_call(_at(indexed.symbols, file, callee))
                if call is None and callee.type == "identifier":
                    # A library without type declarations: SCIP resolves
                    # nothing, its import names the function.
                    if "named" not in cache:
                        cache["named"] = _named_imports(tree.root_node, content)
                    call = cache["named"].get(
                        content[callee.start_byte : callee.end_byte].decode()
                    )
                for symbol in _at(indexed.symbols, file, callee):
                    if symbol in self.toolkit_aliases:
                        call = ("@reduxjs/toolkit", self.toolkit_aliases[symbol])
                args = list(arguments.named_children)
                if call is None or (
                    call[0] not in _REDUX and call not in _SELECTOR_CALLS
                ):
                    # Maybe a call of a selector hook's alias, known once
                    # every file is read.
                    if args and args[0].type in ("identifier", *_FUNCTIONS):
                        callees = frozenset(_at(indexed.symbols, file, callee))
                        if callees:
                            self.calls.append((callees, identities(args[0])))
                    continue
                package, name = call
                if call == ("@reduxjs/toolkit", "createSlice"):
                    for identity in self.bound(node, file, indexed):
                        self.slice_of[identity] = (file, node.start_byte)
                if package in _REDUX and name in _COMBINE and args:
                    if args[0].type == "object":
                        add_map(node, args[0])
                elif package in _REDUX and name in _STORE and args:
                    first = args[0]
                    if name == "configureStore":
                        first = next(
                            (
                                c.child_by_field_name("value")
                                for c in (
                                    first.named_children
                                    if first.type == "object"
                                    else ()
                                )
                                if c.type == "pair" and _key(c, content) == b"reducer"
                            ),
                            None,
                        )
                        if first is not None and first.type == "object":
                            add_map(first, first)
                    self.stores |= identities(first)
                elif (package, name) in _SELECTOR_CALLS and args:
                    given = (
                        args[:1]
                        if _SELECTOR_CALLS[(package, name)] == "first"
                        else args[:-1]
                    )
                    for arg in given:
                        self.selectors |= identities(arg)
            elif node.type == "export_statement" and any(
                c.type == "default" for c in node.children
            ):
                # export default name (or slice.reducer): the module's
                # default export is that value.
                value = node.child_by_field_name("value")
                while value is not None and value.type in _WRAPPERS:
                    value = next(iter(value.named_children), None)
                if value is not None and value.type in (
                    "identifier",
                    "member_expression",
                ):
                    held = identities(value) - {(file, "default")}
                    if held:
                        self.reducer_alias[(file, "default")] = held
            elif node.type == "variable_declarator" and (
                (node.child_by_field_name("name") or node).type == "object_pattern"
            ):
                # const {reducer} = slice: the slice's reducer.
                pattern = node.child_by_field_name("name")
                value = node.child_by_field_name("value")
                if value is not None and value.type == "identifier":
                    held = {
                        (_REDUCER_OF, s)
                        for s in _at(indexed.symbols, file, value)
                        if not s.startswith("local ")
                    }
                    for child in pattern.named_children if held else ():
                        binding = None
                        if child.type == "shorthand_property_identifier_pattern":
                            if content[child.start_byte : child.end_byte] == b"reducer":
                                binding = child
                        elif (
                            child.type == "pair_pattern"
                            and _key(child, content) == b"reducer"
                        ):
                            binding = child.child_by_field_name("value")
                        if binding is not None:
                            for symbol in (
                                *_at(indexed.defined, file, binding),
                                *_exported(binding, file),
                            ):
                                self.reducer_alias[symbol] = held
            elif node.type == "variable_declarator":
                # const useAppSelector: TypedUseSelectorHook<S> = useSelector,
                # or = useSelector.withTypes<S>(): an alias of the hook.
                value = node.child_by_field_name("value")
                while value is not None and value.type in _WRAPPERS:
                    value = next(iter(value.named_children), None)
                if value is not None and value.type == "call_expression":
                    value = value.child_by_field_name("function")
                    if value is not None and value.type == "member_expression":
                        value = value.child_by_field_name("object")
                named = _named(value) if value is not None else None
                if named is not None:
                    hook = _library_call(_at(indexed.symbols, file, named))
                    if hook is None and named.type == "identifier":
                        if "named" not in cache:
                            cache["named"] = _named_imports(tree.root_node, content)
                        hook = cache["named"].get(
                            content[named.start_byte : named.end_byte].decode()
                        )
                    if _SELECTOR_CALLS.get(hook) == "first":
                        name = node.child_by_field_name("name")
                        if name is not None:
                            self.hooks.update(_at(indexed.defined, file, name))
            if node.type == "object" and _reducers_map(node):
                # A reducers map bound to a name or exported: nested maps
                # and combined reducers are linked once all files are read.
                parent = node.parent
                while parent is not None and parent.type in _WRAPPERS:
                    parent = parent.parent
                if parent is not None and parent.type in (
                    "variable_declarator",
                    "export_statement",
                ):
                    add_map(node, node, plain=True)
            if node.type in _FUNCTIONS:
                annotation = _state_type(node)
                if annotation is not None:
                    self.annotated.append(
                        (
                            self.bound(node, file, indexed),
                            set(_at(indexed.symbols, file, annotation)),
                        )
                    )

    def finish(self):
        """Slice paths of every reducer identity: {identity: {(root, path)}}
        where root is the identity of the map or combined reducer no other
        holds; and the state types selectors annotate."""
        for callees, given in self.calls:
            if callees & self.hooks:
                self.selectors |= given
        for identities, types in self.annotated:
            if identities & self.selectors:
                self.state_types |= types
        paths = {}

        def resolve(identity):
            found = self.aliases.get(identity, set())
            return found | ({identity} if identity in self.maps else set())

        # A plain object is a reducers map only when it holds a combined
        # reducer (or a map holding one): most objects of names are not.
        kept = set(self.maps) - self.plain
        while True:
            more = {
                own
                for own in self.plain - kept
                if any(
                    resolve(v) & kept
                    for values in self.maps[own].values()
                    for v in values
                )
            }
            if not more:
                break
            kept |= more
        for own in set(self.maps) - kept:
            del self.maps[own]

        self.aliases = {
            k: {a for a in v if a in self.maps} for k, v in self.aliases.items()
        }

        def reducers(values):
            """Values with a slice's reducer read as the createSlice call."""
            for value in values:
                for held in self.reducer_alias.get(value, (value,)):
                    if isinstance(held, tuple) and held[0] == _REDUCER_OF:
                        if held[1] in self.slice_of:
                            yield self.slice_of[held[1]]
                    else:
                        yield held

        def visit(own, root, prefix, seen):
            for key, values in self.maps[own].items():
                path = (*prefix, key)
                for value in reducers(values):
                    nested = resolve(value)
                    if nested:
                        for inner in nested - seen:
                            visit(inner, root, path, seen | {inner})
                    else:
                        paths.setdefault(value, set()).add((root, ".".join(path)))

        held = set()
        for identity in self.held:
            held |= resolve(identity)
        for own in self.maps:
            if own not in held:
                visit(own, own, (), {own})
        self.paths = paths
        return paths


def _reducers_map(node):
    """An object literal whose every entry names a value (``{a, b: f}``):
    what a reducers map looks like before its values are known."""
    children = [c for c in node.named_children if c.type != "comment"]
    if not children:
        return False
    for child in children:
        if child.type == "shorthand_property_identifier":
            continue
        if child.type != "pair":
            return False
        value = child.child_by_field_name("value")
        if value is None or value.type not in ("identifier", "member_expression"):
            return False
    return True


def _state_type(function):
    """The type name annotating a function's first parameter."""
    parameters = function.child_by_field_name("parameters")
    if parameters is None:
        return None
    first = next(iter(parameters.named_children), None)
    if first is None:
        return None
    annotation = first.child_by_field_name("type")
    if annotation is None:
        return None
    for node in _walk(annotation):
        if node.type == "type_identifier":
            return node
    return None


def package_of(root, file, cache):
    """The directory of the package.json nearest above ``file``."""
    from pathlib import Path, PurePosixPath

    for directory in PurePosixPath(file).parents:
        key = directory.as_posix()
        if key not in cache:
            cache[key] = (Path(root) / key / "package.json").is_file()
        if cache[key]:
            return key
    return "."


def _chains(function, content):
    """(node, path) of the maximal property chains on a function's first
    parameter (``state.a.b`` -> ``("a", "b")``)."""
    parameters = function.child_by_field_name("parameters")
    first = next(iter(parameters.named_children), None) if parameters else None
    if first is None and function.type == "arrow_function":
        first = function.child_by_field_name("parameter")
    if first is not None and first.type in ("required_parameter", "optional_parameter"):
        first = first.child_by_field_name("pattern")
    if first is None or first.type != "identifier":
        return
    name = content[first.start_byte : first.end_byte]
    body = function.child_by_field_name("body")
    for node in _walk(body) if body is not None else ():
        if (
            node.type != "identifier"
            or content[node.start_byte : node.end_byte] != name
        ):
            continue
        path, top = [], node
        while (
            top.parent is not None
            and top.parent.type == "member_expression"
            and top.parent.child_by_field_name("object") == top
        ):
            top = top.parent
            prop = top.child_by_field_name("property")
            path.append(content[prop.start_byte : prop.end_byte].decode())
        if path:
            yield top, tuple(path)


def endpoints(file, tree, content, indexed, repository_id, definitions, facts, package):
    """(MessageEndpoints, MessageUnreads) of one file's reducers writing a
    slice and selectors reading one; ``package`` is the file's package
    directory, ``facts`` a finished ``Facts``."""
    from deepthought.analysis.tools.service_contracts.brokers.messaging import _Sites

    sites = _Sites(tree, content, repository_id, file, definitions)
    slices = {path for found in facts.paths.values() for _, path in found}
    for node in _walk(tree.root_node):
        if node.type in _FUNCTIONS or node.type == "variable_declarator":
            target = (
                node.child_by_field_name("value")
                if node.type == "variable_declarator"
                else node
            )
            if target is None:
                continue
            identities = facts.bound(target, file, indexed)
            # A function a declaration holds publishes as the function.
            for identity in (
                identities if target is node or target.type not in _FUNCTIONS else ()
            ):
                found = sorted(facts.paths.get(identity, ()))
                writes = list(_writes(target, content)) if found else []
                for _, path in found:
                    sites.add(node, "publish", BROKER, f"{package}:{path}", CLIENT)
                    # Each case writes the fields it assigns, or the whole
                    # slice where it returns a new one.
                    for write, field in writes:
                        sites.add(
                            write,
                            "publish",
                            BROKER,
                            f"{package}:{path}" + (f".{field}" if field else ""),
                            CLIENT,
                        )
            if node.type not in _FUNCTIONS:
                continue
            annotation = _state_type(node)
            selector = bool(identities & facts.selectors) or (
                annotation is not None
                and bool(
                    facts.state_types.intersection(
                        _at(indexed.symbols, file, annotation)
                    )
                )
            )
            if not selector:
                continue
            for chain, path in _chains(node, content):
                for size in range(len(path), 0, -1):
                    read = ".".join(path[:size])
                    if read in slices:
                        if (
                            size < len(path)
                            and ".".join(path[: size + 1]) not in slices
                        ):
                            # A field of the slice: what writes that field.
                            read += "." + path[size]
                        sites.add(chain, "consume", BROKER, f"{package}:{read}", CLIENT)
                        break
    return sites.endpoints, sites.unread


# Array, Map and Set methods that change the object they are called on.
_MUTATORS = frozenset(
    {
        b"push",
        b"pop",
        b"shift",
        b"unshift",
        b"splice",
        b"sort",
        b"reverse",
        b"fill",
        b"copyWithin",
        b"set",
        b"delete",
        b"clear",
        b"add",
    }
)


def _handlers(target, content):
    """The functions of a reducer that compute the next state from the
    state they are given first: the reducer itself, or a Toolkit slice's
    case reducers (its ``reducers`` map, ``addCase``/``addMatcher``/
    ``addDefaultCase`` callbacks and computed ``[creator.type]`` keys)."""
    if target.type in _FUNCTIONS:
        yield target
        return
    if target.type != "call_expression":
        return
    arguments = target.child_by_field_name("arguments")
    first = next(iter(arguments.named_children), None) if arguments else None
    if first is not None and first.type == "object":
        for _, handler in _entries(_option(first, content, b"reducers"), content):
            if handler.type in _FUNCTIONS:
                yield handler
    for case, _ in _cases(target, content):
        if case.type == "pair":
            handler = case.child_by_field_name("value")
        else:
            arguments = case.child_by_field_name("arguments")
            handler = arguments.named_children[-1] if arguments.named_children else None
        if handler is not None and handler.type in _FUNCTIONS:
            yield handler
    for node in _walk(target):
        if node.type != "call_expression":
            continue
        callee = node.child_by_field_name("function")
        if callee is None or callee.type != "member_expression":
            continue
        name = callee.child_by_field_name("property")
        if name is None or content[name.start_byte : name.end_byte] not in (
            b"addMatcher",
            b"addDefaultCase",
        ):
            continue
        arguments = node.child_by_field_name("arguments")
        handler = arguments.named_children[-1] if arguments.named_children else None
        if handler is not None and handler.type in _FUNCTIONS:
            yield handler


def _root(node, name, content):
    """The first property of a member chain on the identifier ``name``
    (``state.items[0].done`` -> ``items``); "" for ``name`` itself, None
    for anything else."""
    first = None
    while node.type in ("member_expression", "subscript_expression"):
        if node.type == "member_expression":
            prop = node.child_by_field_name("property")
            first = content[prop.start_byte : prop.end_byte].decode()
        else:
            first = None
        node = node.child_by_field_name("object")
    if node.type != "identifier" or content[node.start_byte : node.end_byte] != name:
        return None
    return first or ""


def _returned(value, name, content):
    """The fields a returned next state sets: the keys an object spreading
    the given state lists beside it, () for the state itself, None for a
    new state as a whole."""
    while value is not None and value.type in (
        "parenthesized_expression",
        "as_expression",
        "satisfies_expression",
    ):
        value = value.named_children[0] if value.named_children else None
    if value is None:
        return None
    if (
        value.type == "identifier"
        and content[value.start_byte : value.end_byte] == name
    ):
        return ()
    if value.type != "object":
        return None
    spread, keys = False, []
    for child in value.named_children:
        if child.type == "spread_element":
            inner = child.named_children[0] if child.named_children else None
            spread = spread or (inner is not None and _root(inner, name, content) == "")
        elif child.type == "pair":
            key = _key(child, content)
            if key is None:
                return None
            keys.append(key.decode())
        elif child.type == "shorthand_property_identifier":
            keys.append(content[child.start_byte : child.end_byte].decode())
        elif child.type == "method_definition":
            key = child.child_by_field_name("name")
            keys.append(content[key.start_byte : key.end_byte].decode())
    return tuple(keys) if spread else None


def _writes(target, content):
    """(node, field) of what a reducer's handlers change in the state they
    are given: a field they assign, delete, update or mutate in place
    (``state.items.push(x)``), the fields a returned object sets beside a
    spread of the state, and "" (the whole slice) for any other new state
    they return."""
    for handler in _handlers(target, content):
        parameters = handler.child_by_field_name("parameters")
        first = next(iter(parameters.named_children), None) if parameters else None
        if first is None and handler.type == "arrow_function":
            first = handler.child_by_field_name("parameter")
        if first is not None and first.type in (
            "required_parameter",
            "optional_parameter",
        ):
            first = first.child_by_field_name("pattern")
        if first is not None and first.type == "assignment_pattern":
            first = first.child_by_field_name("left")
        if first is not None and first.type != "identifier":
            continue
        # A case that takes no state computes a new one from nothing.
        name = content[first.start_byte : first.end_byte] if first else None
        body = handler.child_by_field_name("body")
        if body is None:
            continue
        if body.type != "statement_block":
            # An expression body is the next state.
            fields = _returned(body, name, content)
            for field in fields if fields is not None else ("",):
                yield body, field
            continue
        for node in _walk(body):
            written = None
            if node.type in (
                "assignment_expression",
                "augmented_assignment_expression",
            ):
                written = node.child_by_field_name("left")
            elif node.type == "update_expression":
                written = node.child_by_field_name("argument")
            elif (
                node.type == "unary_expression"
                and content[node.start_byte : node.start_byte + 6] == b"delete"
            ):
                written = node.child_by_field_name("argument")
            elif node.type == "call_expression":
                callee = node.child_by_field_name("function")
                if callee is not None and callee.type == "member_expression":
                    prop = callee.child_by_field_name("property")
                    if content[prop.start_byte : prop.end_byte] in _MUTATORS:
                        written = callee.child_by_field_name("object")
            elif node.type == "return_statement" and _owner(node) == handler:
                value = next(iter(node.named_children), None)
                if value is None:
                    continue
                fields = _returned(value, name, content)
                for field in fields if fields is not None else ("",):
                    yield node, field
                continue
            if written is None:
                continue
            field = _root(written, name, content)
            if field:
                yield node, field


def _owner(node):
    """The innermost function around ``node``."""
    node = node.parent
    while node is not None and node.type not in _FUNCTIONS:
        node = node.parent
    return node


def scoped(endpoints, facts):
    """``endpoints`` with what the field-level slice sites imply: a case
    that handles an action (a consume site with a scope) but writes no
    field the reader saw writes its reducer's whole slice there; a site
    writing a whole slice writes each field and nested slice of it the
    other sites name, and one writing a field writes the slices it is in."""
    from collections import defaultdict
    from dataclasses import replace

    from deepthought.analysis.tools.tree_sitter.syntax import identifier

    slices = {path for found in facts.paths.values() for _, path in found}

    def whole(destination):
        return destination.rpartition(":")[2] in slices

    publishes = defaultdict(list)
    for e in endpoints:
        if e.broker == BROKER and e.role == "publish":
            publishes[(e.file, e.declaration_id)].append((e.line, e.destination))
    added = []
    for e in endpoints:
        if e.broker != "redux" or e.role != "consume" or not e.scope:
            continue
        own = publishes.get((e.file, e.declaration_id), ())
        first, last = e.scope
        if not own or any(first <= line <= last for line, _ in own):
            continue
        for destination in sorted({d for _, d in own if whole(d)}):
            added.append(
                replace(
                    e,
                    id=identifier(e.id, e.file, destination, "MessageEndpoint", 0),
                    line=first,
                    role="publish",
                    broker=BROKER,
                    destination=destination,
                    scope=(),
                )
            )
    mine = [e for e in endpoints if e.broker == BROKER] + added
    under = defaultdict(set)
    for destination in {e.destination for e in mine}:
        package, _, path = destination.rpartition(":")
        parts = path.split(".")
        for size in range(1, len(parts)):
            prefix = ".".join(parts[:size])
            if prefix in slices:
                under[f"{package}:{prefix}"].add(destination)
    # A whole-slice write reaches the readers of each of its fields, and a
    # field write the readers of the whole slices it is in. Readers are
    # never copied, so the sites stay linear in the code (a large app reads
    # whole slices in thousands of places).
    for e in mine:
        if e.role != "publish":
            continue
        if whole(e.destination):
            targets = sorted(under.get(e.destination, ()))
        else:
            package, _, path = e.destination.rpartition(":")
            parts = path.split(".")
            targets = [
                f"{package}:{'.'.join(parts[:size])}"
                for size in range(1, len(parts))
                if ".".join(parts[:size]) in slices
            ]
        for destination in targets:
            added.append(
                replace(
                    e,
                    id=identifier(e.id, e.file, destination, "MessageEndpoint", 1),
                    destination=destination,
                )
            )
    return endpoints + added
