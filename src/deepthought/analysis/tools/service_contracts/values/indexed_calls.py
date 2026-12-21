"""The values Python, Go and TypeScript/JavaScript calls pass to a
function's parameters.

A request or message site whose URL or destination is built from a
parameter of the function around it (``def send_request(url):
requests.get(url)``, ``func get(path string) { http.Get(base + path) }``)
is fixed only where the function is called. The language's SCIP index
(scip-python, scip-go, scip-typescript) says which calls those are: a call whose callee
name (``send_request(...)``, ``module.send_request(...)``,
``self.send(...)``, ``c.get(...)``, ``do[T](...)``) the index resolves to
the function's own definition. Each call's arguments are folded in the
calling file, positionally (and, in Python, by keyword) against the
function's parameters; an argument built from parameters of the calling
function takes, in turn, what calls of that function pass, up to
``_CALL_DEPTH`` levels (``script_constants.fold_through_calls``).
"""

from .folding import (
    _JS_CLASSES,
    Arguments,
    Folder,
    Methods,
    _heritage,
    lists_folding,
    python_parameters,
    text,
)
from ..routes.http import PLACEHOLDER
from .script_constants import (
    _SubclassFields,
    fold_through_calls,
    script_callee,
    script_function_name,
)

_CALL_DEPTH = 3


# The node kinds IndexedCalls looks files up by (``_kinds``).
_KINDS = frozenset(
    ("call", "call_expression", "pair_pattern", "class_definition", *_JS_CLASSES)
)


def _walk(node):
    stack = [node]
    while stack:
        current = stack.pop()
        yield current
        stack.extend(current.named_children)


def _go_callee(call):
    """The name node a Go call is written with: ``f``, ``pkg.f``,
    ``x.method``, ``f[T]``; or None."""
    callee = call.child_by_field_name("function")
    if callee is not None and callee.type == "generic_type":
        callee = callee.child_by_field_name("type")
    if callee is not None and callee.type == "index_expression":
        callee = callee.child_by_field_name("operand")
    if callee is not None and callee.type == "selector_expression":
        callee = callee.child_by_field_name("field")
    if callee is None or callee.type not in ("identifier", "field_identifier"):
        return None
    return callee


def _python_callee(call):
    callee = call.child_by_field_name("function")
    if callee is not None and callee.type == "attribute":
        callee = callee.child_by_field_name("attribute")
    if callee is None or callee.type != "identifier":
        return None
    return callee


def _script_callee(call):
    """The name node a JavaScript or TypeScript call is written with:
    ``f``, ``obj.f``, ``this.repo.f``, ``obj?.f``; or None."""
    callee = call.child_by_field_name("function")
    if callee is not None and callee.type == "await_expression":
        # The grammar reads ``await obj.f<T>(...)`` as a call of
        # ``await obj.f`` with type arguments: the call is still ``obj.f``.
        inner = [c for c in callee.named_children if c.type != "comment"]
        callee = inner[0] if len(inner) == 1 else None
    if callee is not None and callee.type == "member_expression":
        callee = callee.child_by_field_name("property")
    if callee is None or callee.type not in ("identifier", "property_identifier"):
        return None
    return callee


_SCRIPT_FUNCTIONS = ("function_declaration", "method_definition")


def _script_parameters(function, content):
    """{name: index} of a JavaScript or TypeScript function's or method's
    plain parameters (``x``, ``x?``, ``x = 1``, typed or not), up to a rest
    or destructured one."""
    parameters = function.child_by_field_name("parameters")
    found = {}
    for index, item in enumerate(
        c
        for c in (parameters.named_children if parameters else ())
        if c.type != "comment"
    ):
        pattern = (
            item.child_by_field_name("pattern")
            if item.type in ("required_parameter", "optional_parameter")
            else item
        )
        if pattern is not None and pattern.type == "assignment_pattern":
            pattern = pattern.child_by_field_name("left")
        if pattern is None or pattern.type != "identifier":
            if item.type == "rest_parameter" or (
                pattern is not None and pattern.type == "rest_pattern"
            ):
                break
            continue
        found[text(pattern, content)] = index
    return found


