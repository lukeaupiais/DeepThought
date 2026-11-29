"""Environment variables that code reads, by name.

- Go, from the type checker (``go_facts``): calls of ``os.Getenv``,
  ``os.LookupEnv`` and ``syscall.Getenv``, which go/types resolves to the
  standard library, with the name's value as gofacts folds it (constants,
  locals assigned once); and calls of the module's environment helpers, its
  functions that pass a parameter unchanged to one of those (or to another
  helper), read at the helper's call with that argument
  (``mustMapEnv(&addr, "CART_ADDR")``).
- Python: ``os.getenv(name)``, ``os.environ[name]``, ``os.environ.get``,
  ``os.environ.setdefault``, ``os.environ.pop`` and ``name in os.environ``,
  where ``os`` (or ``environ``, ``getenv``) is what the file's imports bind;
  the name folded as ``folding`` folds strings. Assignments to
  ``os.environ[name]`` set the variable for child processes and are not
  reads.
- JavaScript and TypeScript: ``process.env.NAME``, ``process.env[name]``
  and the names destructured from ``process.env`` (``const { A, B: b } =
  process.env``), where ``process`` is Node's global (no binding of the file
  other than an import of ``process`` or ``node:process``), and Vite's
  ``import.meta.env.NAME``. No tool gives these: ``process`` is a global the
  runtime defines, typed only when the project installs ``@types/node``, so
  the syntax and the file's bindings are read.

A name with unknown text (a variable the folding cannot follow) is not
read.
"""

from dataclasses import dataclass

from .folding import Folder, text
from .http import PLACEHOLDER
from .web import _js_modules, _python_imports

GO_LOOKUPS = {
    ("os", "Getenv"): "os.Getenv",
    ("os", "LookupEnv"): "os.LookupEnv",
    ("syscall", "Getenv"): "syscall.Getenv",
}
_PYTHON_CALLS = {
    "os.getenv": "os.getenv",
    "os.environ.get": "os.environ.get",
    "os.environ.setdefault": "os.environ.setdefault",
    "os.environ.pop": "os.environ.pop",
}
_NODE_PROCESS = ("process", "node:process")


@dataclass(frozen=True)
class EnvRead:
    file: str
    line: int
    column: int  # 0-based
    name: str
    function: str  # how it is read: "os.Getenv", "process.env", ...
    via: str = ""  # the module's helper the lookup is reached through


def _known(name):
    return isinstance(name, str) and name and PLACEHOLDER not in name


def _walk(node):
    stack = [node]
    while stack:
        current = stack.pop()
        yield current
        stack.extend(reversed(current.named_children))


def go_reads(calls):
    """EnvReads of gofacts calls (go_facts.GoCall)."""
    found = []
    for call in calls:
        function = GO_LOOKUPS.get((call.declared, call.method))
        if function is None or not call.texts or call.texts[0] is None:
            continue
        for name in dict.fromkeys(call.texts[0]):
            if _known(name):
                found.append(
                    EnvRead(call.file, call.line, call.column, name, function, call.via)
                )
    return found


def python_reads(file, tree, content):
    """EnvReads of a Python file."""
    root = tree.root_node
    if b"environ" not in content and b"getenv" not in content:
        return []
    imports = _python_imports(root, content)
    folder = Folder("python", root, content)

    def origin(node):
        if node is None or node.type not in ("identifier", "attribute"):
            return None
        written = text(node, content)
        head, _, rest = written.partition(".")
        bound = imports.get(head)
        if bound is None:
            return None
        return bound + ("." + rest if rest else "")

    def add(node, name_node, function):
        if name_node is None:
            return
        name = folder.evaluate(name_node)
        if _known(name):
            found.append(
                EnvRead(
                    file,
                    node.start_point.row + 1,
                    node.start_point.column,
                    name,
                    function,
                )
            )

    found = []
    for node in _walk(root):
        if node.type == "call":
            function = _PYTHON_CALLS.get(origin(node.child_by_field_name("function")))
            arguments = node.child_by_field_name("arguments")
            if function is None or arguments is None:
                continue
            positional = [
                a
                for a in arguments.named_children
                if a.type not in ("keyword_argument", "comment")
            ]
            keyword = next(
                (
                    a.child_by_field_name("value")
                    for a in arguments.named_children
                    if a.type == "keyword_argument"
                    and text(a.child_by_field_name("name"), content) in ("key", "name")
                ),
                None,
            )
            add(node, positional[0] if positional else keyword, function)
        elif node.type == "subscript":
            if origin(node.child_by_field_name("value")) != "os.environ":
                continue
            parent = node.parent
            if (
                parent is not None
                and parent.type in ("assignment", "augmented_assignment")
                and parent.child_by_field_name("left") == node
            ):
                continue  # sets the variable
            if parent is not None and parent.type == "delete_statement":
                continue
            add(node, node.child_by_field_name("subscript"), "os.environ")
        elif node.type == "comparison_operator":
            operands = node.named_children
            operators = [c.type for c in node.children if not c.is_named]
            if (
                len(operands) == 2
                and operators in (["in"], ["not in"], ["not", "in"])
                and origin(operands[1]) == "os.environ"
            ):
                add(node, operands[0], "os.environ")
    return found


