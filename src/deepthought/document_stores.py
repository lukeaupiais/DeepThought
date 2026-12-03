"""Collections of document databases that Go code opens and uses.

A Go program opens a collection by name with its driver (MongoDB's
``Database.Collection(name)``, Firestore's ``Client.Collection(path)``,
``DocumentRef.Collection(id)`` and ``Client.CollectionGroup(id)``) and then
reads or writes documents through what that returns: a document reference,
a query, a transaction or batch given the reference. Which call is which is
the drivers' documented API, which the Go type checker resolves
(``go_facts`` GoCalls: the package and receiver type of each method).

An operation is tied to the collection its expression starts from, read
from the syntax around the call: the opener in its receiver chain or in its
arguments (``tx.Get(client.Collection("users").Doc(id))``), a local
variable the function assigns from one, or a call of a function of the
repository (as the SCIP index resolves it) whose body opens exactly one
collection by name (``r.usersCollection().Doc(id).Get(ctx)``). The
collection's name is the opener's constant argument (gofacts folds
constants); a name that is a path (``"users/abc/orders"``) is its last
collection segment.
"""

from dataclasses import dataclass

# Packages, by import path, and the role of each method on each type.
_MONGO = ("go.mongodb.org/mongo-driver/mongo", "go.mongodb.org/mongo-driver/v2/mongo")
_FIRESTORE = ("cloud.google.com/go/firestore",)

# (package, receiver type, method) of the calls that open a collection.
_OPENERS = {
    *((p, "Database", "Collection") for p in _MONGO),
    *((p, "Client", "Collection") for p in _FIRESTORE),
    *((p, "DocumentRef", "Collection") for p in _FIRESTORE),
    *((p, "Client", "CollectionGroup") for p in _FIRESTORE),
}
_MONGO_READS = {
    "Find",
    "FindOne",
    "Aggregate",
    "CountDocuments",
    "EstimatedDocumentCount",
    "Distinct",
    "Watch",
}
_MONGO_WRITES = {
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
}
_FIRESTORE_READS = {
    ("DocumentRef", "Get"),
    ("DocumentRef", "Snapshots"),
    ("CollectionRef", "Documents"),
    ("CollectionRef", "Snapshots"),
    ("CollectionGroupRef", "Documents"),
    ("Query", "Documents"),
    ("Query", "Snapshots"),
    ("Transaction", "Get"),
    ("Transaction", "GetAll"),
    ("Transaction", "Documents"),
    ("Client", "GetAll"),
}
_FIRESTORE_WRITES = {
    ("DocumentRef", "Set"),
    ("DocumentRef", "Create"),
    ("DocumentRef", "Update"),
    ("DocumentRef", "Delete"),
    ("CollectionRef", "Add"),
    *(
        (owner, method)
        for owner in ("Transaction", "WriteBatch", "BulkWriter")
        for method in ("Set", "Create", "Update", "Delete")
    ),
}


def operation(call):
    """ "read", "write" or None for a GoCall."""
    if call.receiver is None:
        return None
    package, owner = call.receiver
    if package in _MONGO and owner == "Collection":
        if call.method in _MONGO_READS:
            return "read"
        if call.method in _MONGO_WRITES:
            return "write"
    if package in _FIRESTORE:
        if (owner, call.method) in _FIRESTORE_READS:
            return "read"
        if (owner, call.method) in _FIRESTORE_WRITES:
            return "write"
    return None


def opener(call):
    """The collection name a GoCall opens, else None: its first argument's
    one constant value (gofacts), the last collection segment of a path."""
    if call.receiver is None or (*call.receiver, call.method) not in _OPENERS:
        return None
    texts = call.texts[0] if call.texts else None
    if not texts or len(set(texts)) != 1:
        return None
    parts = [p for p in texts[0].split("/") if p]
    if not parts:
        return None
    # A path alternates collection and document ids: collections are at
    # even positions.
    return parts[-1] if len(parts) % 2 == 1 else None


@dataclass(frozen=True)
class CollectionUse:
    file: str
    line: int
    column: int
    collection: str
    kind: str  # read | write
    store: str  # mongodb | firestore
    method: str


def _text(node, content):
    return content[node.start_byte : node.end_byte].decode("utf-8", "replace")


def _walk(node):
    stack = [node]
    while stack:
        current = stack.pop()
        yield current
        stack.extend(current.named_children)


def _named_at(tree):
    """{(line, column) of a selector's field name: call_expression node}."""
    found = {}
    for node in _walk(tree.root_node):
        if node.type != "call_expression":
            continue
        function = node.child_by_field_name("function")
        if function is None or function.type != "selector_expression":
            continue
        field = function.child_by_field_name("field")
        if field is not None:
            found[(field.start_point[0] + 1, field.start_point[1])] = node
    return found


