"""Collections of document databases that code opens, reads and writes.

One model for every language and driver. A type system resolves each call
to a driver's method (Go: go/types through ``go_facts``; Python: the
scip-python index), giving a ``StoreCall``: the store, the driver type and
method, and, for a call that opens a collection, its constant name. The
drivers' documented API (``ADAPTERS``) says what each method does: opens a
collection by name (MongoDB's ``Database.Collection``/``get_collection``,
Firestore's ``Client.Collection``/``collection``), reads documents
(``Find``, ``find_one``, ``DocumentRef.Get``, ``stream``, a transaction's
``Get``) or writes them (``InsertOne``, ``update_many``, ``Set``, ``add``).
Type and method names are compared across languages without case,
underscores, async prefixes (``Async``, ``AsyncIOMotor``) or ``Base``, and
with ``Reference`` read as ``Ref``.

A read or write is tied to the collection its receiver and arguments start
from, read from the syntax around the call (``SYNTAX``: Go and Python):

- an opener call with a constant name (a path counts by its last
  collection segment: ``"teams/t1/members"`` is ``members``);
- a name (variable, field, attribute) whose declaration, as the SCIP index
  gives it, else a local assignment before it in the function, assigns it
  from such an expression;
- a call of a repository function whose body opens exactly one collection,
  itself or through another such function (``r.users().Doc(id).Get(ctx)``);
- where the driver opens a collection by attribute or item access on a
  database (pymongo's ``db.users``, ``db["users"]``): the receiver's own
  value, when it is such an access and the repository declares no such
  name.
"""

from dataclasses import dataclass
import re


def _method(name):
    return name.replace("_", "").lower()


def _type(name):
    for prefix in ("AsyncIOMotor", "Async", "Base"):
        if name.startswith(prefix) and len(name) > len(prefix):
            name = name[len(prefix) :]
    return name.replace("Reference", "Ref")


def _methods(*names):
    return frozenset(_method(n) for n in names)


_FIRESTORE_WRITERS = ("Transaction", "WriteBatch", "BulkWriter")
# store -> {"open"|"read"|"write": {type: methods}}; "access": the languages
# whose driver opens a collection by attribute or item access on a
# database; "collection_type": the type a collection is.
ADAPTERS = {
    "mongodb": {
        "open": {"Database": _methods("Collection", "get_collection")},
        "read": {
            "Collection": _methods(
                "Find",
                "FindOne",
                "Aggregate",
                "CountDocuments",
                "EstimatedDocumentCount",
                "Distinct",
                "Watch",
                "find_raw_batches",
            )
        },
        "write": {
            "Collection": _methods(
                "InsertOne",
                "InsertMany",
                "UpdateOne",
                "UpdateMany",
                "UpdateByID",
                "ReplaceOne",
                "DeleteOne",
                "DeleteMany",
                "FindOneAndUpdate",
                "FindOneAndReplace",
                "FindOneAndDelete",
                "BulkWrite",
                "Drop",
            )
        },
        "access": frozenset({"python"}),
        "collection_type": "Collection",
    },
    "firestore": {
        "open": {
            "Client": _methods("Collection", "CollectionGroup"),
            "DocumentRef": _methods("Collection"),
        },
        "read": {
            "DocumentRef": _methods("Get", "Snapshots", "on_snapshot"),
            "CollectionRef": _methods(
                "Documents", "Snapshots", "stream", "get", "list_documents"
            ),
            "CollectionGroupRef": _methods("Documents", "Snapshots"),
            "CollectionGroup": _methods("stream", "get"),
            "Query": _methods("Documents", "Snapshots", "stream", "get"),
            "Transaction": _methods("Get", "GetAll", "Documents"),
            "Client": _methods("GetAll"),
        },
        "write": {
            "DocumentRef": _methods("Set", "Create", "Update", "Delete"),
            "CollectionRef": _methods("Add"),
            **{
                owner: _methods("Set", "Create", "Update", "Delete")
                for owner in _FIRESTORE_WRITERS
            },
        },
        "access": frozenset(),
        "collection_type": "CollectionRef",
    },
}

# Go import paths and Python module prefixes of each store's drivers.
GO_PACKAGES = {
    "go.mongodb.org/mongo-driver/mongo": "mongodb",
    "go.mongodb.org/mongo-driver/v2/mongo": "mongodb",
    "cloud.google.com/go/firestore": "firestore",
}
PYTHON_MODULES = (
    ("pymongo", "mongodb"),
    ("motor", "mongodb"),
    ("google.cloud.firestore", "firestore"),
)