def _process_is_global(root, content):
    """Whether ``process`` in the file is Node's: nothing binds it, or an
    import of ``process``/``node:process`` does."""
    modules = _js_modules(root, content)
    if "process" in modules:
        return modules["process"] in _NODE_PROCESS
    for node in _walk(root):
        if node.type in (
            "variable_declarator",
            "required_parameter",
            "optional_parameter",
            "formal_parameters",
            "function_declaration",
            "class_declaration",
            "import_specifier",
            "namespace_import",
        ):
            for child in node.named_children:
                if child.type == "identifier" and text(child, content) == "process":
                    if node.type != "variable_declarator" or (
                        node.child_by_field_name("name") == child
                    ):
                        return False
    return True


def _env_object(node, content, process_global):
    """How ``node`` is the environment object: "process.env",
    "import.meta.env" or None."""
    if node is None or node.type != "member_expression":
        return None
    owner = node.child_by_field_name("object")
    if text(node.child_by_field_name("property"), content) != "env":
        return None
    if owner.type == "identifier" and text(owner, content) == "process":
        return "process.env" if process_global else None
    if owner.type == "meta_property" or text(owner, content) == "import.meta":
        return "import.meta.env"
    return None


def javascript_reads(file, language, tree, content):
    """EnvReads of a JavaScript or TypeScript file."""
    root = tree.root_node
    if b".env" not in content:
        return []
    process_global = _process_is_global(root, content)
    folder = Folder(language, root, content)
    found = []

    def add(node, name, function):
        if _known(name):
            found.append(
                EnvRead(
                    file,
                    node.start_point.row + 1,
                    node.start_point.column,
                    name,
                    function,
                )
            )

    for node in _walk(root):
        if node.type == "member_expression":
            function = _env_object(
                node.child_by_field_name("object"), content, process_global
            )
            if function is None:
                continue
            parent = node.parent
            if (
                parent is not None
                and parent.type
                in ("assignment_expression", "augmented_assignment_expression")
                and parent.child_by_field_name("left") == node
            ):
                continue
            add(node, text(node.child_by_field_name("property"), content), function)
        elif node.type == "subscript_expression":
            function = _env_object(
                node.child_by_field_name("object"), content, process_global
            )
            index = node.child_by_field_name("index")
            if function is None or index is None:
                continue
            parent = node.parent
            if (
                parent is not None
                and parent.type
                in ("assignment_expression", "augmented_assignment_expression")
                and parent.child_by_field_name("left") == node
            ):
                continue
            add(node, folder.evaluate(index), function)
        elif node.type == "variable_declarator":
            pattern = node.child_by_field_name("name")
            function = _env_object(
                node.child_by_field_name("value"), content, process_global
            )
            if function is None or pattern is None or pattern.type != "object_pattern":
                continue
            for item in pattern.named_children:
                if item.type == "shorthand_property_identifier_pattern":
                    add(item, text(item, content), function)
                elif item.type == "pair_pattern":
                    key = item.child_by_field_name("key")
                    if key is not None and key.type in (
                        "property_identifier",
                        "string",
                    ):
                        add(item, text(key, content).strip("'\""), function)
                elif item.type == "object_assignment_pattern":
                    left = item.child_by_field_name("left")
                    if left is not None and left.type in (
                        "shorthand_property_identifier_pattern",
                        "identifier",
                    ):
                        add(item, text(left, content), function)
    return found
