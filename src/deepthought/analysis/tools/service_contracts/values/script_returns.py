"""JavaScript and TypeScript calls of the repository's own functions,
folded to the value the function returns.

A call (``apiUrl("/users")``, ``urls.apiUrl("/users")``) is followed to the
definition of the function it names as the SCIP index resolves the
reference. When that is a function of an analyzed script (a ``function``
declaration, or a ``const`` bound to an arrow function or a function
expression, exported or not, at module level or inside another function,
where a closure's own names fold as any name there does) whose body
returns one expression
(an expression body, or a block ending in ``return`` before which only
``const`` declarations and calls run), the call folds to that expression,
folded in the function's own file with the call's arguments, folded where
the call is made, in place of its parameters. The ``const`` names of the
block fold as the file's folding folds names bound once. A function with
several ``return`` statements folds to their one value, or the resource
they share when they differ only in a query (``return path`` beside
``return url.pathname + url.search``; see ``Folder.returned_value``).
Anything else (a method, a spread argument, a file no index covers) is
left to the calling file's own folding.

This is the script counterpart of ``python_constants.ModuleConstants``'s
one-return functions.
"""

from ..environment.environment_reads import EnvironmentValues
from .folding import Folder, several_returned

_MAX_DEPTH = 8
_FUNCTIONS = ("arrow_function", "function_expression", "function")


class ScriptReturns:
    def __init__(self, indexed, sources):
        """``indexed`` is the run's ``ScipReferences``; ``sources``
        {file: (language, tree, content)} are the analyzed scripts."""
        self.indexed = indexed
        self.sources = sources
        self.file_of = {id(content): file for file, (_, _, content) in sources.items()}

    def file_of_contents(self):
        """The contents of the analyzed scripts."""
        return [content for _, _, content in self.sources.values()]

    def value(self, node, folder, depth):
        """The value a call in ``folder``'s file returns, else None."""
        if node.type != "call_expression" or depth >= _MAX_DEPTH:
            return None
        callee = node.child_by_field_name("function")
        if callee is not None and callee.type == "member_expression":
            callee = callee.child_by_field_name("property")
        if callee is None or callee.type not in ("identifier", "property_identifier"):
            return None
        file = self.file_of.get(id(folder.content))
        if file is None:
            return None
        arguments = node.child_by_field_name("arguments")
        if arguments is None or arguments.type != "arguments":
            return None
        passed = [c for c in arguments.named_children if c.type != "comment"]
        if any(c.type == "spread_element" for c in passed):
            return None
        sites = self.indexed.definition_sites(
            file, callee.start_point.row + 1, callee.start_point.column
        )
        if not sites or len(sites) != 1:
            return None
        defined, line, column = sites[0]
        if defined not in self.sources:
            return None
        language, tree, content = self.sources[defined]
        root = tree.root_node
        name = root.descendant_for_point_range((line - 1, column), (line - 1, column))
        function = _declared_function(name)
        if function is None:
            return None
        returned = _returned(function)
        several = several_returned(function) if returned is None else None
        if returned is None and not several:
            return None
        module = Folder(language, root, content)
        if folder.environment is not None:
            module.environment = EnvironmentValues(
                language, root, content, folder.environment.resolve, defined
            )
        module = module.with_arguments(
            function, {i: folder.evaluate(a, depth + 1) for i, a in enumerate(passed)}
        )
        module.modules = self
        if returned is not None:
            value = module.evaluate(returned, depth + 1)
            return value if isinstance(value, str) else None
        return module.returned_value(several, depth + 1)


def _declared_function(name):
    """The function ``name`` (the identifier a definition names) declares,
    at module level or in a function's body, or None."""
    if name is None or name.type != "identifier" or name.parent is None:
        return None
    holder = name.parent
    if holder.type == "function_declaration":
        function, statement = holder, holder
    elif holder.type == "variable_declarator":
        if holder.child_by_field_name("name") != name:
            return None
        function = holder.child_by_field_name("value")
        statement = holder.parent
        if (
            function is None
            or function.type not in _FUNCTIONS
            or statement is None
            or statement.type != "lexical_declaration"
            or statement.children[0].type != "const"
        ):
            return None
    else:
        return None
    return function


# Statements that only run calls when nothing inside them assigns: a
# condition or a loop over calls (``for (const [k, v] of entries) {
# url.searchParams.append(k, v) }``).
_CALLS_ONLY = ("if_statement", "else_clause", "for_in_statement", "statement_block")
# What assigns a name, or leaves the function early.
_ASSIGNING = (
    "assignment_expression",
    "augmented_assignment_expression",
    "update_expression",
    "variable_declaration",
    "return_statement",
)


def _runs_calls_only(statement):
    """Whether a statement before the ``return`` only declares ``const``
    names and runs calls, also inside conditions and ``for ... of/in``
    loops: it changes no name the returned expression reads."""
    if statement.type == "lexical_declaration":
        return statement.children[0].type == "const"
    if statement.type == "expression_statement":
        return bool(statement.named_children) and statement.named_children[0].type in (
            "call_expression",
            "await_expression",
        )
    if statement.type not in _CALLS_ONLY:
        return False
    stack = [statement]
    while stack:
        node = stack.pop()
        if node.type in _ASSIGNING or (
            node.type == "lexical_declaration" and node.children[0].type != "const"
        ):
            return False
        if node.type in _FUNCTIONS + ("arrow_function", "function_declaration"):
            continue
        if node.type == "for_in_statement":
            # A loop of its own names; one without (``for (x of xs)``)
            # assigns a name around it.
            kind = node.child_by_field_name("kind")
            if kind is None or kind.type not in ("const", "let"):
                return False
            stack.extend(
                c for c in node.named_children if c != node.child_by_field_name("left")
            )
            continue
        stack.extend(node.named_children)
    return True


def _returns_early(statement):
    """Whether a statement before the last one may ``return`` from the
    function (a nested function's own ``return`` aside)."""
    stack = [statement]
    while stack:
        node = stack.pop()
        if node.type == "return_statement":
            return True
        if node.type in _FUNCTIONS + ("function_declaration", "class_declaration"):
            continue
        stack.extend(node.named_children)
    return False


def _returned(function):
    """The expression a function returns: its expression body, or the
    ``return`` ending a block in which only ``const`` declarations and
    calls run before it, also inside conditions and ``for ... of/in``
    loops (``_runs_calls_only``); None otherwise."""
    body = function.child_by_field_name("body")
    if body is None:
        return None
    if body.type != "statement_block":
        return body
    statements = [c for c in body.named_children if c.type != "comment"]
    if not statements or statements[-1].type != "return_statement":
        return None
    if any(_returns_early(statement) for statement in statements[:-1]):
        return None
    values = [c for c in statements[-1].named_children if c.type != "comment"]
    return values[0] if len(values) == 1 else None
