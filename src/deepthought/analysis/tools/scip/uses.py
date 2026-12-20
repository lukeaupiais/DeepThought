"""What code uses besides calls, from the SCIP references the indexer records.

A call is one use of a declaration; code also names a type (an annotation, a
conversion, ``isinstance``), passes a function as a value (a handler, a
callback, an entry in a lookup table) and reads or writes a field. These
couple code as calls do and change with it, so each reference an index
records in a covered file that is not at a call site's name becomes a use,
and so does a call site's name when what is called is a field or a
module-level value, not a declaration (``Session()`` where ``export const
Session = createDecorator(...)``):

| Edge | Target |
|---|---|
| ``USES_TYPE`` | a parsed class, struct, interface, type alias or enum |
| ``REFERENCES_FUNCTION`` | a parsed function or method, not called there |
| ``READS_FIELD``, ``WRITES_FIELD`` | a field: a term the index defines on a type (``T#name.``) |
| ``READS_VALUE``, ``WRITES_VALUE`` | a module-level value: a term the index defines outside any type or function (``path/name.``) |
| ``COPIES_FIELD`` | from a field to a field: a write of the target whose assigned value is a read of the source (``dto.Name = row.Name``, ``T{Name: row.Name}``), see ``_Copies`` |

The source is the innermost parsed declaration around the reference, or its
file. Targets are read back from the index's definitions as calls are
(``deepthought.analysis.tools.scip.calls``). Fields are not parsed
declarations: each field the index defines inside a parsed type becomes a
``Field`` of that type. Whether a field use writes is read from the syntax
around it (the indexers mark every reference ``ReadAccess`` or nothing): the
target of an assignment, augmented assignment, ``++``/``--``, ``del``, or a Go
keyed composite literal element. Module-level values (a TypeScript or
JavaScript ``const``, ``let`` or ``var``, a Python module assignment, a Go
package ``var`` or ``const``) are not parsed declarations either: each such
term the index defines, where no parsed declaration (a function held in a
``const``) is named, becomes a ``Value`` of its file. Uses of one kind from one
source to one target are one edge, with the first site and the number of sites.
A field or module-value read a branch tests carries ``decides`` (the
strongest of its sites, ``_Decides``), as a call whose answer a branch tests
does.
References in import statements are left to the import edges, the bases a class
declaration names to its INHERITS_FROM edges, and local variables have no
declaration to link.
"""

import re
from collections import OrderedDict, defaultdict
from dataclasses import dataclass
from pathlib import PurePosixPath

from deepthought.core.models import AnalysisResult
from .calls import _declaration, _IndexView, _key, _Lines, _to_index, _to_utf8
from deepthought.analysis.tools.tree_sitter.syntax import (
    LANGUAGES,
    make_parser,
    parse_source,
    script_source,
)

USES_TYPE = "USES_TYPE"
REFERENCES_FUNCTION = "REFERENCES_FUNCTION"
READS_FIELD = "READS_FIELD"
WRITES_FIELD = "WRITES_FIELD"
# SCIP occurrence roles.
_WRITE_ACCESS = 4
_READ_ACCESS = 8
READS_VALUE = "READS_VALUE"
WRITES_VALUE = "WRITES_VALUE"
COPIES_FIELD = "COPIES_FIELD"
# A member a keyed entry gives a function value to (``onSubmit={save}``):
# a call of the member can run the function, as an interface method's call
# runs an implementation.
DISPATCHES_TO = "DISPATCHES_TO"

RULES = {
    USES_TYPE: "scip.use-type",
    REFERENCES_FUNCTION: "scip.use-function-value",
    READS_FIELD: "scip.use-field-read",
    WRITES_FIELD: "scip.use-field-write",
    READS_VALUE: "scip.use-value-read",
    WRITES_VALUE: "scip.use-value-write",
    COPIES_FIELD: "scip.use-field-copy",
    DISPATCHES_TO: "scip.callback-member",
}
FIELD_RULE = "scip.field-definition"

TYPE_KINDS = frozenset(
    {"Class", "Struct", "Interface", "Type", "TypeAlias", "Enum", "Trait"}
)
FUNCTION_KINDS = frozenset({"Function", "Method"})
VALUE_RULE = "scip.value-definition"

# A term defined on a type: ``...Type#name.``, not a method (``name().``).
# A member of a type, or of the object type a type alias names
# (``Alias#typeLiteral0:name.``, as scip-typescript names an anonymous
# object type).
_FIELD = re.compile(r"#(?:typeLiteral\d+:)?(`[^`]+`|[^#./()`:\s]+)\.$")
# A member of a type written in place as another member's type: its symbol
# names the path of members down to it. scip-typescript writes the members
# of an object type literal (or an object literal) under the member holding
# it (``Type#meta.typeLiteral0:label.``); scip-go names an anonymous struct
# by a digest of its shape (``Type#$anon_3f9e#Label.``), declared right
# after the member it is the type of.
_MEMBER_PATH = re.compile(r"#((?:(?:typeLiteral\d+:)?(?:`[^`]+`|[^#./()`:\s]+)\.)+)$")
_PATH_TERM = re.compile(r"(?:typeLiteral\d+:)?(`[^`]+`|[^#./()`:\s]+)\.")
_ANONYMOUS_TYPE = re.compile(r"\$anon_[0-9a-f]+#")
_DIRECT_MEMBER = re.compile(r"^(.*#)(`[^`]+`|[^#./()`:\s]+)\.$")


class _MemberMatch:
    """A member's name and where its type's ``#`` stands in its symbol, as
    a match of ``_FIELD`` gives them."""

    def __init__(self, start, name):
        self._start, self._name = start, name

    def start(self):
        return self._start

    def group(self, _):
        return self._name
# A TypeScript constructor parameter property (``constructor(private x: T)``):
# the index names it as the constructor's parameter (``#`<constructor>`().(x)``)
# though the class holds it as a field, read as ``this.x`` by its members.
_PARAMETER = re.compile(r"#`<constructor>`\(\)\.\((`[^`]+`|[^()`\s]+)\)$")
# What makes a constructor parameter a property: an accessibility modifier
# or readonly written before its name (TypeScript's own rule).
_PROPERTY_MODIFIER = re.compile(
    rb"(?:^|[\s(,)])(?:public|private|protected|readonly)\s"
)
# A term defined in a namespace (a package, module or file) and nothing
# else: ``...`pkg`/name.``, not a member, method, parameter or type.
_VALUE = re.compile(
    r"^(?:(?:`(?:[^`]|``)+`|[^`/#.:()\[\]!\s]+)/)+(`[^`]+`|[^#./()`\s]+)\.$"
)


@dataclass(frozen=True)
class Field:
    """A field the index defines inside a parsed type."""

    id: str
    file: str
    owner_id: str
    name: str
    line: int
    column: int
    native_id: str
    producer: tuple
    # A constructor parameter property: its constructor sets it.
    parameter: bool = False
    # The members down to it from its type, when it is a member of a type
    # written in place as a member's type (``meta`` of ``meta.label``).
    within: tuple = ()


@dataclass(frozen=True)
class Value:
    """A module-level value the index defines: a term in a namespace."""

    id: str
    file: str
    name: str
    line: int
    column: int
    native_id: str
    producer: tuple


# At most this many lines of a use's sites are kept.
_LINES = 50


@dataclass(frozen=True)
class Use:
    kind: str
    file: str
    source_id: str | None  # None: the file itself
    target_id: str  # a parsed declaration, or a Field id
    line: int
    column: int
    sites: int
    producer: tuple
    # The lines of its sites, at most _LINES of them.
    lines: tuple = ()
    # REFERENCES_FUNCTION: a site returns the function's value (``_Returns``).
    returned: bool = False
    # READS_FIELD, READS_VALUE: the strongest way a site's branch tests the
    # value read (``_Decides``), or None, and the statement the first
    # stopping branch leaves by (``result_use.tested``).
    decides: str | None = None
    stops_with: str | None = None
    # WRITES_FIELD: the sites that assign a null literal (``None``, ``nil``,
    # ``null``, ``undefined``): they leave the field without a value.
    empty_sites: int = 0

    @property
    def rule_id(self):
        return RULES[self.kind]