@dataclass(frozen=True)
class StoreCall:
    """A call a type system resolved to a store driver's method, at the
    method name (0-based column); ``name`` is the constant first argument
    (None: not one)."""

    file: str
    line: int
    column: int
    store: str
    type: str
    method: str
    name: str | None = None


def role(call):
    """ "open", "read", "write" or None."""
    adapter = ADAPTERS.get(call.store)
    if adapter is None:
        return None
    owner, method = _type(call.type), _method(call.method)
    for kind in ("open", "read", "write"):
        if method in adapter[kind].get(owner, ()):
            return kind
    return None


def collection_name(path):
    """The collection a constant names: the last collection segment of a
    path (collections and documents alternate), else None."""
    if not path:
        return None
    parts = [p for p in path.split("/") if p]
    return parts[-1] if parts and len(parts) % 2 == 1 else None


@dataclass(frozen=True)
class CollectionUse:
    file: str
    line: int
    column: int
    collection: str
    kind: str  # read | write
    store: str  # mongodb | firestore
    method: str
    language: str


# -- Front ends ----------------------------------------------------------------


def go_calls(calls):
    """StoreCalls of ``go_facts`` GoCalls."""
    found = []
    for call in calls:
        if call.receiver is None or call.name_line is None:
            continue
        store = GO_PACKAGES.get(call.receiver[0])
        if store is None:
            continue
        texts = call.texts[0] if call.texts else None
        name = texts[0] if texts and len(set(texts)) == 1 else None
        found.append(
            StoreCall(
                call.file,
                call.name_line,
                call.name_column,
                store,
                call.receiver[1],
                call.method,
                name,
            )
        )
    return found


# scip-python's symbol of a class's method:
# "scip-python python pymongo 4.9 `pymongo.synchronous.collection`/Collection#find_one()."
_PYTHON_METHOD = re.compile(
    r"scip-python python \S+ \S+ `?([\w.]+)`?/(\w+)#(\w+)\(\)\.$"
)


def python_calls(file, tree, content, symbols):
    """StoreCalls of one Python file: each ``x.m(...)`` whose method the
    scip-python index (``symbols(file, line, column)``) names as a method of
    a class of a store driver's module (in any file: a collection reaches
    files that never import the driver). The name is the first positional
    argument when it folds to a constant string."""
    from deepthought.analysis.tools.service_contracts.values.folding import (
        PLACEHOLDER,
        Folder,
    )

    folder = Folder("python", tree.root_node, content)
    found = []
    for node in _walk(tree.root_node):
        if node.type != "call":
            continue
        callee = node.child_by_field_name("function")
        if callee is None or callee.type != "attribute":
            continue
        name = callee.child_by_field_name("attribute")
        line, column = name.start_point[0] + 1, name.start_point[1]
        for symbol in symbols(file, line, column) or ():
            matched = _PYTHON_METHOD.match(symbol)
            if matched is None:
                continue
            module, owner, method = matched.groups()
            store = next(
                (s for prefix, s in PYTHON_MODULES if module.startswith(prefix)),
                None,
            )
            if store is None:
                continue
            arguments = node.child_by_field_name("arguments")
            first = next(
                (
                    a
                    for a in (arguments.named_children if arguments else ())
                    if a.type not in ("keyword_argument", "comment")
                ),
                None,
            )
            value = folder.evaluate(first) if first is not None else None
            constant = (
                value
                if isinstance(value, str) and value and PLACEHOLDER not in value
                else None
            )
            found.append(StoreCall(file, line, column, store, owner, method, constant))
            break
    return found


# -- Syntax --------------------------------------------------------------------


@dataclass(frozen=True)
class Syntax:
    call: str
    member: str  # member access node type
    member_object: str
    member_name: str
    subscript: str | None
    subscript_value: str | None
    subscript_index: str | None
    assignments: tuple  # node types with "left" and "right" fields
    functions: tuple  # declared functions (with a "name" field)
    closures: tuple
    strings: tuple


SYNTAX = {
    "go": Syntax(
        "call_expression",
        "selector_expression",
        "operand",
        "field",
        None,
        None,
        None,
        ("short_var_declaration", "assignment_statement"),
        ("function_declaration", "method_declaration"),
        ("func_literal",),
        ("interpreted_string_literal", "raw_string_literal"),
    ),
    "python": Syntax(
        "call",
        "attribute",
        "object",
        "attribute",
        "subscript",
        "value",
        "subscript",
        ("assignment",),
        ("function_definition",),
        ("lambda",),
        ("string",),
    ),
}
_LISTS = ("expression_list", "pattern_list", "tuple_pattern", "tuple")