def _function_of(node, outermost=False):
    """The function around a node: the innermost (a func literal too), or
    the declared function or method holding it."""
    kinds = ("function_declaration", "method_declaration")
    if not outermost:
        kinds += ("func_literal",)
    while node is not None and node.type not in kinds:
        node = node.parent
    return node


def go_collection_uses(calls, trees, definition_sites):
    """CollectionUses of the type-checked Go ``calls``. ``trees`` maps a file
    to (content, tree); ``definition_sites(file, line, column)`` gives where
    the function called at a position is declared, as (file, line, column)
    of its name (the SCIP index)."""
    named = {}
    for file, (content, tree) in trees.items():
        named[file] = _named_at(tree)
    opened = {}  # (file, line, column) of a selector name -> collection
    for call in calls:
        name = opener(call)
        if name is not None and call.name_line is not None:
            opened[(call.file, call.name_line, call.name_column)] = name
    if not opened:
        return []
    # The functions whose bodies open exactly one collection (by name, or
    # through another such function), by the position of their name; read
    # in the packages (directories) that open one.
    directories = {f.rpartition("/")[0] for f, _, _ in opened}
    sites = {}  # function name position -> selector or name positions
    for file, (content, tree) in trees.items():
        if file.rpartition("/")[0] not in directories:
            continue
        for node in named[file].values():
            function = _function_of(node, outermost=True)
            if function is None:
                continue
            declared = function.child_by_field_name("name")
            key = (file, declared.start_point[0] + 1, declared.start_point[1])
            field = node.child_by_field_name("function").child_by_field_name("field")
            sites.setdefault(key, []).append(
                (file, field.start_point[0] + 1, field.start_point[1])
            )
    helpers = {}
    for key, positions in sites.items():
        names = {opened[p] for p in positions if p in opened}
        if names:
            helpers[key] = names
    callee = {}
    changed = True
    while changed:
        changed = False
        for key, positions in sites.items():
            names = set(helpers.get(key, ()))
            for position in positions:
                if position not in callee:
                    callee[position] = tuple(
                        tuple(s) for s in definition_sites(*position) or ()
                    )
                for site in callee[position]:
                    names |= helpers.get(site, set())
            if names != helpers.get(key, set()):
                helpers[key] = names
                changed = True
    helpers = {k: next(iter(v)) for k, v in helpers.items() if len(v) == 1}

    def collections(file, node, content, seen):
        """The collections an expression starts from."""
        found = set()
        for part in _walk(node):
            if part.type != "call_expression":
                if part.type == "identifier" and part.id not in seen:
                    seen.add(part.id)
                    found |= assigned(file, part, content, seen)
                continue
            function = part.child_by_field_name("function")
            if function is None:
                continue
            target = (
                function.child_by_field_name("field")
                if function.type == "selector_expression"
                else function
                if function.type == "identifier"
                else None
            )
            if target is None:
                continue
            at = (file, target.start_point[0] + 1, target.start_point[1])
            if at in opened:
                found.add(opened[at])
                continue
            for site in definition_sites(*at) or ():
                if tuple(site) in helpers:
                    found.add(helpers[tuple(site)])
        return found

    def assigned(file, identifier, content, seen):
        """The collections a local variable is assigned from, before it,
        in the function around it (and the functions around a closure)."""
        function = _function_of(identifier, outermost=True)
        if function is None:
            return set()
        name = _text(identifier, content)
        found = set()
        for node in _walk(function):
            if node.type not in ("short_var_declaration", "assignment_statement"):
                continue
            if node.start_byte >= identifier.start_byte:
                continue
            left = node.child_by_field_name("left")
            right = node.child_by_field_name("right")
            if left is None or right is None:
                continue
            targets = [_text(n, content) for n in left.named_children]
            values = right.named_children
            if name in targets and len(targets) == len(values):
                found |= collections(file, values[targets.index(name)], content, seen)
        return found

    uses = []
    for call in calls:
        kind = operation(call)
        if kind is None or call.name_line is None or call.file not in trees:
            continue
        node = named[call.file].get((call.name_line, call.name_column))
        if node is None:
            continue
        content = trees[call.file][0]
        function = node.child_by_field_name("function")
        parts = [function.child_by_field_name("operand")]
        arguments = node.child_by_field_name("arguments")
        if arguments is not None:
            parts.extend(arguments.named_children)
        found = set()
        for part in parts:
            if part is not None:
                found |= collections(call.file, part, content, set())
        store = "firestore" if call.receiver[0] in _FIRESTORE else "mongodb"
        for name in sorted(found):
            uses.append(
                CollectionUse(
                    call.file,
                    call.name_line,
                    call.name_column,
                    name,
                    kind,
                    store,
                    call.method,
                )
            )
    return uses