def _language(file):
    suffix = PurePosixPath(file).suffix
    for language, (suffixes, _, _) in LANGUAGES.items():
        if suffix in suffixes and language in {
            "python",
            "typescript",
            "javascript",
            "go",
        }:
            return language
    return None


class _Writes:
    """Whether a name written at a position is assigned to, from the file's
    syntax tree."""

    _ASSIGNMENTS = {
        "python": {"assignment": "left", "augmented_assignment": "left"},
        "typescript": {
            "assignment_expression": "left",
            "augmented_assignment_expression": "left",
        },
        # A Go send (`h.queue <- v`) puts a value in the channel its target
        # holds: the code taking from that channel (`<-h.queue`, which reads
        # it) gets the value, as the readers of an assigned field do.
        "go": {"assignment_statement": "left", "send_statement": "channel"},
    }
    _ASSIGNMENTS["javascript"] = _ASSIGNMENTS["typescript"]
    # Wrappers of an assignment target: `a.b`, `a.b[i]`, `(a.b)`, `a, b = ...`.
    _CHAINS = {
        "attribute",
        "member_expression",
        "selector_expression",
        "subscript",
        "subscript_expression",
        "index_expression",
        "parenthesized_expression",
        "pattern_list",
        "tuple_pattern",
        "expression_list",
        "non_null_expression",
    }

    _MEMBERS = {
        "attribute": "attribute",
        "member_expression": "property",
        "selector_expression": "field",
    }

    # Syntax trees kept: a binder reads an index's references file by
    # file, so the last few trees serve it; keeping every file's tree held
    # gigabytes on a large repository.
    _KEPT = 16

    def __init__(self, root, shared=None):
        """``shared``: another reader whose parsed trees this one reuses."""
        if shared is None:
            self.root, self.trees, self.parsers = root, OrderedDict(), {}
            self.sources = {}
        else:
            self.root, self.trees, self.parsers = root, shared.trees, shared.parsers
            self.sources = shared.sources

    def _tree(self, file):
        if file in self.trees:
            self.trees.move_to_end(file)
        else:
            language = _language(file)
            tree = content = None
            if language is not None:
                try:
                    # A Vue component is read as its script blocks.
                    suffix, content = script_source(
                        file, (self.root / file).read_bytes()
                    )
                    key = (language, suffix == ".tsx")
                    if key not in self.parsers:
                        self.parsers[key] = make_parser(language, suffix)
                    tree = parse_source(self.parsers[key], language, suffix, content)
                except (OSError, ImportError, ValueError):
                    tree = None
            self.trees[file] = (language, tree)
            self.sources[file] = content if tree is not None else None
            while len(self.trees) > self._KEPT:
                dropped, _ = self.trees.popitem(last=False)
                self.sources.pop(dropped, None)
        return self.trees[file]

    def __call__(self, file, line, column):
        language, tree = self._tree(file)
        if tree is None:
            return False
        point = (line - 1, column)
        node = tree.root_node.named_descendant_for_point_range(point, point)
        if node is None:
            return False
        assignments = self._ASSIGNMENTS.get(language, {})
        child = node
        while child.parent is not None:
            parent = child.parent
            if parent.type in assignments:
                return parent.child_by_field_name(assignments[parent.type]) == child
            if parent.type in {"update_expression", "inc_statement", "dec_statement"}:
                return True
            if parent.type == "delete_statement":
                return True
            if language in ("typescript", "javascript"):
                # `{postId: v}`, `{postId}` and `<Item postId={v} />`: the
                # key names the field the object (a component's props for
                # a JSX element) is built with, as a Go keyed element does.
                if parent.type == "pair":
                    return parent.child_by_field_name("key") == child and (
                        child.type in {"property_identifier", "string"}
                    )
                if parent.type == "object" and child.type == (
                    "shorthand_property_identifier"
                ):
                    return True
                if parent.type == "jsx_attribute":
                    return parent.named_children[:1] == [child] and (
                        child.type == "property_identifier"
                    )
            if language == "go" and parent.type in {"keyed_element", "literal_element"}:
                # `T{Field: v}`: the key names the field written. A map
                # literal's key (`{k.ID: v}`) is an expression it reads.
                element = parent if parent.type == "literal_element" else child
                keyed = element.parent
                return (
                    keyed is not None
                    and keyed.type == "keyed_element"
                    and keyed.named_children[:1] == [element]
                    and child.type in {"identifier", "field_identifier"}
                )
            if parent.type not in self._CHAINS:
                return False
            # In `a.b = 1` the write is to b, the last name, not to a.
            member = self._MEMBERS.get(parent.type)
            if member is not None and parent.child_by_field_name(member) != child:
                return False
            # Only the object side of `a.b` and the indexed side of `a[i]`
            # carry the write to the name: `x[a.b] = 1` writes x, not b.
            if parent.type in {"subscript", "subscript_expression", "index_expression"}:
                value = parent.child_by_field_name(
                    "value" if language == "python" else "object"
                ) or (parent.named_children[0] if parent.named_children else None)
                if value != child:
                    return False
            child = parent
        return False


    def object_key(self, file, line, column):
        """Whether the position is the key of a JavaScript or TypeScript
        object literal property (``{postId: v}``, ``{postId}``)."""
        language, tree = self._tree(file)
        if tree is None or language not in ("typescript", "javascript"):
            return False
        point = (line - 1, column)
        node = tree.root_node.named_descendant_for_point_range(point, point)
        parent = node.parent if node is not None else None
        if parent is None:
            return False
        if parent.type == "pair":
            return parent.child_by_field_name("key") == node
        return parent.type == "object" and node.type == "shorthand_property_identifier"


class _Copies(_Writes):
    """Where the value written at a position is read from: the position
    (line, UTF-8 column) of the last name of the assigned value when that
    value is a member access (``row.name``, ``row?.name``), possibly in
    parentheses, awaited or asserted (``x!``, ``x as T``, ``x.(T)``); else
    None. A call's result is not a copy, even of a one-argument call: a
    constructor (``Stub(self.channel)``) makes a new value, and a
    conversion cannot be told from one by syntax. The write is an assignment's target
    (paired by position with the right side's values when both are lists)
    or a Go composite literal element's key."""

    _LISTS = {"expression_list", "pattern_list", "tuple_pattern", "tuple"}
    _WRAPS = {
        "parenthesized_expression",
        "await_expression",
        "await",
        "non_null_expression",
        "as_expression",
        "satisfies_expression",
        "type_assertion_expression",
    }
    _ACCESS = {
        "attribute": "attribute",
        "member_expression": "property",
        "selector_expression": "field",
    }

    def _value(self, node):
        """The assigned value the write at ``node`` takes, or None."""
        child, item = node, None
        while child.parent is not None:
            parent = child.parent
            if parent.type in {
                "assignment",
                "assignment_expression",
                "assignment_statement",
            }:
                left = parent.child_by_field_name("left")
                right = parent.child_by_field_name("right")
                if left is None or right is None or child != left:
                    return None
                if left.type not in self._LISTS:
                    return right
                # a, b = x, y: the target's own value, by position.
                targets, values = left.named_children, right.named_children
                if (
                    item in targets
                    and right.type in self._LISTS
                    and len(targets) == len(values)
                ):
                    return values[targets.index(item)]
                return None
            if parent.type == "keyed_element":
                element = parent.named_children
                if (
                    len(element) == 2
                    and child == element[0]
                    and node.parent in (parent, child)
                ):
                    value = element[1]
                    if value.type == "literal_element" and value.named_children:
                        value = value.named_children[0]
                    return value
                return None
            if parent.type == "literal_element":
                child = parent
                continue
            if parent.type not in self._CHAINS:
                return None
            if parent.type in self._LISTS:
                item = child
            child = parent
        return None

    _NULLS = {"none", "nil", "null", "undefined"}

    def empty(self, file, line, column):
        """Whether the write at the position assigns a null literal."""
        value = self._assigned(file, line, column)
        return value is not None and value.type in self._NULLS

    def _assigned(self, file, line, column):
        language, tree = self._tree(file)
        if tree is None:
            return None
        point = (line - 1, column)
        node = tree.root_node.named_descendant_for_point_range(point, point)
        if node is None:
            return None
        value = self._value(node)
        for _ in range(8):
            if value is None:
                return None
            if value.type in self._WRAPS and value.named_children:
                value = value.named_children[0]
                continue
            break
        return value

    def __call__(self, file, line, column):
        value = self._assigned(file, line, column)
        member = self._ACCESS.get(value.type) if value is not None else None
        if member is None:
            return None
        name = value.child_by_field_name(member)
        if name is None:
            return None
        return name.start_point[0] + 1, name.start_point[1]


