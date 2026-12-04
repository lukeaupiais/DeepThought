"""The values Python calls pass to a function's parameters.

A request or message site whose URL or destination is built from a
parameter of the function around it (``def send_request(url):
requests.get(url)``) is fixed only where the function is called. The
scip-python index says which calls those are: a call whose callee name
(``send_request(...)``, ``module.send_request(...)``, ``self.send(...)``)
the index resolves to the function's own definition. Each call's arguments
are folded in the calling file, positionally and by keyword against the
function's parameters; an argument built from parameters of the calling
function takes, in turn, what calls of that function pass, up to
``_CALL_DEPTH`` levels (``script_constants.fold_through_calls``).
"""

from .folding import Folder, python_parameters, text
from .http import PLACEHOLDER
from .script_constants import fold_through_calls

_CALL_DEPTH = 3


def _walk(node):
    stack = [node]
    while stack:
        current = stack.pop()
        yield current
        stack.extend(current.named_children)


def _receiver_offset(function, content):
    """How many leading parameters a call through an object fills itself:
    1 for an instance or class method (``self``, ``cls``), 0 for a module
    function or a ``@staticmethod``; None for a function nested in another
    function (its calls are not followed)."""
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
    return None


class PythonCalls:
    """Calls of the module's Python functions and methods, resolved by a
    scip-python index (``indexed``, a ``ScipReferences``). ``sources`` is
    {file: (tree, content)} of the analyzed Python files; a call in one of
    ``tests`` gives values only to sites in test files."""

    def __init__(self, indexed, sources, tests=()):
        self.indexed = indexed
        self.sources = sources
        self.tests = frozenset(tests)
        self._by_name = None
        self._folders = {}
        self._found = {}

    def _calls_named(self, name):
        """[(file, call node, callee name node)] of calls whose callee is
        written ``name``, ``x.name`` or ``x.y.name``."""
        if self._by_name is None:
            self._by_name = {}
            for file, (tree, content) in self.sources.items():
                for node in _walk(tree.root_node):
                    if node.type != "call":
                        continue
                    callee = node.child_by_field_name("function")
                    if callee is not None and callee.type == "attribute":
                        callee = callee.child_by_field_name("attribute")
                    if callee is None or callee.type != "identifier":
                        continue
                    self._by_name.setdefault(text(callee, content), []).append(
                        (file, node, callee)
                    )
        return self._by_name.get(name, ())

    def _folder(self, file):
        if file not in self._folders:
            tree, content = self.sources[file]
            self._folders[file] = Folder("python", tree.root_node, content)
        return self._folders[file]

    def calls(self, file, function, depth=0):
        """[({index: value}, "file:line")] for each call of the Python
        ``def`` node ``function`` of ``file`` that the index resolves."""
        key = (file, function.id, depth)
        if key in self._found:
            return self._found[key]
        self._found[key] = []  # a call cycle finds nothing more
        self._found[key] = self._calls(file, function, depth)
        return self._found[key]

    def _calls(self, file, function, depth):
        if self.indexed is None or file not in self.sources:
            return []
        content = self.sources[file][1]
        offset = _receiver_offset(function, content)
        name = function.child_by_field_name("name")
        if offset is None or name is None:
            return []
        site = (file, name.start_point.row + 1, name.start_point.column)
        parameters = python_parameters(function, content)
        index_of = {p[0]: i for i, p in enumerate(parameters) if p is not None}
        found = []
        for caller, call, callee in self._calls_named(text(name, content)):
            if caller in self.tests and file not in self.tests:
                continue
            resolved = self.indexed.definition_sites(
                caller, callee.start_point.row + 1, callee.start_point.column
            )
            if not resolved or site not in resolved:
                continue
            through = (
                call.child_by_field_name("function").type == "attribute" and offset == 1
            )
            arguments = self._arguments(call, caller, index_of, 1 if through else 0)
            if arguments is None:
                continue
            found.extend(self._expanded(caller, call, arguments, depth))
        return found

    def _arguments(self, call, caller, index_of, start):
        """{parameter index: argument node} of a call, or None when an
        argument list it cannot place (a ``*args`` before the keyword) or an
        unknown keyword makes the mapping unsure."""
        arguments = call.child_by_field_name("arguments")
        if arguments is None or arguments.type != "argument_list":
            return None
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

        def compute(f):
            return tuple(f.evaluate(arguments[i]) for i in indexes)

        def unknown(values):
            return any(PLACEHOLDER in v for v in values)

        outer = None
        if depth + 1 < _CALL_DEPTH:

            def outer(function, caller=caller):
                return self.calls(caller, function, depth + 1)

        results = []
        for values, calls in fold_through_calls(folder, compute, outer, unknown):
            for named in calls or (where,):
                results.append((dict(zip(indexes, values)), named))
        return results
