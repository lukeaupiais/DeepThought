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