def _receiver_offset(function, content):
    """How many leading parameters a call through an object fills itself:
    1 for an instance or class method (``self``, ``cls``), 0 for a module
    function, a ``@staticmethod`` or a function nested in another function
    (called by its name there, as the index resolves it)."""
    holder = function.parent
    decorators = []
    if holder is not None and holder.type == "decorated_definition":
        decorators = [
            text(d, content).lstrip("@").strip()
            for d in holder.named_children
            if d.type == "decorator"
        ]
        holder = holder.parent
    if holder is None:
        return None
    if holder.type == "module":
        return 0
    if holder.type == "block" and holder.parent is not None:
        if holder.parent.type == "class_definition":
            return 0 if "staticmethod" in decorators else 1
        if holder.parent.type == "function_definition":
            return 0
    return None


def _nearest(sites, file):
    """The definition sites nearest ``file``: two packages that share a
    name and version give their declarations one symbol, and the class
    ``file`` extends is the one in its own tree."""
    sites = list(sites)
    if len(sites) < 2:
        return sites
    parts = file.split("/")[:-1]

    def shared(site):
        count = 0
        for a, b in zip(site[0].split("/")[:-1], parts):
            if a != b:
                break
            count += 1
        return count

    best = max(map(shared, sites))
    return [s for s in sites if shared(s) == best]


class _PythonSubclassAttributes:
    """The values a Python subclass gives the attributes its class body
    assigns once (``NAME = value``), nearest class first up to (not
    including) the class whose attributes are read. An attribute some code
    of those classes also assigns through an object (``self.NAME = x``) has
    none."""

    def __init__(self, calls, node, file, above, files):
        self.calls = calls
        self.node = node
        self.file = file
        self.above = above
        self.files = files
        self._values = {}

    def get(self, name, default=None):
        if name not in self._values:
            self._values[name] = self._value(name)
        value = self._values[name]
        return default if value is None else value

    def _value(self, name):
        node, file = self.node, self.file
        while node is not None and file is not None:
            content = self.calls.sources[file][1]
            if _assigns_attribute(node, name, content):
                return None
            body = node.child_by_field_name("body")
            assigned = [
                child
                for statement in body.named_children
                if statement.type == "expression_statement"
                for child in statement.named_children
                if child.type == "assignment"
                and child.child_by_field_name("left").type == "identifier"
                and text(child.child_by_field_name("left"), content) == name
                and child.child_by_field_name("right") is not None
            ]
            if len(assigned) > 1:
                return None
            if assigned:
                folder = self.calls._folder(file)
                return folder.argument(assigned[0].child_by_field_name("right"))
            base = self.above.get(node.id)
            node = base[1] if base is not None else None
            file = self.files.get(node.id) if node is not None else None
        return None

    def __eq__(self, other):
        return self is other

    def __hash__(self):
        return id(self)


def _assigns_attribute(cls, name, content):
    """Code of the class ``cls`` assigns ``<object>.NAME``."""
    for node in _walk(cls):
        if node.type not in ("assignment", "augmented_assignment"):
            continue
        left = node.child_by_field_name("left")
        for target in (left, *left.named_children):
            if (
                target.type == "attribute"
                and text(target.child_by_field_name("attribute"), content) == name
            ):
                return True
    return False


def _constructor_class(function, content):
    """The name node of the class whose ``__init__`` ``function`` is
    (undecorated, in the class body), else None."""
    name = function.child_by_field_name("name")
    if name is None or text(name, content) != "__init__":
        return None
    holder = function.parent
    if holder is None or holder.type != "block":
        return None
    cls = holder.parent
    if cls is None or cls.type != "class_definition":
        return None
    return cls.child_by_field_name("name")