# The standard collections' methods that store an argument in the receiver:
# a JavaScript Map's or Set's set/add, an Array's push/unshift; a Python
# dict's (or mutable mapping's) setdefault/update, a list's (mutable
# sequence's) append/insert/extend, a set's add, a deque's
# append/appendleft. Go stores with an index assignment or the
# builtin append, which are syntax.
_STORING = re.compile(
    r"^scip-typescript npm typescript \S+ \S*/"
    r"(?:(?:Weak)?Map#set|(?:Weak)?Set#add|Array#(?:push|unshift))\(\)\.$"
    r"|^scip-python python python-stdlib \S+ \S*/"
    r"(?:(?:dict|MutableMapping)#(?:setdefault|update)"
    r"|(?:list|MutableSequence)#(?:append|insert|extend)"
    r"|(?:set|MutableSet)#add|deque#(?:append|appendleft))\(\)\.$"
)


class _Puts(_Writes):
    """The position (line, UTF-8 column) of the method name when a field
    named at a position is the receiver of a method call with arguments
    (``this.items.next(v)``), else None: whether the call puts its value
    into the object the field holds is the called method's declaration's
    to say (``_PutsValue``)."""

    def __call__(self, file, line, column):
        language, tree = self._tree(file)
        if tree is None or language not in ("typescript", "javascript"):
            return None
        point = (line - 1, column)
        node = tree.root_node.named_descendant_for_point_range(point, point)
        if node is None or node.type not in ("property_identifier", "identifier"):
            return None
        access = node.parent
        if access is not None and access.type == "member_expression":
            if access.child_by_field_name("property") != node:
                return None
        else:
            access = node
        receiver = access
        while receiver.parent is not None and receiver.parent.type in (
            "non_null_expression",
            "parenthesized_expression",
        ):
            receiver = receiver.parent
        method = receiver.parent
        if method is None or method.type != "member_expression":
            return None
        if method.child_by_field_name("object") != receiver:
            return None
        call = method.parent
        if call is None or call.type != "call_expression":
            return None
        if call.child_by_field_name("function") != method:
            return None
        arguments = call.child_by_field_name("arguments")
        if arguments is None or not arguments.named_children:
            return None
        name = method.child_by_field_name("property")
        if name is None:
            return None
        return (name.start_point.row + 1, name.start_point.column)


# A scip-typescript method symbol: package, version, the declaring file's
# path (names with dots in backticks), the declaring type and the method.
_TS_METHOD = re.compile(
    r"^scip-typescript npm (\S+) \S+ ((?:[^/ ]+/)*)`?([^/`]+)`?/(\w+)#(\w+)\(\)\.$"
)


def put_methods(parsed, root):
    """The scip-typescript method symbols an index references that put
    their argument into the object they are called on (``_PutsValue``),
    read while the packages are installed under ``root`` (the copy of the
    workspace they were installed into, when the workspace had none): the
    receipt keeps them, as the copy is gone when the uses are bound."""
    from pathlib import Path

    puts_value = _PutsValue(Path(root))
    found = set()
    for document in parsed.documents:
        for occurrence in document.occurrences:
            symbol = occurrence.symbol
            if symbol not in found and puts_value(symbol, document.relative_path):
                found.add(symbol)
    return sorted(found)


class _PutsValue:
    """Whether a method a scip-typescript symbol names puts its argument
    into the object it is called on: the type declaring it (in the
    repository or a package under node_modules) takes a type parameter,
    the method's first parameter has exactly that type, and it returns
    void, as a stream's ``next(value: T): void`` or a signal's
    ``set(value: T): void`` does. The compiler's declaration file decides,
    not the method's name: a collection's ``push`` returns a number and
    ``indexOf`` reads, so neither counts. An index whose receipt kept the
    answers (``put_methods``, read where the packages were installed)
    answers from them."""

    def __init__(self, root):
        self.root, self.found, self.parser = root, {}, None

    def _package(self, package, near):
        directory = (self.root / near).parent
        while True:
            candidate = directory / "node_modules" / package
            if candidate.is_dir():
                return candidate
            if directory == self.root or directory == directory.parent:
                return None
            directory = directory.parent

    def __call__(self, symbol, near):
        match = _TS_METHOD.match(symbol)
        if match is None:
            return False
        package, folders, name, owner, method = match.groups()
        key = (package, folders, name, owner, method)
        if key in self.found:
            return self.found[key]
        found = False
        base = self.root if package == "." else self._package(package, near)
        path = None if base is None else base / folders / name
        if path is not None and path.is_file():
            try:
                found = self._declares(path.read_bytes(), owner, method)
            except (OSError, ValueError):
                found = False
        self.found[key] = found
        return found

    def _declares(self, content, owner, method):
        if self.parser is None:
            self.parser = make_parser("typescript", ".ts")
        tree = parse_source(self.parser, "typescript", ".ts", content)
        text = lambda n: content[n.start_byte : n.end_byte].decode("utf-8")  # noqa: E731
        stack = [tree.root_node]
        while stack:
            node = stack.pop()
            stack.extend(node.named_children)
            if node.type not in (
                "class_declaration",
                "abstract_class_declaration",
                "interface_declaration",
            ):
                continue
            named = node.child_by_field_name("name")
            if named is None or text(named) != owner:
                continue
            parameters = node.child_by_field_name("type_parameters")
            generic = {
                text(p.child_by_field_name("name"))
                for p in (parameters.named_children if parameters else ())
                if p.child_by_field_name("name") is not None
            }
            if not generic:
                return False
            body = node.child_by_field_name("body")
            for member in body.named_children if body is not None else ():
                if member.type not in ("method_signature", "method_definition"):
                    continue
                called = member.child_by_field_name("name")
                if called is None or text(called) != method:
                    continue
                returned = member.child_by_field_name("return_type")
                if returned is None or text(returned).lstrip(": ").strip() != "void":
                    continue
                listed = member.child_by_field_name("parameters")
                first = (
                    listed.named_children[0]
                    if listed and listed.named_children
                    else None
                )
                kind = first.child_by_field_name("type") if first is not None else None
                if kind is not None and text(kind).lstrip(": ").strip() in generic:
                    return True
            return False
        return False


