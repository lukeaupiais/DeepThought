"""Where the object a JavaScript or TypeScript expression holds was made,
through the declarations scip-typescript resolves.

An object is often made in one place and used in another: a module exports
the client it constructs, a class keeps it in a field (a singleton's static
``instance``), a function or method returns it (``getInstance()``). The
name it was made with (a job queue's) is then written only where it was
made. ``ValueOrigins.made(file, node)`` follows the expression at ``node``
back to the ``new`` expressions whose value it may hold:

- a ``new`` expression is itself;
- a name, a member (``a.b``, ``this.b``) or the callee of a call is
  followed to the declaration the index gives for it (in any file): a
  variable's or field's initial value and every value the declaring file
  assigns to it, or what a function or method returns, when each of its
  return statements gives the same objects (several return statements
  that give different objects choose among them by the arguments, which
  is not followed);
- ``await``, parentheses, ``!``, ``as``/``satisfies``, the branches of a
  conditional and both sides of ``??``/``||`` are followed in turn.

Only what the code writes is followed: a value read from a collection
(``map.get(name)``) or passed in as a parameter has no origin here.

``ValueOrigins.libraries(file, node, library)`` follows the same way to the
libraries whose objects the value may hold, where the receiver of a call
has no type the index could give it (untyped JavaScript): the package
``library`` names for the constructor of a ``new`` expression or the
callee of a call the index resolves into a dependency, and, past what
``made`` follows, a parameter: one of a callback handed to such a call
holds what the library gives it (``io.on("connection", (socket) =>
...)``), and one of the repository's own functions holds what each call
the index resolves to the function passes in its place (through a name a
module imports or destructures it as).
"""

_UNWRAP = {
    "await_expression",
    "parenthesized_expression",
    "non_null_expression",
    "as_expression",
    "satisfies_expression",
    "type_assertion",
}
_FUNCTIONS = {
    "function_declaration",
    "function_expression",
    "function",
    "arrow_function",
    "method_definition",
    "generator_function_declaration",
}
_DEPTH = 8
_PARAMETER_WRAPPERS = {"required_parameter", "optional_parameter"}


def _walk(node, skip_functions=False):
    stack = list(reversed(node.children))
    while stack:
        node = stack.pop()
        yield node
        if skip_functions and node.type in _FUNCTIONS:
            continue
        stack.extend(reversed(node.children))