class IndexedCalls:
    """Calls of the module's ``language`` (``python`` or ``go``) functions
    and methods, resolved by its SCIP index (``indexed``, a
    ``ScipReferences``). ``sources`` is {file: (tree, content)} of the
    analyzed files of that language; a call in one of ``tests`` gives values
    only to sites in test files."""

    def __init__(
        self,
        indexed,
        sources,
        tests=(),
        language="python",
        dynamic=None,
        argument_methods=None,
        function_files=None,
    ):
        self.language = language
        self.indexed = indexed
        self.sources = sources
        self.tests = frozenset(tests)
        # Go: ``dynamic()`` gives {(file, line, column) of a function's
        # name: [(file, line, column of "(")]} of the calls through
        # interfaces and function values that reach it (the call graph's
        # analyses); ``argument_methods(file, line, column)`` {index:
        # {method: text}} of the methods returning one string that each
        # argument of the call starting there has.
        self.dynamic = dynamic
        self.argument_methods = argument_methods
        # Go: {function node id: file} of the functions declared in another
        # file than the call folding through them (a constructor whose
        # field the call's argument reads; config_documents.GoValueReads).
        self.function_files = function_files if function_files is not None else {}
        # Scripts: ``bases(file, class node)`` the [(file, class node)] a
        # class extends, nearest first (``ScriptCalls.bases``), whose
        # members a subclass that gives none holds.
        self.bases = None
        self._dynamic = None
        self._by_paren = None
        self._by_name = None
        self._renamed = None
        self._computed = None
        self._assigned_values = {}
        self._extending = None
        self._folders = {}
        self._found = {}
        self._kinds_of = {}

    def _kinds(self, file, tree):
        """The calls, destructuring renames and classes of ``file``, in
        the order a walk of its tree meets them: one walk serves every
        lookup of the file below."""
        found = self._kinds_of.get(file)
        if found is None:
            found = self._kinds_of[file] = [
                node for node in _walk(tree.root_node) if node.type in _KINDS
            ]
        return found

    def _calls_named(self, name):
        """[(file, call node, callee name node)] of calls whose callee is
        written ``name``, ``x.name`` or ``x.y.name``."""
        if self._by_name is None:
            self._by_name = {}
            for file, (tree, content) in self.sources.items():
                kind, callee_of = (
                    ("call", _python_callee)
                    if self.language == "python"
                    else ("call_expression", _go_callee)
                    if self.language == "go"
                    else ("call_expression", _script_callee)
                )
                for node in self._kinds(file, tree):
                    if node.type != kind:
                        continue
                    callee = callee_of(node)
                    if callee is None:
                        continue
                    self._by_name.setdefault(text(callee, content), []).append(
                        (file, node, callee)
                    )
        return self._by_name.get(name, ())

    def _renames(self, name):
        """The names a script binds the property ``name`` to by renaming it
        in a destructuring pattern (``const { name: other } = make()``)."""
        if self._renamed is None:
            self._renamed = {}
            for file, (tree, content) in self.sources.items():
                for node in self._kinds(file, tree):
                    if node.type != "pair_pattern":
                        continue
                    key = node.child_by_field_name("key")
                    value = node.child_by_field_name("value")
                    if (
                        key is not None
                        and value is not None
                        and key.type == "property_identifier"
                        and value.type == "identifier"
                    ):
                        self._renamed.setdefault(text(key, content), set()).add(
                            text(value, content)
                        )
        return sorted(self._renamed.get(name, ()))

    def _folder(self, file):
        if file not in self._folders:
            tree, content = self.sources[file]
            self._folders[file] = Folder(self.language, tree.root_node, content)
        return self._folders[file]

    def calls(self, file, function, depth=0):
        """[({index: value}, "file:line")] for each call of the function
        node ``function`` of ``file`` (a Python ``def``, a Go function or
        method declaration) that the index resolves."""
        key = (file, function.id, depth, lists_folding())
        if key in self._found:
            return self._found[key]
        self._found[key] = []  # a call cycle finds nothing more
        self._found[key] = self._calls(file, function, depth)
        return self._found[key]

    def argument_nodes(self, file, function, index):
        """[(calling file, argument node, "file:line")] of what each call of
        the Python function node ``function`` of ``file`` that the index
        resolves passes to its parameter at ``index`` (positionally or by
        keyword); the node itself, for what the index says it names."""
        if (
            self.language != "python"
            or self.indexed is None
            or file not in self.sources
        ):
            return []
        content = self.sources[file][1]
        offset = _receiver_offset(function, content)
        parameters = python_parameters(function, content)
        index_of = {p[0]: i for i, p in enumerate(parameters) if p is not None}
        name = function.child_by_field_name("name")
        if offset is None or name is None:
            return []
        site = (file, name.start_point.row + 1, name.start_point.column)
        found = []
        for caller, call, resolved in self._callers(text(name, content), site):
            if not resolved or (caller in self.tests and file not in self.tests):
                continue
            through = (
                call.child_by_field_name("function").type == "attribute" and offset == 1
            )
            arguments = self._arguments(call, caller, index_of, 1 if through else 0)
            if arguments and arguments.get(index) is not None:
                found.append(
                    (caller, arguments[index], f"{caller}:{call.start_point.row + 1}")
                )
        return found

    def _calls(self, file, function, depth):
        if function.type == "class_definition" or function.type in _JS_CLASSES:
            return self._subclass_values(file, function)
        dynamic = self.language == "go" and self.dynamic is not None
        if (self.indexed is None and not dynamic) or file not in self.sources:
            return []
        content = self.sources[file][1]
        if self.language == "go" and function.type == "func_literal":
            return self._local_calls(file, function, depth)
        if self.language == "go":
            # A Go method's receiver is not among its parameters.
            if function.type not in ("function_declaration", "method_declaration"):
                return []
            offset, index_of = 0, {}
        elif self.language != "python":
            if script_function_name(function) is None:
                return []
            offset, index_of = 0, _script_parameters(function, content)
        else:
            offset = _receiver_offset(function, content)
            parameters = python_parameters(function, content)
            index_of = {p[0]: i for i, p in enumerate(parameters) if p is not None}
        name = (
            function.child_by_field_name("name")
            if self.language in ("python", "go")
            else script_function_name(function)
        )
        if offset is None or name is None:
            return []
        constructed = (
            _constructor_class(function, content) if self.language == "python" else None
        )
        if constructed is not None:
            # Calls of a class make its instances: __init__ takes their
            # arguments after self.
            name = constructed
        site = (file, name.start_point.row + 1, name.start_point.column)
        found = []
        for caller, call, resolved in self._callers(text(name, content), site):
            if caller in self.tests and file not in self.tests:
                continue
            if not resolved:
                continue
            through = constructed is not None or (
                self.language == "python"
                and call.child_by_field_name("function").type == "attribute"
                and offset == 1
            )
            arguments = self._arguments(call, caller, index_of, 1 if through else 0)
            if arguments is None:
                continue
            found.extend(self._expanded(caller, call, arguments, depth))
        return found

    def _subclasses(self, file, cls):
        """[(file, class node, base class node)] of the classes the index
        resolves as extending ``cls`` (of ``file``), at any depth."""
        if self.indexed is None:
            return []
        if self._extending is None:
            self._extending = []
            for each, (tree, _) in self.sources.items():
                for node in self._kinds(each, tree):
                    if node.type == "class_definition":
                        bases = node.child_by_field_name("superclasses")
                        bases = bases.named_children if bases is not None else ()
                    elif node.type in _JS_CLASSES:
                        bases = [b for b in (_heritage(node),) if b is not None]
                    else:
                        continue
                    for base in bases:
                        if base.type in ("attribute", "member_expression"):
                            base = base.child_by_field_name(
                                "attribute" if base.type == "attribute" else "property"
                            )
                        if base is not None and base.type in (
                            "identifier",
                            "property_identifier",
                        ):
                            self._extending.append((each, node, base))
        found, frontier, seen = [], [(file, cls)], {(file, cls.id)}
        while frontier:
            file, cls = frontier.pop()
            name = cls.child_by_field_name("name")
            if name is None:
                # A class expression without a name (``export default
                # class extends Base {}``): no class extends it by name.
                continue
            site = (file, name.start_point.row + 1, name.start_point.column)
            for each, node, base in self._extending:
                if (each, node.id) in seen:
                    continue
                if text(base, self.sources[each][1]) != text(
                    name, self.sources[file][1]
                ):
                    continue
                resolved = self.indexed.definition_sites(
                    each, base.start_point.row + 1, base.start_point.column
                )
                if resolved and site in _nearest(resolved, each):
                    seen.add((each, node.id))
                    found.append((each, node, cls))
                    frontier.append((each, node))
        return found

    def _subclass_values(self, file, cls):
        """[({attribute: value}, "file:line")] for each concrete class
        extending ``cls``: the values the attributes take that its body, or
        the body of a class between it and ``cls``, assigns once (Python,
        ``Folder._class_attribute``) or declares by a field initializer
        (JavaScript/TypeScript, ``Folder.unset_member``). A subclass in a
        test file gives values only to sites in test files."""
        found = self._subclasses(file, cls)
        above = {node.id: (each, base) for each, node, base in found}
        files = {node.id: each for each, node, _ in found}
        values = []
        for each, node, _ in found:
            if each in self.tests and file not in self.tests:
                continue
            if node.type == "class_definition":
                given = _PythonSubclassAttributes(self, node, each, above, files)
            elif node.type == "abstract_class_declaration":
                continue
            else:
                given = _SubclassFields(
                    self._folder,
                    node,
                    each,
                    above,
                    files,
                    top=(file, cls),
                    beyond=self.bases(file, cls) if self.bases else (),
                )
            values.append((given, f"{each}:{node.start_point.row + 1}"))
        return values

    def _callers(self, name, site):
        """(file, call node, whether it reaches ``site``) of each call named
        ``name`` the index resolves, then of each dynamic call the call
        graph gives for ``site``."""
        seen = set()
        names = [name]
        if self.indexed is not None and self.language not in ("python", "go"):
            names.extend(n for n in self._renames(name) if n != name)
        named = (
            [c for each in names for c in self._calls_named(each)]
            if self.indexed is not None
            else ()
        )
        for caller, call, callee in named:
            resolved = self.indexed.definition_sites(
                caller, callee.start_point.row + 1, callee.start_point.column
            )
            if resolved and self.language not in ("python", "go"):
                resolved = self._through_properties(resolved)
                if site not in resolved:
                    resolved = resolved + self._property_values(resolved)
            if resolved and site in resolved:
                seen.add((caller, call.id))
                yield caller, call, True
            elif (
                resolved
                and self.language != "go"
                and self._only_implementation(caller, callee, site)
            ):
                seen.add((caller, call.id))
                yield caller, call, True
        if self.language != "go" or self.dynamic is None:
            return
        if self._dynamic is None:
            self._dynamic = self.dynamic() or {}
        for caller, line, paren in self._dynamic.get(site, ()):
            call = self._call_at(caller, line, paren)
            if call is not None and (caller, call.id) not in seen:
                seen.add((caller, call.id))
                yield caller, call, True

    def computed_callers(self, name, class_site):
        """(file, call node, index node) of each call of a method chosen by
        a value (``this.router[verb](path)``) on a receiver whose type or
        constructed value the index resolves to the class declared at
        ``class_site``: a call of its method ``name`` wherever the index
        value folds to that name, which the caller decides."""
        if self.indexed is None or self.language in ("python", "go"):
            return
        if self._computed is None:
            self._computed = []
            for file, (tree, content) in self.sources.items():
                for node in self._kinds(file, tree):
                    if node.type != "call_expression":
                        continue
                    callee = script_callee(node)
                    if callee is not None and callee.type == "subscript_expression":
                        self._computed.append((file, node, callee))
        for file, call, callee in self._computed:
            owner = callee.child_by_field_name("object")
            index = callee.child_by_field_name("index")
            if owner is None or index is None:
                continue
            if class_site in self._receiver_classes(file, owner):
                yield file, call, index

    def _receiver_classes(self, file, owner):
        """The sites of the classes the index resolves a receiver's declared
        type or constructed value to: ``this.x`` or ``x`` declared ``x:
        Router`` or given ``new Router(...)`` (as an initializer or a
        ``this.x = ...`` assignment in its class)."""
        named = (
            owner.child_by_field_name("property")
            if owner.type == ("member_expression")
            else owner
        )
        if named is None or named.type not in ("identifier", "property_identifier"):
            return ()
        found = set()
        for site in (
            self.indexed.definition_sites(
                file, named.start_point.row + 1, named.start_point.column
            )
            or ()
        ):
            source = self.sources.get(site[0])
            if source is None:
                continue
            tree, content = source
            declared = tree.root_node.named_descendant_for_point_range(
                (site[1] - 1, site[2]), (site[1] - 1, site[2])
            )
            holder = declared.parent if declared is not None else None
            if holder is None:
                continue
            given = [
                holder.child_by_field_name("type"),
                holder.child_by_field_name("value"),
            ]
            if holder.type in ("public_field_definition", "field_definition"):
                body = holder.parent
                property_name = text(declared, content)
                for node in _walk(body):
                    if node.type != "assignment_expression":
                        continue
                    target = node.child_by_field_name("left")
                    if (
                        target.type == "member_expression"
                        and target.child_by_field_name("object").type == "this"
                        and text(target.child_by_field_name("property"), content)
                        == property_name
                    ):
                        given.append(node.child_by_field_name("right"))
            for value in given:
                if value is None:
                    continue
                if value.type == "type_annotation":
                    value = next(iter(value.named_children), None)
                    if value is not None and value.type == "generic_type":
                        value = value.child_by_field_name("name")
                elif value.type == "new_expression":
                    value = value.child_by_field_name("constructor")
                else:
                    continue
                if value is None or value.type not in ("type_identifier", "identifier"):
                    continue
                found.update(
                    self.indexed.definition_sites(
                        site[0], value.start_point.row + 1, value.start_point.column
                    )
                    or ()
                )
        return found

    def _property_values(self, sites):
        """The sites of the functions object literals give the properties
        defined at ``sites`` (a member of an interface or object type): a
        call of the property (``const { send } = useContext(Api);
        send(...)``, ``api.send(...)``) may run each value an object of the
        type holds (``const api: Api = { send }``, ``{ send: sendIt }``).
        A value that is a name (shorthand or not) is followed to its
        definition; a function written in the object is the member's own
        site."""
        key = tuple(sites)
        if key in self._assigned_values:
            return self._assigned_values[key]
        found = []
        for file, line, column, _ in self.indexed.references_to(sites):
            source = self.sources.get(file)
            if source is None:
                continue
            tree, content = source
            node = tree.root_node.named_descendant_for_point_range(
                (line - 1, column), (line - 1, column)
            )
            if node is None:
                continue
            holder = node.parent
            if (
                node.type == "property_identifier"
                and holder is not None
                and (
                    (
                        holder.type == "method_definition"
                        and holder.child_by_field_name("name") == node
                    )
                    or (
                        holder.type == "pair"
                        and holder.child_by_field_name("key") == node
                        and holder.child_by_field_name("value") is not None
                        and holder.child_by_field_name("value").type
                        in ("arrow_function", "function_expression")
                    )
                )
            ):
                # A function written in the object (``{ get(path) {...} }``,
                # ``{ get: (path) => ... }``): the member's own site.
                if (file, line, column) not in sites and (
                    file,
                    line,
                    column,
                ) not in found:
                    found.append((file, line, column))
                continue
            if node.type == "shorthand_property_identifier":
                named = node
            elif (
                node.type == "property_identifier"
                and holder is not None
                and holder.type == "pair"
                and holder.child_by_field_name("key") == node
            ):
                named = holder.child_by_field_name("value")
                if named is None or named.type != "identifier":
                    continue
            else:
                continue
            for value in (
                self.indexed.definition_sites(
                    file, named.start_point.row + 1, named.start_point.column
                )
                or ()
            ):
                if value not in sites and value not in found:
                    found.append(value)
        self._assigned_values[key] = tuple(found)
        return self._assigned_values[key]

    def _through_properties(self, sites, hops=4):
        """``sites`` and, for a site that names an object property (a
        destructured ``const { get } = make()`` or a shorthand ``return {
        get }``), the sites the index defines that property or value at, in
        turn: what ``get(...)`` calls after ``const { get } = make()``."""
        found, pending = list(sites), list(sites)
        for _ in range(hops):
            following = []
            for file, line, column in pending:
                source = self.sources.get(file)
                if source is None:
                    continue
                node = source[0].root_node.named_descendant_for_point_range(
                    (line - 1, column), (line - 1, column)
                )
                if node is None:
                    continue
                if (
                    node.parent is not None
                    and node.parent.type == "pair_pattern"
                    and node.parent.child_by_field_name("value") == node
                ):
                    # ``const { get: fetchIt } = make()``: the key names it.
                    node = node.parent.child_by_field_name("key")
                elif node.type not in (
                    "shorthand_property_identifier_pattern",
                    "shorthand_property_identifier",
                ):
                    continue
                if node is None:
                    continue
                at = (node.start_point.row + 1, node.start_point.column)
                for more in self.indexed.definition_sites(file, *at) or ():
                    if more not in found:
                        found.append(more)
                        following.append(more)
            if not following:
                break
            pending = following
        return tuple(found)

    def _only_implementation(self, caller, callee, site):
        """Whether ``site`` is the one method of the code a call through an
        interface or base class method can run: the index records it, and no
        other method outside the tests, as implementing or overriding what
        the call names. (Go's calls come from the call graph instead.)"""
        found = getattr(self.indexed, "implementation_sites", None)
        if found is None:
            return False
        implementations = found(
            caller, callee.start_point.row + 1, callee.start_point.column
        )
        if not implementations or site not in implementations:
            return False
        if caller in self.tests:
            return True
        return [s for s in implementations if s[0] not in self.tests] == [site]

    def _local_calls(self, file, function, depth):
        """Calls of a Go function literal its function binds to a name
        (``ping := func(subject string) {...}``): the calls of that name, in
        the function, that the binding reaches."""
        holder = function.parent
        if holder is None or holder.type != "expression_list":
            return []
        declaration = holder.parent
        if (
            declaration is None
            or declaration.type not in ("short_var_declaration", "var_spec")
            or len(holder.named_children) != 1
        ):
            return []
        names = declaration.child_by_field_name(
            "left" if declaration.type == "short_var_declaration" else "name"
        )
        if names is None:
            return []
        if names.type == "expression_list":
            names = names.named_children[0] if len(names.named_children) == 1 else None
        if names is None or names.type != "identifier":
            return []
        content = self.sources[file][1]
        name = text(names, content)
        folder = self._folder(file)
        scope = folder.scope_of(declaration)
        if scope is folder.root:
            return []
        found = []
        for node in _walk(scope):
            if node.type != "call_expression":
                continue
            callee = node.child_by_field_name("function")
            if callee is None or callee.type != "identifier":
                continue
            if text(callee, content) != name:
                continue
            bound = folder.binding(callee)
            if bound is None or bound[1] != function:
                continue
            arguments = self._arguments(node, file, {}, 0)
            if arguments is None:
                continue
            found.extend(self._expanded(file, node, arguments, depth))
        return found

    def _call_at(self, file, line, paren):
        """The Go call of ``file`` whose argument list opens at ``line``
        (1-based) and ``paren`` (0-based)."""
        if file not in self.sources:
            return None
        if self._by_paren is None:
            self._by_paren = {}
        if file not in self._by_paren:
            calls = {}
            for node in _walk(self.sources[file][0].root_node):
                if node.type == "call_expression":
                    arguments = node.child_by_field_name("arguments")
                    if arguments is not None:
                        calls[arguments.start_point] = node
            self._by_paren[file] = calls
        return self._by_paren[file].get((line - 1, paren))

    def _arguments(self, call, caller, index_of, start):
        """{parameter index: argument node} of a call, or None when an
        argument list it cannot place (a ``*args`` before the keyword) or an
        unknown keyword makes the mapping unsure."""
        arguments = call.child_by_field_name("arguments")
        if arguments is None or (
            arguments.type != "argument_list" and self.language in ("go", "python")
        ):
            return None
        if self.language not in ("go", "python"):
            if arguments.type != "arguments":
                return None
            placed = {}
            for index, argument in enumerate(
                a for a in arguments.named_children if a.type != "comment"
            ):
                if argument.type == "spread_element":
                    break  # f(...args): not one value per parameter
                placed[index] = argument
            return placed
        if self.language == "go":
            placed = {}
            for index, argument in enumerate(
                a for a in arguments.named_children if a.type != "comment"
            ):
                if argument.type == "variadic_argument":
                    break  # f(args...): not one value per parameter
                placed[index] = argument
            return placed
        content = self.sources[caller][1]
        placed, index = {}, start
        for argument in arguments.named_children:
            if argument.type == "comment":
                continue
            if argument.type == "keyword_argument":
                key = text(argument.child_by_field_name("name"), content)
                if key not in index_of:
                    continue  # absorbed by **kwargs
                placed[index_of[key]] = argument.child_by_field_name("value")
            elif argument.type in ("list_splat", "dictionary_splat"):
                break
            else:
                placed[index] = argument
                index += 1
        return placed

    def _expanded(self, caller, call, arguments, depth):
        """[({index: value}, "file:line")] for one call: its arguments folded
        in the calling file, and, for arguments built from the calling
        function's parameters, each set of values calls of that function
        give."""
        folder = self._folder(caller)
        indexes = sorted(arguments)
        where = f"{caller}:{call.start_point.row + 1}"

        methods = {}
        if self.language == "go" and self.argument_methods is not None:
            methods = (
                self.argument_methods(
                    caller, call.start_point.row + 1, call.start_point.column
                )
                or {}
            )

        def one(f, i):
            # A value passed with methods that return one string keeps
            # them: the callee may call them on its parameter.
            if i in methods:
                return Methods(f.evaluate(arguments[i]), methods[i])
            if self.language == "go":
                # A struct literal: its fields, which the callee reads.
                fields = f.go_struct(arguments[i])
                if fields is not None:
                    return fields
            return f.evaluate(arguments[i])

        def compute(f):
            return tuple(one(f, i) for i in indexes)

        def unknown(values):
            return any(PLACEHOLDER in v for v in values)

        outer = None
        if depth + 1 < _CALL_DEPTH:

            def outer(function, method=None, caller=caller):
                # JavaScript and TypeScript fold by (name, method node):
                # a method's own calls are followed.
                if self.language not in ("python", "go"):
                    if method is None:
                        return []
                    function = method
                return self.calls(
                    self.function_files.get(function.id, caller), function, depth + 1
                )

        results = []
        found = self._folded(folder, one, compute, outer, unknown, indexes)
        for values, calls in found:
            for named in calls or (where,):
                given = Arguments(zip(indexes, values))
                given.spread = self._spreads(call)
                results.append((given, named))
        return results

    def _spreads(self, call):
        """Whether a JavaScript or TypeScript call spreads a list into its
        arguments (``f(a, ...rest)``); True for other languages, whose
        arguments the folder does not count."""
        if self.language in ("go", "python"):
            return True
        arguments = call.child_by_field_name("arguments")
        return arguments is None or any(
            a.type == "spread_element" for a in arguments.named_children
        )

    @staticmethod
    def _folded(folder, one, compute, outer, unknown, indexes):
        """[(values, calls)] of ``fold_through_calls`` for a call's
        arguments. When they are built from parameters of more than one
        function (a wrapper passing its own parameter beside a field its
        constructor sets), which that folds no further, each argument is
        folded on its own, through the calls of the function it reads; the
        values are put together when at most one argument takes more than
        one value, else they stay as they were."""
        folder.parameters_seen = {}
        compute(folder)
        if outer is None or len(folder.parameters_seen) < 2:
            return fold_through_calls(folder, compute, outer, unknown)
        each = [
            fold_through_calls(
                folder,
                lambda f, i=i: one(f, i),
                outer,
                lambda value: PLACEHOLDER in value,
            )
            for i in indexes
        ]
        varying = [i for i, found in enumerate(each) if len(found) > 1]
        if len(varying) > 1:
            return fold_through_calls(folder, compute, outer, unknown)
        fixed = [found[0][0] for found in each]
        if not varying:
            calls = sorted({c for found in each for c in found[0][1]})
            return [(tuple(fixed), tuple(calls))]
        index = varying[0]
        return [
            (tuple(value if i == index else v for i, v in enumerate(fixed)), calls)
            for value, calls in each[index]
        ]