class _Holders(_Writes):
    """Where a function or type named at a position is stored into a
    container: an argument of a standard collection's storing method on the
    container (``handlers.set(k, f)``, ``registry.append(f)``), of Go's
    builtin append (``handlers = append(handlers, f)``), or the value
    assigned to an element or member of it (``handlers[k] = f``,
    ``handlers.k = f``), directly or inside a literal (``{name: k, run:
    f}``). Each is ``(kind, container name position, method name position or
    None)``, positions as (line, UTF-8 column)."""

    _NAMES = {
        "identifier",
        "property_identifier",
        "field_identifier",
        "type_identifier",
        "shorthand_property_identifier",
    }
    _MEMBER = {
        "attribute": ("object", "attribute"),
        "member_expression": ("object", "property"),
        "selector_expression": ("operand", "field"),
    }
    _ELEMENT = {
        "subscript": "value",
        "subscript_expression": "object",
        "index_expression": "operand",
    }
    # Literal parts a stored value can sit in.
    _LITERALS = {
        "pair",
        "dictionary",
        "object",
        "array",
        "list",
        "tuple",
        "set",
        "keyed_element",
        "literal_element",
        "literal_value",
        "composite_literal",
        "keyword_argument",
        "parenthesized_expression",
    }
    _ARGUMENTS = {"arguments", "argument_list"}
    _ASSIGNED = {
        "assignment": "right",
        "assignment_expression": "right",
        "assignment_statement": "right",
    }

    def _name(self, node):
        """The node of the last name an expression is written with."""
        if node is None:
            return None
        if node.type in self._NAMES:
            return node
        member = self._MEMBER.get(node.type)
        if member is not None:
            return node.child_by_field_name(member[1])
        return None

    def _at(self, node):
        return node.start_point[0] + 1, node.start_point[1]

    def __call__(self, file, line, column):
        language, tree = self._tree(file)
        if tree is None:
            return []
        point = (line - 1, column)
        node = tree.root_node.named_descendant_for_point_range(point, point)
        if node is None:
            return []
        # `pkg.f`: the stored expression is the qualified name.
        while (
            node.parent is not None
            and node.parent.type in self._MEMBER
            and node.parent.child_by_field_name(self._MEMBER[node.parent.type][1])
            == node
        ):
            node = node.parent
        while node.parent is not None and node.parent.type in self._LITERALS:
            node = node.parent
        # Go's right side is an expression list.
        if node.parent is not None and node.parent.type == "expression_list":
            node = node.parent
        parent = node.parent
        if parent is None:
            return []
        found = []
        if parent.type in self._ARGUMENTS and parent.parent is not None:
            function = parent.parent.child_by_field_name("function")
            member = self._MEMBER.get(function.type) if function is not None else None
            if member is not None:
                receiver = self._name(function.child_by_field_name(member[0]))
                method = function.child_by_field_name(member[1])
                if receiver is not None and method is not None:
                    found.append(("store", self._at(receiver), self._at(method)))
            elif (
                language == "go"
                and function is not None
                and function.type == "identifier"
                and function.text == b"append"
                and parent.named_children[:1] != [node]
            ):
                receiver = self._name(parent.named_children[0])
                if receiver is not None:
                    found.append(("append", self._at(receiver), None))
        elif (
            parent.type in self._ASSIGNED
            and parent.child_by_field_name(self._ASSIGNED[parent.type]) == node
        ):
            left = parent.child_by_field_name("left")
            if left is not None and left.type == "expression_list":
                left = left.named_children[0] if left.named_children else None
            if left is not None and left.type in self._ELEMENT:
                receiver = self._name(
                    left.child_by_field_name(self._ELEMENT[left.type])
                    or (left.named_children[0] if left.named_children else None)
                )
                if receiver is not None:
                    found.append(("element", self._at(receiver), None))
            elif left is not None and left.type in self._MEMBER:
                receiver = self._name(
                    left.child_by_field_name(self._MEMBER[left.type][0])
                )
                if receiver is not None:
                    found.append(("member", self._at(receiver), None))
        return found


class _Keyed(_Holders):
    """Where a function value named at a position is the whole value of a
    keyed entry that gives a member its value: a JSX attribute
    (``onSubmit={save}``), an object literal property (``{onSubmit: save}``,
    ``{save}``), a Go keyed composite literal element (``T{OnSubmit:
    save}``) or a Python keyword argument (``Button(on_click=save)``). The
    position of the key, (line, UTF-8 column); None elsewhere."""

    # Wrappers a value keeps its meaning through: `(f)`, `f!`, `f as T`.
    _THROUGH = {
        "parenthesized_expression",
        "non_null_expression",
        "as_expression",
        "satisfies_expression",
    }

    def __call__(self, file, line, column):
        language, tree = self._tree(file)
        if tree is None:
            return None
        point = (line - 1, column)
        node = tree.root_node.named_descendant_for_point_range(point, point)
        if node is None:
            return None
        if node.type == "shorthand_property_identifier":
            # `{save}`: one name is both the key and the value.
            return self._at(node)
        # The whole value: `save`, `this.save`, `handlers.save`.
        value = node
        while value.parent is not None:
            parent = value.parent
            if self._name(parent) == value or parent.type in self._THROUGH:
                value = parent
                continue
            break
        parent = value.parent
        if parent is None:
            return None
        if parent.type == "jsx_expression":
            attribute = parent.parent
            if attribute is not None and attribute.type == "jsx_attribute":
                key = attribute.named_children[0] if attribute.named_children else None
                if key is not None and key.type == "property_identifier":
                    return self._at(key)
            return None
        if parent.type in ("pair", "keyword_argument"):
            if parent.child_by_field_name("value") != value:
                return None
            key = parent.child_by_field_name("key" if parent.type == "pair" else "name")
            if key is not None and key.type in ("property_identifier", "identifier"):
                return self._at(key)
            return None
        if parent.type == "literal_element":
            keyed = parent.parent
            if (
                keyed is not None
                and keyed.type == "keyed_element"
                and len(keyed.named_children) == 2
                and keyed.named_children[1] == parent
            ):
                key = keyed.named_children[0]
                if key.type == "literal_element" and key.named_children:
                    key = key.named_children[0]
                if key.type in ("field_identifier", "identifier"):
                    return self._at(key)
        return None


class _Returns(_Holders):
    """Whether the value of a function named at a position is returned by
    the code naming it: the name, or an expression built from it (a call it
    is passed to, a literal holding it, a method chained on that call), is
    the value of a return statement or of an arrow function's expression
    body (``return wrap(f)``, ``() => bind({run: f})``). The callers of such
    code receive the function, so they depend on it; code that only hands
    it to a call whose value it drops (a registration) does not pass it on
    to its own callers."""

    _WRAPPERS = {
        "parenthesized_expression",
        "await_expression",
        "await",
        "non_null_expression",
        "as_expression",
        "satisfies_expression",
        "type_assertion",
        "expression_list",
    }
    _CALLS = {"call_expression", "call"}

    def __call__(self, file, line, column):
        language, tree = self._tree(file)
        if tree is None:
            return False
        point = (line - 1, column)
        node = tree.root_node.named_descendant_for_point_range(point, point)
        if node is None:
            return False
        # Whether ``node`` is a member chained on a call holding the name.
        chained = False
        while node.parent is not None:
            parent = node.parent
            member = self._MEMBER.get(parent.type)
            if member is not None:
                # `pkg.f`, or a method chained on a call holding it.
                if parent.child_by_field_name(member[1]) == node:
                    node, chained = parent, False
                    continue
                if (
                    node.type in self._CALLS
                    and parent.child_by_field_name(member[0]) == node
                ):
                    node, chained = parent, True
                    continue
                return False
            if parent.type in self._LITERALS or parent.type in self._WRAPPERS:
                node, chained = parent, False
                continue
            if parent.type in self._ARGUMENTS and parent.parent is not None:
                node, chained = parent.parent, False
                continue
            if (
                parent.type in self._CALLS
                and parent.child_by_field_name("function") == node
            ):
                if not chained:
                    # The name is called there, not passed.
                    return False
                node, chained = parent, False
                continue
            if parent.type in {"return_statement", "return"}:
                return True
            if parent.type == "arrow_function":
                return parent.child_by_field_name("body") == node
            return False
        return False