class ValueOrigins:
    """``trees``: {file: (tree, content)} of the scripts; ``indexed``: the
    scip-typescript references (``symbols``, ``definition_sites``)."""

    def __init__(self, trees, indexed):
        self.trees = trees
        self.indexed = indexed
        self.assigned = {}
        # {(file, line, UTF-16 column) of a function: [(file, call span)]}
        # from a points-to call graph (``add_calls``).
        self.called_at = {}

    def add_calls(self, edges):
        """Take the call edges of a points-to call graph (``PointsToCall``:
        1-based lines, 0-based UTF-16 columns) as the calls of each function
        they reach, beside those the index resolves by name."""
        for e in edges:
            self.called_at.setdefault(
                (e.callee_file, e.callee_line, e.callee_column), []
            ).append((e.file, (e.line, e.column, e.end_line, e.end_column)))

    def made(self, file, node):
        """[(file, new_expression node)] the value at ``node`` may come
        from, in the order found."""
        found = {}
        self._made(file, node, 0, set(), found)
        return list(found.values())

    def _made(self, file, node, depth, seen, found):
        key = (file, node.start_byte, node.end_byte, node.type) if node else None
        if node is None or depth > _DEPTH or key in seen:
            return
        seen.add(key)
        kind = node.type
        if kind == "new_expression":
            found[(file, node.start_byte)] = (file, node)
        elif kind in _UNWRAP:
            for child in node.named_children:
                if child.type not in ("type_annotation", "predefined_type"):
                    self._made(file, child, depth + 1, seen, found)
                    break
        elif kind == "ternary_expression":
            for field in ("consequence", "alternative"):
                self._made(
                    file, node.child_by_field_name(field), depth + 1, seen, found
                )
        elif kind == "binary_expression":
            operator = node.child_by_field_name("operator")
            if operator is not None and operator.type in ("??", "||"):
                for field in ("left", "right"):
                    self._made(
                        file, node.child_by_field_name(field), depth + 1, seen, found
                    )
        elif kind == "call_expression":
            for site in self._declared(file, node.child_by_field_name("function")):
                # A function whose return statements give different objects
                # chooses among them by its arguments or state (a switch over
                # a name): which one this call gets is not written here.
                each = []
                for value in self._returned(*site):
                    one = {}
                    self._made(site[0], value, depth + 1, set(seen), one)
                    each.append(one)
                if len({frozenset(one) for one in each if one}) == 1:
                    for one in each:
                        found.update(one)
        elif kind in ("identifier", "member_expression"):
            for site in self._declared(file, node):
                for value in self._values(*site):
                    self._made(site[0], value, depth + 1, seen, found)

    def _named(self, node):
        """The identifier a name, member or callee is referenced by."""
        if node is None:
            return None
        if node.type == "member_expression":
            return node.child_by_field_name("property")
        if node.type in ("identifier", "property_identifier"):
            return node
        return None

    def _declared(self, file, node):
        """(file, declaring identifier node) of each declaration the index
        gives for the name at ``node``."""
        named = self._named(node)
        if named is None:
            return []
        sites = self.indexed.definition_sites(
            file, named.start_point[0] + 1, named.start_point[1]
        )
        found = []
        for defined_in, line, column in sites or ():
            tree = self.trees.get(defined_in)
            if tree is None:
                continue
            identifier = tree[0].root_node.named_descendant_for_point_range(
                (line - 1, column), (line - 1, column)
            )
            if identifier is not None:
                found.append((defined_in, identifier))
        return found

    def _values(self, file, identifier):
        """The values the declaration at ``identifier`` is initialised with
        or assigned in its file."""
        parent = identifier.parent
        values = []
        if parent is not None and parent.type in (
            "variable_declarator",
            "public_field_definition",
            "field_definition",
        ):
            values.append(parent.child_by_field_name("value"))
        elif parent is not None and parent.type == "method_definition":
            # A getter is read without a call: its value is what it returns.
            if any(c.type == "get" for c in parent.children):
                return self._returned(file, identifier)
            return []
        key = (file, identifier.start_point)
        if key not in self.assigned:
            self.assigned[key] = self._assignments(file, identifier)
        return values + self.assigned[key]

    def _assignments(self, file, identifier):
        tree, content = self.trees[file]
        wanted = (identifier.start_point[0] + 1, identifier.start_point[1])
        name = content[identifier.start_byte : identifier.end_byte]
        values = []
        for node in _walk(tree.root_node):
            if node.type != "assignment_expression":
                continue
            left = self._named(node.child_by_field_name("left"))
            if left is None or content[left.start_byte : left.end_byte] != name:
                continue
            sites = self.indexed.definition_sites(
                file, left.start_point[0] + 1, left.start_point[1]
            )
            if any((f, line, c) == (file, *wanted) for f, line, c in sites or ()):
                values.append(node.child_by_field_name("right"))
        return values

    def _returned(self, file, identifier):
        """The values the function or method declared at ``identifier``
        returns."""
        function = identifier.parent
        if function is not None and function.type == "variable_declarator":
            function = function.child_by_field_name("value")
        if function is None or function.type not in _FUNCTIONS:
            return []
        body = function.child_by_field_name("body")
        if body is None:
            return []
        if body.type != "statement_block":
            return [body]
        return [
            node.named_children[0]
            for node in _walk(body, skip_functions=True)
            if node.type == "return_statement" and node.named_children
        ]

    def libraries(self, file, node, library):
        """The libraries (as ``library(file, name node)`` names them) whose
        objects the value at ``node`` may hold; see the module notes."""
        found = set()
        self._libraries(file, node, library, 0, set(), found)
        return found

    def _libraries(self, file, node, library, depth, seen, found):
        key = (file, node.start_byte, node.end_byte, node.type) if node else None
        if node is None or depth > _DEPTH or key in seen:
            return
        seen.add(key)
        kind = node.type
        step = depth + 1
        if kind == "new_expression":
            named = self._named(node.child_by_field_name("constructor"))
            given = library(file, named) if named is not None else None
            if given is not None:
                found.add(given)
        elif kind in _UNWRAP:
            for child in node.named_children:
                if child.type not in ("type_annotation", "predefined_type"):
                    self._libraries(file, child, library, step, seen, found)
                    break
        elif kind == "ternary_expression":
            for field in ("consequence", "alternative"):
                self._libraries(
                    file, node.child_by_field_name(field), library, step, seen, found
                )
        elif kind == "binary_expression":
            operator = node.child_by_field_name("operator")
            if operator is not None and operator.type in ("??", "||"):
                for field in ("left", "right"):
                    self._libraries(
                        file,
                        node.child_by_field_name(field),
                        library,
                        step,
                        seen,
                        found,
                    )
        elif kind == "call_expression":
            named = self._named(node.child_by_field_name("function"))
            given = library(file, named) if named is not None else None
            if given is not None:
                found.add(given)
                return
            for site in self._declared(file, node.child_by_field_name("function")):
                for value in self._returned(*site):
                    self._libraries(site[0], value, library, step, seen, found)
        elif kind in ("identifier", "member_expression"):
            for site in self._declared(file, node):
                parameter = _parameter(site[1])
                if parameter is not None:
                    self._parameter_libraries(
                        site[0], *parameter, library, step, seen, found
                    )
                    continue
                for value in self._values(*site):
                    self._libraries(site[0], value, library, step, seen, found)

    def _parameter_libraries(self, file, function, index, library, depth, seen, found):
        """What a parameter holds: a library's value for a callback handed
        to the library, else what each call of the function passes in its
        place: those the index resolves by name and those the points-to call
        graph gives (a CommonJS export the index does not follow)."""
        parent = function.parent
        if parent is not None and parent.type == "arguments":
            call = parent.parent
            named = self._named(call.child_by_field_name("function")) if call else None
            given = library(file, named) if named is not None else None
            if given is not None:
                found.add(given)
            return
        calls = [
            c for n in _function_names(function) for c in self._calls_of(file, n, depth)
        ]
        calls += self._graph_calls(file, function)
        seen_calls = set()
        for caller, call in calls:
            if (caller, call.start_byte) in seen_calls:
                continue
            seen_calls.add((caller, call.start_byte))
            arguments = call.child_by_field_name("arguments")
            passed = [
                c
                for c in (arguments.named_children if arguments else ())
                if c.type != "comment"
            ]
            if index < len(passed) and passed[index].type != "spread_element":
                self._libraries(caller, passed[index], library, depth + 1, seen, found)

    def _graph_calls(self, file, function):
        """(file, call node) of each call the points-to call graph gives for
        ``function``."""
        tree = self.trees.get(file)
        if tree is None or not self.called_at:
            return []
        row, column = function.start_point
        key = (file, row + 1, _utf16_column(tree[1], function.start_byte, column))
        found = []
        for caller, (line, start, end_line, end) in self.called_at.get(key, ()):
            held = self.trees.get(caller)
            if held is None:
                continue
            first = _byte_column(held[1], line, start)
            last = _byte_column(held[1], end_line, end)
            if first is None or last is None:
                continue
            node = held[0].root_node.named_descendant_for_point_range(
                (line - 1, first), (end_line - 1, last)
            )
            while node is not None and node.type != "call_expression":
                node = node.parent
            if node is not None:
                found.append((caller, node))
        return found

    def _calls_of(self, file, name, depth, hops=0):
        """(file, call node) of each call the index resolves to the
        declaration named at ``name``, through a name a module binds it to
        (``const { handler } = require(...)``, an import)."""
        found = []
        site = (file, name.start_point[0] + 1, name.start_point[1])
        for each, line, column, _ in self.indexed.references_to([site]):
            tree = self.trees.get(each)
            if tree is None:
                continue
            node = tree[0].root_node.named_descendant_for_point_range(
                (line - 1, column), (line - 1, column)
            )
            if node is None:
                continue
            if node.type in (
                "shorthand_property_identifier_pattern",
                "import_specifier",
            ) or (node.parent is not None and node.parent.type == "import_specifier"):
                if hops < 2 and depth <= _DEPTH:
                    found.extend(self._calls_of(each, node, depth, hops + 1))
                continue
            callee = node
            if (
                callee.parent is not None
                and callee.parent.type == "member_expression"
                and callee.parent.child_by_field_name("property") == callee
            ):
                callee = callee.parent
            call = callee.parent
            if (
                call is not None
                and call.type == "call_expression"
                and call.child_by_field_name("function") == callee
            ):
                found.append((each, call))
        return found