def _text(node, content):
    return content[node.start_byte : node.end_byte].decode("utf-8", "replace")


def _walk(node):
    stack = [node]
    while stack:
        current = stack.pop()
        yield current
        stack.extend(current.named_children)


def _callee_name(node, syntax):
    """The node naming the function a call calls: a member's name or an
    identifier."""
    function = node.child_by_field_name("function")
    if function is None:
        return None
    if function.type == syntax.member:
        return function.child_by_field_name(syntax.member_name)
    return function if function.type == "identifier" else None


def _function_of(node, syntax, outermost=False):
    kinds = syntax.functions if outermost else syntax.functions + syntax.closures
    while node is not None and node.type not in kinds:
        node = node.parent
    return node


def _string(node, content):
    match = re.fullmatch(
        r"""[rbuRBU]*('''|\"\"\"|'|"|`)(.*)\1""", _text(node, content), re.S
    )
    return match.group(2) if match else None


# -- Association ---------------------------------------------------------------


def collection_uses(calls, trees, definition_sites):
    """CollectionUses of ``calls`` (StoreCalls). ``trees`` maps a file to
    (content, tree, language); ``definition_sites(file, line, column)``
    gives where the name written there is declared, as (file, line,
    column) of the declared name (the SCIP index; empty when unknown)."""
    calls = [c for c in calls if c.file in trees]
    if not any(role(c) in ("read", "write") for c in calls):
        return []
    opened = {}
    for c in calls:
        name = collection_name(c.name) if role(c) == "open" else None
        if name:
            opened[(c.file, c.line, c.column)] = name
    named = {}
    for file, (content, tree, language) in trees.items():
        syntax = SYNTAX[language]
        found = {}
        for node in _walk(tree.root_node):
            if node.type == syntax.call:
                name = _callee_name(node, syntax)
                if name is not None:
                    found[(name.start_point[0] + 1, name.start_point[1])] = node
        named[file] = found
    sites_cache = {}

    def sites(file, node):
        key = (file, node.start_point[0] + 1, node.start_point[1])
        if key not in sites_cache:
            sites_cache[key] = tuple(
                tuple(s)[:3]
                for s in definition_sites(*key) or ()
                if tuple(s)[:3] != key
            )
        return sites_cache[key]

    # Repository functions whose bodies open exactly one collection, by the
    # position of their declared name; read in the directories that open
    # one.
    directories = {f.rpartition("/")[0] for f, _, _ in opened}
    calls_in = {}
    for file, positions in named.items():
        if file.rpartition("/")[0] not in directories:
            continue
        syntax = SYNTAX[trees[file][2]]
        for node in positions.values():
            function = _function_of(node, syntax, outermost=True)
            declared = function.child_by_field_name("name") if function else None
            if declared is None:
                continue
            key = (file, declared.start_point[0] + 1, declared.start_point[1])
            calls_in.setdefault(key, []).append((file, _callee_name(node, syntax)))
    helpers = {}
    changed = True
    while changed:
        changed = False
        for key, inside in calls_in.items():
            names = set(helpers.get(key, ()))
            for file, name in inside:
                at = (file, name.start_point[0] + 1, name.start_point[1])
                if at in opened:
                    names.add(opened[at])
                for site in sites(file, name):
                    names |= helpers.get(site, set())
            if names != helpers.get(key, set()):
                helpers[key] = names
                changed = True
    helpers = {k: next(iter(v)) for k, v in helpers.items() if len(v) == 1}

    def assigned_value(file, target):
        """The value the assignment around ``target`` (a name it assigns)
        gives it, else None."""
        syntax = SYNTAX[trees[file][2]]
        node = target
        while node is not None and node.type not in syntax.assignments:
            if node.type in syntax.functions + syntax.closures:
                return None
            node = node.parent
        if node is None:
            return None
        left = node.child_by_field_name("left")
        right = node.child_by_field_name("right")
        if left is None or right is None:
            return None
        targets = left.named_children if left.type in _LISTS else [left]
        values = right.named_children if right.type in _LISTS else [right]
        if len(targets) != len(values):
            return None
        for index, item in enumerate(targets):
            if item.start_byte <= target.start_byte < item.end_byte:
                return values[index]
        return None

    def definitions(file, node, seen):
        """(file, value) of each assignment of the name at ``node``: its
        declarations (SCIP), else assignments before it in the function."""
        content, tree, language = trees[file]
        syntax = SYNTAX[language]
        values = []
        for site in sites(file, node):
            if site[0] not in trees or site in seen:
                continue
            seen.add(site)
            point = (site[1] - 1, site[2])
            target = trees[site[0]][1].root_node.named_descendant_for_point_range(
                point, point
            )
            value = assigned_value(site[0], target) if target is not None else None
            if value is not None:
                values.append((site[0], value))
        if values or node.type != "identifier":
            return values
        function = _function_of(node, syntax, outermost=True)
        if function is None:
            return values
        name = _text(node, content)
        for candidate in _walk(function):
            # Only assignments that end before the name: in q = q.Where(...)
            # the q on the right is the value before this assignment.
            if (
                candidate.type not in syntax.assignments
                or candidate.end_byte > node.start_byte
            ):
                continue
            key = (file, candidate.start_point[0] + 1, candidate.start_point[1])
            if key in seen:
                continue
            seen.add(key)
            left = candidate.child_by_field_name("left")
            if left is None:
                continue
            for item in left.named_children if left.type in _LISTS else [left]:
                if _text(item, content) == name:
                    value = assigned_value(file, item)
                    if value is not None:
                        values.append((file, value))
        return values

    def collections(file, node, store, receiver, seen):
        """The collections an expression starts from. ``receiver``: the
        expression's value is an operation's receiver that is a collection,
        which a driver reading attribute or item access names by it."""
        content, tree, language = trees[file]
        syntax = SYNTAX[language]
        access = language in ADAPTERS[store]["access"]
        found = set()
        if node.type == syntax.call:
            name = _callee_name(node, syntax)
            if name is not None:
                at = (file, name.start_point[0] + 1, name.start_point[1])
                if at in opened:
                    return {opened[at]}
                for site in sites(file, name):
                    if site in helpers:
                        return {helpers[site]}
            function = node.child_by_field_name("function")
            if function is not None and function.type == syntax.member:
                inner = function.child_by_field_name(syntax.member_object)
                if inner is not None:
                    found |= collections(file, inner, store, False, seen)
            arguments = node.child_by_field_name("arguments")
            for argument in arguments.named_children if arguments else ():
                found |= collections(file, argument, store, False, seen)
            return found
        if node.type in ("identifier", syntax.member):
            name = (
                node
                if node.type == "identifier"
                else node.child_by_field_name(syntax.member_name)
            )
            if name is None:
                return found
            values = definitions(file, name, seen)
            for where, value in values:
                found |= collections(where, value, store, receiver, seen)
            if values or node.type == "identifier":
                return found
            if receiver and access and not sites(file, name):
                return {_text(name, content)}
            inner = node.child_by_field_name(syntax.member_object)
            return collections(file, inner, store, False, seen) if inner else found
        if syntax.subscript and node.type == syntax.subscript:
            index = node.child_by_field_name(syntax.subscript_index)
            if (
                receiver
                and access
                and index is not None
                and index.type in syntax.strings
                and _string(index, content)
            ):
                return {_string(index, content)}
            value = node.child_by_field_name(syntax.subscript_value)
            return collections(file, value, store, False, seen) if value else found
        for child in node.named_children:
            found |= collections(file, child, store, False, seen)
        return found

    uses = []
    for call in calls:
        kind = role(call)
        if kind not in ("read", "write"):
            continue
        node = named[call.file].get((call.line, call.column))
        if node is None:
            continue
        language = trees[call.file][2]
        syntax = SYNTAX[language]
        function = node.child_by_field_name("function")
        receiver = function.child_by_field_name(syntax.member_object)
        found = set()
        if receiver is not None:
            # A collection type's own method: its receiver is the collection.
            own = _type(call.type) == ADAPTERS[call.store]["collection_type"]
            found |= collections(call.file, receiver, call.store, own, set())
        arguments = node.child_by_field_name("arguments")
        for argument in arguments.named_children if arguments else ():
            found |= collections(call.file, argument, call.store, False, set())
        for name in sorted(found):
            uses.append(
                CollectionUse(
                    call.file,
                    call.line,
                    call.column,
                    name,
                    kind,
                    call.store,
                    call.method,
                    language,
                )
            )
    return uses