class _Decides(_Writes):
    """(``Use.decides``, ``Use.stops_with``) of a field or module value
    read at a position: the value read, or a name it is assigned to, is in
    the condition of an if, a loop, a conditional expression or an
    assertion, as ``CALLS.decides`` says of a call's answer
    (``tree_sitter.result_use.decides``): "answer" or "failure" (compared
    with nothing), ":stops" when a branch it decides leaves the
    declaration, with the statement it leaves by. (None, None) when no
    branch tests it."""

    # The member a chain reads (`a.b`: b), and the side of a chain that
    # carries the value read on (`a.b.c`, `a.b[i]`: a.b).
    _OBJECTS = {
        "attribute": "object",
        "member_expression": "object",
        "selector_expression": "operand",
        "subscript": "value",
        "subscript_expression": "object",
        "index_expression": "operand",
    }

    def __init__(self, root, shared=None):
        super().__init__(root, shared)
        self.conditions = OrderedDict()

    def __call__(self, file, line, column):
        from deepthought.analysis.tools.tree_sitter.result_use import tested

        language, tree = self._tree(file)
        content = self.sources.get(file)
        if tree is None or content is None:
            return None, None
        point = (line - 1, column)
        node = tree.root_node.named_descendant_for_point_range(point, point)
        if node is None:
            return None, None
        member = self._MEMBERS.get(node.parent.type) if node.parent else None
        if member is not None and node.parent.child_by_field_name(member) == node:
            node = node.parent
        # `a.b.c`, `a.b[i]`: the value the field holds is read on.
        while node.parent is not None:
            side = self._OBJECTS.get(node.parent.type)
            if side is None or node.parent.child_by_field_name(side) != node:
                break
            node = node.parent
        # Each declaration's conditions, kept with the tree they were read
        # from (a tree parsed again has other nodes).
        held = self.conditions.get(file)
        if held is None or held[0] is not tree:
            held = self.conditions[file] = (tree, {})
            while len(self.conditions) > self._KEPT:
                self.conditions.popitem(last=False)
        return tested(node, content, go=language == "go", cache=held[1])


# How strongly a site decides, to keep the strongest of a use's sites.
_DECIDES_RANK = {None: 0, "failure": 1, "answer": 2, "failure:stops": 3}
_DECIDES_RANK["answer:stops"] = 4


def _stronger(a, b):
    """The stronger of two (decides, stops_with) pairs, the first on a tie."""
    a, b = a or (None, None), b or (None, None)
    return a if _DECIDES_RANK.get(a[0], 0) >= _DECIDES_RANK.get(b[0], 0) else b