def _utf16_column(content, start_byte, column):
    """The UTF-16 column of the byte at ``start_byte``, ``column`` bytes into
    its line."""
    line = content[start_byte - column : start_byte]
    return len(line.decode("utf-8", "replace").encode("utf-16-le")) // 2


def _byte_column(content, line, column):
    """The byte column of UTF-16 ``column`` on 1-based ``line``, else None."""
    lines = content.split(b"\n")
    if not 0 < line <= len(lines):
        return None
    text = lines[line - 1].decode("utf-8", "replace")
    units = 0
    for index, character in enumerate(text):
        if units >= column:
            return len(text[:index].encode("utf-8"))
        units += len(character.encode("utf-16-le")) // 2
    return len(text.encode("utf-8")) if units >= column else None


def _parameter(identifier):
    """(function node, position) when ``identifier`` declares a parameter of
    a function, else None."""
    node, parent = identifier, identifier.parent
    if parent is not None and parent.type in _PARAMETER_WRAPPERS:
        node, parent = parent, parent.parent
    if (
        parent is not None
        and parent.type == "assignment_pattern"
        and parent.child_by_field_name("left") == node
    ):
        node, parent = parent, parent.parent
    if parent is None:
        return None
    if (
        parent.type == "arrow_function"
        and parent.child_by_field_name("parameter") == node
    ):
        return parent, 0
    if parent.type != "formal_parameters" or parent.parent is None:
        return None
    listed = [c for c in parent.named_children if c.type != "comment"]
    return parent.parent, listed.index(node)


def _function_names(function):
    """The identifiers a function is declared or bound by: its own name, the
    variable, property or member assigned it."""
    named = function.child_by_field_name("name")
    if named is not None and function.type in (
        "function_declaration",
        "generator_function_declaration",
        "method_definition",
    ):
        return [named]
    parent = function.parent
    if parent is None:
        return []
    if (
        parent.type == "variable_declarator"
        and parent.child_by_field_name("value") == function
    ):
        named = parent.child_by_field_name("name")
        return [named] if named is not None and named.type == "identifier" else []
    if parent.type == "pair" and parent.child_by_field_name("value") == function:
        named = parent.child_by_field_name("key")
        return [named] if named is not None else []
    if (
        parent.type == "assignment_expression"
        and parent.child_by_field_name("right") == function
    ):
        left = parent.child_by_field_name("left")
        if left is not None and left.type == "member_expression":
            left = left.child_by_field_name("property")
        return [left] if left is not None else []
    return []