def bind_uses(result: AnalysisResult, indexes, root):
    """The uses (``Use``), fields (``Field``) and module-level values
    (``Value``) that ``indexes`` (pairs of
    an ingested SCIP index and its receipt digest, as ``bind_calls`` takes
    them) give the declarations of ``result``; ``root`` holds the sources."""
    from pathlib import Path

    from deepthought.analysis.tools.tree_sitter.syntax import identifier

    root = Path(root)
    lines = _Lines(root)
    in_file = defaultdict(list)
    for d in result.definitions:
        in_file[d.file].append(d)
    covering, shared_by_indexer, views = {}, {}, []
    for index, receipt in indexes:
        tool = next(
            (f"{n}@{v}" for n, v in index.analyzer_versions if n.startswith("scip-")),
            "scip",
        )
        view = _IndexView(index, tool, receipt)
        shared = shared_by_indexer.setdefault(tool.split("@", 1)[0], defaultdict(list))
        for key, found in view.definitions.items():
            shared[key].extend(found)
        view.definitions = shared
        views.append((index, view))
        for coverage in index.coverage:
            covering.setdefault(coverage.file, view)
    # A call's name is the call's use.
    called = {(s.file, *s.callee_at) for s in result.call_sites if s.callee_at}
    named = set()
    for d in result.definitions:
        name = d.symbol.rsplit(".", 1)[-1].encode()
        at = lines.get(d.file, d.line).find(name, d.column)
        if at >= 0:
            named.add((d.file, d.line, at))
    imports = defaultdict(list)
    for item in result.imports:
        imports[item.file].append((item.line, item.end_line))
    # A base a class declaration names is its INHERITS_FROM edge's. Its type
    # arguments (``Base<E>``, ``Base[E]``) are the class's uses: the class
    # binds them, as a field's declared type is the field's.
    bases = defaultdict(list)
    for base in result.supertypes:
        end = (base.end_line, base.end_column)
        name = base.name.encode()
        if lines.get(base.file, base.line)[base.column :].startswith(name):
            end = (base.line, base.column + len(name))
        bases[base.file].append(((base.line, base.column), end))

    # Many references name the same SCIP definition; its parsed declaration
    # is looked up once. The definition is kept so its id stays its own.
    declarations = {}

    def declaration(scip, view):
        key = (id(scip), view.encoding(scip))
        found = declarations.get(key)
        if found is None:
            found = (scip, _declaration(scip, view, lines, in_file))
            declarations[key] = found
        return found[1]

    # The declarations of a file whose lines hold a line, in file order:
    # references on one line share them.
    on_line = {}

    def innermost(file, line, column, kinds=None):
        point = (line, column)
        spanning = on_line.get((file, line))
        if spanning is None:
            if len(on_line) > 100_000:
                on_line.clear()
            spanning = on_line[(file, line)] = [
                d for d in in_file.get(file, ()) if d.line <= line <= d.end_line
            ]
        holding = [
            d
            for d in spanning
            if (d.line, d.column) <= point <= (d.end_line, d.end_column)
            and (kinds is None or d.kind in kinds)
        ]
        return min(
            holding,
            key=lambda d: (d.end_line - d.line, d.end_column - d.column, d.id),
            default=None,
        )

    fields = {}
    # Per view: {symbol up to a member's name: [direct member definitions]}.
    members_by_prefix = {}

    def anonymous_within(scip, view):
        """The members down to a member of an anonymous type from the named
        type holding it: the member the anonymous type follows (the last
        member of the enclosing type declared before it in the file), and
        that member's own path. None when no member is declared before."""
        native = scip.native_id
        anonymous = list(_ANONYMOUS_TYPE.finditer(native))[-1]
        prefix = native[: anonymous.start()]
        grouped = members_by_prefix.get(id(view))
        if grouped is None:
            grouped = members_by_prefix[id(view)] = defaultdict(list)
            for key, found in view.definitions.items():
                direct = _DIRECT_MEMBER.match(key[0]) if len(key) == 1 else None
                if direct is not None and isinstance(key[0], str):
                    grouped[direct.group(1)].extend(found)
        point = (scip.line, scip.column)
        before = [
            d
            for d in grouped.get(prefix, ())
            if d.file == scip.file and (d.line, d.column) < point
        ]
        if not before:
            return None
        parent = max(before, key=lambda d: (d.line, d.column))
        name = member_name(_DIRECT_MEMBER.match(parent.native_id).group(2).strip("`"))
        if _ANONYMOUS_TYPE.search(prefix):
            up = anonymous_within(parent, view)
            return None if up is None else (*up, name)
        return (name,)

    def _field_of(scip, view):
        native = scip.native_id or ""
        match = _FIELD.search(native)
        parameter = False
        within = ()
        if match is None:
            match = _MEMBER_PATH.search(native)
            if match is not None:
                terms = _PATH_TERM.findall(match.group(1))
                within = tuple(member_name(t.strip("`")) for t in terms[:-1])
                match = _MemberMatch(match.start(), terms[-1])
        elif _ANONYMOUS_TYPE.search(native):
            within = anonymous_within(scip, view)
            if within is None:
                return None
        if match is None:
            match = _PARAMETER.search(native)
            parameter = match is not None
        if match is None or native.startswith("local "):
            return None
        text = lines.get(scip.file, scip.line)
        column = _to_utf8(text, scip.column, view.encoding(scip))
        if parameter and not _parameter_property(text, column):
            return None
        owner = innermost(scip.file, scip.line, column, TYPE_KINDS)
        if owner is None and not parameter:
            # Declared outside the type that holds it (a property of an
            # object literal the type is built from): the type its
            # symbol names.
            owners = {
                found.id: found
                for d in view.definitions.get((native[: match.start() + 1],), ())
                for found in (declaration(d, view),)
                if found is not None and found.kind in TYPE_KINDS
            }
            owner = next(iter(owners.values())) if len(owners) == 1 else None
        if owner is None:
            return None
        key = (owner.id, scip.native_id)
        if key not in fields:
            name = member_name(match.group(1).strip("`"))
            fields[key] = Field(
                identifier(owner.id, scip.file, scip.native_id, "Field", 0),
                scip.file,
                owner.id,
                name,
                scip.line,
                column,
                scip.native_id,
                (view.tool, view.receipt),
                parameter,
                within,
            )
        return fields[key]

    values = {}

    def _value_of(scip, view):
        native = scip.native_id or ""
        parts = native.split(" ", 4)
        if native.startswith("local ") or len(parts) != 5:
            return None
        match = _VALUE.match(parts[4])
        if match is None:
            return None
        if any(start <= scip.line <= end for start, end in imports.get(scip.file, ())):
            return None  # an imported name, not the value's own declaration
        if declaration(scip, view) is not None:
            return None  # a parsed declaration (a function held in a const)
        key = (scip.file, native)
        if key not in values:
            text = lines.get(scip.file, scip.line)
            column = _to_utf8(text, scip.column, view.encoding(scip))
            values[key] = Value(
                identifier(None, scip.file, native, "Value", 0),
                scip.file,
                match.group(1).strip("`"),
                scip.line,
                column,
                native,
                (view.tool, view.receipt),
            )
        return values[key]

    # Each SCIP definition is asked about once per reference to it; its
    # field or value is the same each time, so it is worked out once. The
    # definition is kept so its id stays its own.
    answers = {}

    def _answered(work, scip, view):
        key = (work, id(scip), id(view))
        found = answers.get(key)
        if found is None:
            found = (scip, work(scip, view))
            answers[key] = found
        return found[1]

    def field_of(scip, view):
        return _answered(_field_of, scip, view)

    def value_of(scip, view):
        return _answered(_value_of, scip, view)

    # An index covers its whole project, which can hold files the analysis
    # left out (a skip pattern); a reference there has no File to start from.
    analysed = {c.file for c in result.coverage if c.status in {"analyzed", "partial"}}
    # Every field a parsed type declares. What the rest of the field's line
    # names (its declared type: `stream pb.Worker_ListenServer`,
    # `credentials: ChannelCredentials`, `x: Foo`) is the field's use, not
    # its type's.
    field_lines = defaultdict(list)
    # Every module-level value: what the rest of its line names (its
    # initializer) is the value's use.
    value_lines = defaultdict(list)
    for index, view in views:
        for scip in index.definitions:
            if scip.file not in analysed or covering.get(scip.file) is not view:
                continue
            found = field_of(scip, view)
            if found is not None and found not in field_lines[(found.file, found.line)]:
                field_lines[(found.file, found.line)].append(found)
            elif found is None:
                value = value_of(scip, view)
                if (
                    value is not None
                    and value not in value_lines[(value.file, value.line)]
                ):
                    value_lines[(value.file, value.line)].append(value)
    # A parameter property is set by the constructor that declares it.
    constructor_writes = [
        (found, innermost(found.file, found.line, found.column, FUNCTION_KINDS))
        for found_at in field_lines.values()
        for found in found_at
        if found.parameter
    ]
    held_annotations = _HeldAnnotations(root)
    writes = _Writes(root)
    copies = _Copies(root, writes)
    holders = _Holders(root, writes)
    puts = _Puts(root, writes)
    puts_value = _PutsValue(root)
    returns = _Returns(root, writes)
    keyed = _Keyed(root, writes)
    decides = _Decides(root, writes)
    # Field reads by position, and field writes with the position their
    # value is read from: a write whose value is a read of a field copies
    # that field (COPIES_FIELD).
    field_reads = {}
    copied = []
    grouped = {}

    def record(
        kind, source, file, target, site, view, returned=False, test=None, empty=False
    ):
        key = (kind, source.id if source else file, target)
        earlier = grouped.get(key)
        if earlier is None:
            grouped[key] = [
                file,
                source.id if source else None,
                site,
                1,
                (view.tool, view.receipt),
                {site[0]},
                returned,
                test,
                int(empty),
            ]
        else:
            earlier[2] = min(earlier[2], site)
            earlier[3] += 1
            earlier[5].add(site[0])
            earlier[6] = earlier[6] or returned
            earlier[7] = _stronger(earlier[7], test)
            earlier[8] += int(empty)

    def references_at(file, at, view):
        line, column = at
        text = lines.get(file, line)
        return [
            r
            for encoding in sorted(view.encodings.get(file, ()))
            for r in view.references.get(
                (file, line, _to_index(text, column, encoding)), ()
            )
            if view.encoding(r) == encoding
        ]

    def held_at(file, at, view):
        """The field or module-level value a container's name at ``at``
        (line, UTF-8 column), or a standard collection method's receiver,
        resolves to; None for anything else."""
        kind, name_at, method_at = at
        if method_at is not None and not any(
            _STORING.search(r.native_id) for r in references_at(file, method_at, view)
        ):
            return None
        for r in references_at(file, name_at, view):
            for scip in view.definitions.get(_key(file, r.native_id), ()):
                if declaration(scip, view) is not None:
                    continue
                found = field_of(scip, view)
                if found is None and scip.file in analysed:
                    found = value_of(scip, view)
                if found is not None:
                    return found
        return None

    def _members_at(file, at, view):
        """The members (a parsed method or a field the index defines on a
        type) a key at ``at`` names."""
        found = []
        for r in references_at(file, at, view):
            if r.native_id.startswith("local "):
                continue
            for scip in view.definitions.get(_key(file, r.native_id), ()):
                parsed = declaration(scip, view)
                member = None
                if parsed is not None and parsed.kind in FUNCTION_KINDS:
                    if "#" in r.native_id:
                        member = parsed
                elif parsed is None:
                    member = field_of(scip, view)
                if member is not None and member not in found:
                    found.append(member)
        return found

    views_by_tool = {view.tool: view for _, view in views}
    for found, constructor in constructor_writes:
        if constructor is not None:
            record(
                WRITES_FIELD,
                constructor,
                found.file,
                found.id,
                (found.line, found.column),
                views_by_tool.get(found.producer[0], views[0][1]),
            )

    for index, view in views:
        for reference in index.references:
            if covering.get(reference.file) is not view:
                continue
            if reference.file not in analysed:
                continue
            text = lines.get(reference.file, reference.line)
            column = _to_utf8(text, reference.column, view.encoding(reference))
            # A call of a function the index declares is the call's; a
            # call of what a field or module value holds reads that field
            # or value (``UserSession()`` where ``export const UserSession
            # = createParamDecorator(...)``): no declaration to call.
            call = (reference.file, reference.line, column) in called
            if (reference.file, reference.line, column) in named:
                # A declaration's own name the index records as a reference
                # (scip-python: a redefinition; scip-typescript: a member).
                continue
            if any(
                start <= reference.line <= end
                for start, end in imports.get(reference.file, ())
            ):
                continue
            if any(
                start <= (reference.line, column) < end
                for start, end in bases.get(reference.file, ())
            ):
                continue
            declared = view.definitions.get(
                _key(reference.file, reference.native_id), ()
            )
            target_kind = None
            for scip in declared:
                parsed = declaration(scip, view)
                if call and parsed is not None:
                    target_kind = None
                    break
                if parsed is not None and parsed.kind in TYPE_KINDS:
                    target_kind, target = USES_TYPE, parsed.id
                elif parsed is not None and parsed.kind in FUNCTION_KINDS:
                    target_kind, target = REFERENCES_FUNCTION, parsed.id
                elif parsed is None:
                    found = field_of(scip, view)
                    if found is not None:
                        read, write = READS_FIELD, WRITES_FIELD
                    elif scip.file in analysed:
                        found = value_of(scip, view)
                        read, write = READS_VALUE, WRITES_VALUE
                    if found is None:
                        continue
                    target_kind = (
                        write
                        if writes(reference.file, reference.line, column)
                        and not (
                            # A key the index marks as only reading the
                            # member (a query filter's condition, as a
                            # language plugin's checker finds it).
                            reference.symbol_roles & _READ_ACCESS
                            and not reference.symbol_roles & _WRITE_ACCESS
                            and writes.object_key(
                                reference.file, reference.line, column
                            )
                        )
                        else read
                    )
                    method_at = (
                        puts(reference.file, reference.line, column)
                        if target_kind == READS_FIELD
                        else None
                    )
                    if method_at is not None and any(
                        r.native_id in view.put_methods
                        if view.put_methods is not None
                        else puts_value(r.native_id, reference.file)
                        for r in references_at(reference.file, method_at, view)
                    ):
                        # ``this.items.next(v)``: the value goes into what
                        # the field holds, and the field's readers get it.
                        target_kind = WRITES_FIELD
                    target = found.id
                else:
                    continue
                break
            if target_kind is None:
                continue
            source = innermost(reference.file, reference.line, column)
            held = _field_at(field_lines, reference.file, reference.line, column)
            if held is not None and source is not None and held.owner_id == source.id:
                source = held
            elif (
                held is not None
                and source is not None
                and held.parameter
                and source.kind in FUNCTION_KINDS
                and not re.search(rb"[,)]", text[held.column : column])
            ):
                # A parameter property's declared type is the field's, as a
                # class property's is, not its constructor's alone.
                source = held
            if source is None:
                source = _field_at(value_lines, reference.file, reference.line, column)
            if source is not None and source.id == target:
                # A declaration naming itself (a recursive reference, a
                # class in its own annotations) adds no coupling.
                continue
            site = (reference.line, column)
            record(
                target_kind,
                source,
                reference.file,
                target,
                site,
                view,
                target_kind == REFERENCES_FUNCTION
                and returns(reference.file, reference.line, column),
                (
                    decides(reference.file, reference.line, column)
                    if target_kind in (READS_FIELD, READS_VALUE)
                    else (None, None)
                ),
                target_kind == WRITES_FIELD
                and copies.empty(reference.file, reference.line, column),
            )
            if target_kind == USES_TYPE:
                for field in held_annotations.fields(
                    reference.file, reference.line, column, field_lines
                ):
                    if field.id != target:
                        record(target_kind, field, reference.file, target, site, view)
            if target_kind == READS_FIELD:
                field_reads[(reference.file, reference.line, column)] = found
            elif target_kind == WRITES_FIELD:
                at = copies(reference.file, reference.line, column)
                if at is not None:
                    copied.append((reference.file, at, target, site, view))
            if target_kind == REFERENCES_FUNCTION:
                # A keyed entry giving a member this function: the member
                # dispatches to it (DISPATCHES_TO, member to function).
                key_at = keyed(reference.file, reference.line, column)
                for member in (
                    _members_at(reference.file, key_at, view)
                    if key_at is not None
                    else ()
                ):
                    if member.id != target:
                        record(
                            DISPATCHES_TO, member, reference.file, target, site, view
                        )
            if target_kind not in (REFERENCES_FUNCTION, USES_TYPE):
                continue
            # A function or type stored into a module-level or field
            # container is held by it: the container's readers look it up.
            for at in holders(reference.file, reference.line, column):
                container = held_at(reference.file, at, view)
                if container is not None and container.id != target:
                    record(target_kind, container, reference.file, target, site, view)
    for file, at, target, site, view in copied:
        source = field_reads.get((file, *at))
        if source is not None and source.id != target:
            record(COPIES_FIELD, source, file, target, site, view)
    uses = [
        Use(
            kind,
            file,
            source,
            target,
            site[0],
            site[1],
            count,
            producer,
            tuple(sorted(lines)[:_LINES]),
            returned,
            *(test or (None, None)),
            empty,
        )
        for (kind, _, target), (
            file,
            source,
            site,
            count,
            producer,
            lines,
            returned,
            test,
            empty,
        ) in grouped.items()
    ]
    uses.sort(key=lambda u: (u.file, u.line, u.column, u.kind, u.target_id))
    return (
        uses,
        sorted(fields.values(), key=lambda f: (f.file, f.line, f.column)),
        sorted(values.values(), key=lambda v: (v.file, v.line, v.column)),
    )


class _HeldAnnotations:
    """Python: the annotations of parameters a method stores, unchanged,
    in a field of its instance (``def __init__(self, store: Store):
    self.store = store``). The annotation is the field's declared type, as
    a class-level ``store: Store`` or a TypeScript parameter property's is.
    Read from Python's own parser, once per file."""

    def __init__(self, root):
        self.root, self.files = root, {}

    def _read(self, file):
        import ast

        spans = []
        try:
            tree = ast.parse((self.root / file).read_bytes())
        except (OSError, SyntaxError, ValueError):
            return spans
        for owner in ast.walk(tree):
            if not isinstance(owner, ast.ClassDef):
                continue
            for method in owner.body:
                if not isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                arguments = method.args.posonlyargs + method.args.args
                if not arguments or any(
                    isinstance(d, ast.Name) and d.id in ("staticmethod", "classmethod")
                    for d in method.decorator_list
                ):
                    continue
                instance = arguments[0].arg
                annotated = {
                    a.arg: a.annotation
                    for a in arguments[1:] + method.args.kwonlyargs
                    if a.annotation is not None
                }
                for statement in ast.walk(method):
                    if not (
                        isinstance(statement, ast.Assign)
                        and len(statement.targets) == 1
                        and isinstance(statement.value, ast.Name)
                        and statement.value.id in annotated
                    ):
                        continue
                    target = statement.targets[0]
                    if not (
                        isinstance(target, ast.Attribute)
                        and isinstance(target.value, ast.Name)
                        and target.value.id == instance
                    ):
                        continue
                    annotation = annotated[statement.value.id]
                    spans.append(
                        (
                            (annotation.lineno, annotation.col_offset),
                            (annotation.end_lineno, annotation.end_col_offset),
                            target.lineno,
                            target.attr,
                        )
                    )
        return spans

    def fields(self, file, line, column, field_lines):
        """The fields whose declared type is the annotation at ``line``,
        ``column`` (UTF-8) of ``file``."""
        if not file.endswith((".py", ".pyi")):
            return []
        if file not in self.files:
            self.files[file] = self._read(file)
        return [
            field
            for start, end, at, name in self.files[file]
            if start <= (line, column) < end
            for field in field_lines.get((file, at), ())
            if field.name == name
        ]


def member_name(written):
    """The name a member is declared with: a member keyed by a string
    literal (``'settings.changed': T``, ``"x": T``) is named by the string,
    as TypeScript and JavaScript read ``'x'`` and ``x`` as one key."""
    if len(written) >= 2 and written[0] == written[-1] and written[0] in "'\"":
        return written[1:-1]
    return written


def _parameter_property(text, column):
    """Whether the constructor parameter named at UTF-8 ``column`` of the
    line ``text`` is written with a modifier that makes it a property."""
    if isinstance(text, str):
        text = text.encode()
    before = text[:column]
    start = max(before.rfind(b"("), before.rfind(b","))
    return bool(
        _PROPERTY_MODIFIER.search(before[start + 1 :] if start >= 0 else before)
    )


def _field_at(field_lines, file, line, column):
    """The field whose declaration line ``line`` is, named at or before
    ``column`` (the nearest), else None."""
    before = [f for f in field_lines.get((file, line), ()) if f.column <= column]
    return max(before, key=lambda f: f.column, default=None)


USES_PACKAGE = "USES_PACKAGE"
PACKAGE_USE_RULE = "scip.use-external-symbol"
# The standard libraries and the language's own declarations: every file
# uses them, and replacing one is not a change a plan makes.
_STANDARD = {
    ("gomod", "github.com/golang/go/src"),
    ("python", "python-stdlib"),
    ("npm", "typescript"),
    ("npm", "@types/node"),
}
_ECOSYSTEMS = {"gomod": "go", "python": "python", "npm": "npm"}
_SCRIPT_FILE = re.compile(r"\.(d\.)?[mc]?[jt]sx?$")
_NAMESPACE = re.compile(r"(`(?:[^`]|``)+`|[^`/#.:()\[\]!\s]+)/")


@dataclass(frozen=True)
class PackageUse:
    """Code using an external package's symbols, from one declaration (or
    its file) to one package."""

    file: str
    source_id: str | None  # None: the file itself
    ecosystem: str
    package: str
    version: str
    symbols: tuple  # short names, first seen first
    line: int
    column: int
    sites: int
    producer: tuple
    lines: tuple = ()  # the lines it uses the package on, at most _LINES


def _short_symbol(manager, descriptor):
    """``status.Error`` for `` `google.golang.org/grpc/status`/Error(). ``,
    ``createChannel`` for an npm file namespace's ``createChannel().``."""
    module, rest = None, descriptor
    while True:
        match = _NAMESPACE.match(rest)
        if match is None:
            break
        module = match.group(1).strip("`")
        rest = rest[match.end() :]
    rest = rest.replace("#", ".")
    rest = re.sub(r"\([^)]*\)", "", rest)
    rest = re.sub(r"[.:!\[\]]+$", "", rest)
    rest = re.sub(r"[.:]+", ".", rest).strip(".")
    # scip-typescript names an anonymous object type typeLiteral<n>.
    rest = re.sub(r"(^|\.)typeLiteral\d+(?=\.|$)", "", rest).strip(".")
    if module is not None:
        module = module.rsplit("/", 1)[-1]
        if manager == "npm" and _SCRIPT_FILE.search(module):
            module = None
        elif manager == "python" and module.endswith("__init__"):
            module = None
    if not rest:
        return module or ""
    return f"{module}.{rest}" if module and manager != "npm" else rest


def bind_package_uses(result: AnalysisResult, indexes, root, fields=(), values=()):
    """The external packages each declaration uses (``PackageUse``), from the
    references ``indexes`` record in covered files to symbols no index
    defines: calls, types, fields and values of a library alike, so a plan
    replacing a library reaches the code that uses it, not only the files
    that import it. Imports themselves are left to IMPORTS_PACKAGE; the
    standard libraries are left out."""
    from pathlib import Path

    root = Path(root)
    lines = _Lines(root)
    held_annotations = _HeldAnnotations(root)
    in_file = defaultdict(list)
    for d in result.definitions:
        in_file[d.file].append(d)
    covering, shared_by_indexer, views = {}, {}, []
    for index, receipt in indexes:
        tool = next(
            (f"{n}@{v}" for n, v in index.analyzer_versions if n.startswith("scip-")),
            "scip",
        )
        view = _IndexView(index, tool, receipt)
        shared = shared_by_indexer.setdefault(tool.split("@", 1)[0], defaultdict(list))
        for key, found in view.definitions.items():
            shared[key].extend(found)
        view.definitions = shared
        views.append((index, view))
        for coverage in index.coverage:
            covering.setdefault(coverage.file, view)
    imports = defaultdict(list)
    for item in result.imports:
        imports[item.file].append((item.line, item.end_line))
    analysed = {c.file for c in result.coverage if c.status in {"analyzed", "partial"}}

    # ``fields`` and ``values`` (bind_uses'): a field's declared type and a
    # value's initializer are their own uses.
    field_lines = defaultdict(list)
    for field in fields:
        field_lines[(field.file, field.line)].append(field)
    value_lines = defaultdict(list)
    for value in values:
        value_lines[(value.file, value.line)].append(value)

    def innermost(file, line, column):
        point = (line, column)
        holding = [
            d
            for d in in_file.get(file, ())
            if (d.line, d.column) <= point <= (d.end_line, d.end_column)
        ]
        return min(
            holding,
            key=lambda d: (d.end_line - d.line, d.end_column - d.column, d.id),
            default=None,
        )

    grouped = {}
    for index, view in views:
        for reference in index.references:
            native = reference.native_id or ""
            if native.startswith("local ") or covering.get(reference.file) is not view:
                continue
            if reference.file not in analysed:
                continue
            parts = native.split(" ", 4)
            if len(parts) != 5 or parts[1] not in _ECOSYSTEMS:
                continue
            if (parts[1], parts[2]) in _STANDARD or parts[2] in (".", ""):
                continue
            if view.definitions.get(_key(reference.file, native)):
                continue  # the workspace's own
            if any(
                start <= reference.line <= end
                for start, end in imports.get(reference.file, ())
            ):
                continue
            symbol = _short_symbol(parts[1], parts[4])
            if not symbol:
                continue  # a bare module or package reference
            text = lines.get(reference.file, reference.line)
            column = _to_utf8(text, reference.column, view.encoding(reference))
            source = innermost(reference.file, reference.line, column)
            held = _field_at(field_lines, reference.file, reference.line, column)
            if held is not None and source is not None and held.owner_id == source.id:
                source = held
            elif (
                held is not None
                and source is not None
                and held.parameter
                and source.kind in FUNCTION_KINDS
                and not re.search(rb"[,)]", text[held.column : column])
            ):
                # A parameter property's declared type is the field's, as a
                # class property's is, not its constructor's alone.
                source = held
            if source is None:
                source = _field_at(value_lines, reference.file, reference.line, column)
            site = (reference.line, column)
            for user in [source] + held_annotations.fields(
                reference.file, reference.line, column, field_lines
            ):
                key = (reference.file, user.id if user else None, parts[1], parts[2])
                earlier = grouped.get(key)
                if earlier is None:
                    grouped[key] = [
                        parts[3],
                        [symbol],
                        site,
                        1,
                        (view.tool, view.receipt),
                        {reference.line},
                    ]
                else:
                    if symbol not in earlier[1]:
                        earlier[1].append(symbol)
                    earlier[2] = min(earlier[2], site)
                    earlier[3] += 1
                    earlier[5].add(reference.line)
    uses = [
        PackageUse(
            file,
            source,
            _ECOSYSTEMS[manager],
            package,
            version,
            tuple(symbols),
            site[0],
            site[1],
            count,
            producer,
            tuple(sorted(lines)[:_LINES]),
        )
        for (file, source, manager, package), (
            version,
            symbols,
            site,
            count,
            producer,
            lines,
        ) in grouped.items()
    ]
    uses.sort(key=lambda u: (u.file, u.line, u.column, u.package))
    return uses
