"""JavaScript/TypeScript scripts: values across modules, and calls.

Names imported from other modules, re-exports, tsconfig ``paths`` and enum
members are the TypeScript compiler's to resolve (``ts_facts``); what is
left here is the globals the Angular CLI ``define`` option of the project
compiling a file replaces with a string literal, and the calls of each
module-level function (``ScriptCalls``), for values passed as arguments.
"""

import contextvars
import json
import re

from .folding import (
    _JS_CLASSES,
    MISSING,
    Arguments,
    Fields,
    Folder,
    _heritage,
    _returned,
    several_returned,
    ALTERNATIVES,
    ITEMS,
    lists_fold,
    lists_folding,
    null_literals,
    text,
)
from ..routes.http import PLACEHOLDER
from ..model import CallSite

_CONFLICT = object()


def _module_text(node, content):
    return text(node, content)[1:-1] if node is not None else None


def _js_string_literal(value):
    """The text of a JavaScript string literal written as ``value``, or None."""
    if not isinstance(value, str):
        return None
    match = re.fullmatch(r"\s*(['\"])((?:(?!\1)[^\\])*)\1\s*", value)
    return match.group(2) if match else None


def angular_defines(path, content):
    """[(directory, {global: string value or None})] of an angular.json: each
    project's ``build`` target ``define`` options (the options and every
    configuration), for the files under the project's source root. A global
    defined as anything other than one string literal is None."""
    try:
        workspace = json.loads(content)
    except ValueError:
        return []
    projects = workspace.get("projects") if isinstance(workspace, dict) else None
    if not isinstance(projects, dict):
        return []
    base = path.rpartition("/")[0]
    found = []
    for project in projects.values():
        if not isinstance(project, dict):
            continue
        build = (project.get("architect") or project.get("targets") or {}).get("build")
        if not isinstance(build, dict):
            continue
        options = [build.get("options")]
        configurations = build.get("configurations")
        if isinstance(configurations, dict):
            options.extend(configurations.values())
        values = {}
        for option in options:
            define = option.get("define") if isinstance(option, dict) else None
            if not isinstance(define, dict):
                continue
            for name, value in define.items():
                literal = _js_string_literal(value)
                if name in values and values[name] != literal:
                    literal = None
                values[name] = literal
        if not values:
            continue
        directory = project.get("sourceRoot") or project.get("root") or ""
        if not isinstance(directory, str):
            continue
        directory = "/".join(p for p in (base, directory.strip("/")) if p)
        found.append((directory, values))
    return found


class ScriptConstants:
    """The repository's scripts and what the TypeScript compiler says of
    them.

    ``sources`` is {file: (tree, content, language)}; ``compiler`` the
    ``ts_facts.TsFacts`` of those files, whose values the folders of the
    files take (``folding.compiler_values``); ``defines`` the list
    ``angular_defines`` gives for every angular.json."""

    def __init__(self, sources, compiler, defines=()):
        self.sources = sources
        self.compiler = compiler
        self.defines = list(defines)

    def resolve(self, file, module):
        """The repository file the compiler resolves ``file``'s import of
        ``module`` to, or None."""
        return self.compiler.modules.get((file, module))

    def externals(self, file):
        """{name: value} of the globals defined for ``file``: by the
        innermost Angular project around it."""
        best = None
        for directory, values in self.defines:
            if (not directory or file.startswith(directory + "/")) and (
                best is None or len(directory) > len(best[0])
            ):
                best = (directory, values)
        if best is None:
            return {}
        return {k: v for k, v in best[1].items() if v is not None}


def function_name(function):
    """The module-level name of a function: a ``function`` declaration, or a
    ``const``/``let``/``var`` at the top level whose value is the function;
    None otherwise."""
    parent = function.parent
    if function.type in ("function_declaration", "generator_function_declaration"):
        name = function.child_by_field_name("name")
        holder = parent
    elif parent is not None and parent.type == "variable_declarator":
        if parent.child_by_field_name("value") != function:
            return None
        name = parent.child_by_field_name("name")
        holder = parent.parent
        holder = holder.parent if holder is not None else None
    else:
        return None
    if holder is not None and holder.type == "export_statement":
        holder = holder.parent
    if name is None or name.type != "identifier":
        return None
    if holder is None or holder.type != "program":
        return None
    return name


def object_member_name(function):
    """``holder.key`` of a function that is a member of an object literal
    held by a module-level ``const`` (``const api = { get: (url) => ...,
    post(url, body) {...} }``), which code calls as ``api.get(...)``; None
    otherwise."""
    if function.type == "method_definition":
        key, literal = function.child_by_field_name("name"), function.parent
    else:
        pair = function.parent
        if pair is None or pair.type != "pair":
            return None
        if pair.child_by_field_name("value") != function:
            return None
        key, literal = pair.child_by_field_name("key"), pair.parent
    if key is None or key.type not in ("property_identifier", "identifier"):
        return None
    if literal is None or literal.type != "object":
        return None
    declarator = literal.parent
    if declarator is None or declarator.type != "variable_declarator":
        return None
    if declarator.child_by_field_name("value") != literal:
        return None
    holder = declarator.child_by_field_name("name")
    declaration = declarator.parent
    if (
        holder is None
        or holder.type != "identifier"
        or declaration is None
        or declaration.type != "lexical_declaration"
        or not declaration.children
        or declaration.children[0].type != "const"
    ):
        return None
    top = declaration.parent
    if top is not None and top.type == "export_statement":
        top = top.parent
    if top is None or top.type != "program":
        return None
    return f"{holder.text.decode()}.{key.text.decode()}"


def _object_key(holder, key, content):
    """The ``key`` name node of the object literal a declared ``holder``
    name is given (``const holder = { key(...) {...} }``, ``{ key: (...) =>
    ... }``), or None."""
    declarator = holder.parent
    literal = (
        declarator.child_by_field_name("value") if declarator is not None else None
    )
    while literal is not None and literal.type in (
        "as_expression",
        "satisfies_expression",
        "parenthesized_expression",
    ):
        literal = literal.named_children[0] if literal.named_children else None
    if literal is None or literal.type != "object":
        return None
    for member in literal.named_children:
        named = member.child_by_field_name(
            "name" if member.type == "method_definition" else "key"
        )
        if member.type in ("method_definition", "pair") and named is not None:
            if named.type == "property_identifier" and text(named, content) == key:
                return named
    return None


_FIELD_FUNCTIONS = ("arrow_function", "function_expression", "function")
_CLASS_FIELDS = ("public_field_definition", "field_definition")


def method_name(function):
    """The name of a class method (not static, not an accessor) that calls
    of ``this.name(...)`` in its class reach, or of an instance field whose
    value is the function (``doFetch = async (url) => ...``); None
    otherwise."""
    field = function.parent
    if (
        function.type in _FIELD_FUNCTIONS
        and field is not None
        and field.type in _CLASS_FIELDS
        and field.child_by_field_name("value") == function
    ):
        if field.parent is None or field.parent.type != "class_body":
            return None
        if any(c.type == "static" for c in field.children):
            return None
        name = field.child_by_field_name("name")
        if name is None or name.type != "property_identifier":
            return None
        return name
    if function.type != "method_definition":
        return None
    parent = function.parent
    if parent is None or parent.type != "class_body":
        return None
    if any(c.type in ("static", "get", "set") for c in function.children):
        return None
    name = function.child_by_field_name("name")
    if name is None or name.type != "property_identifier":
        return None
    return name


_THIS_BREAKERS = (
    "function_declaration",
    "function_expression",
    "function",
    "generator_function",
    "generator_function_declaration",
    "class_body",
)


def script_callee(call):
    """The function a call expression calls. tree-sitter-typescript reads
    ``await f<T>(x)`` as a call of ``await f``: the awaited name is the
    callee."""
    function = call.child_by_field_name("function")
    if (
        function is not None
        and function.type == "await_expression"
        and call.child_by_field_name("type_arguments") is not None
        and function.named_children
    ):
        return function.named_children[0]
    return _unwrapped(function)


# Wrappers that leave the value as it is: parentheses and TypeScript's type
# assertions (``(x.m as Handler)(...)``, ``x.m!(...)``).
_VALUE_WRAPPERS = (
    "parenthesized_expression",
    "as_expression",
    "satisfies_expression",
    "non_null_expression",
    "type_assertion",
)


def _unwrapped(node):
    """``node`` without the parentheses and type assertions around it."""
    while node is not None and node.type in _VALUE_WRAPPERS:
        inner = [c for c in node.named_children if c.type != "comment"]
        if not inner:
            return node
        # ``x as T``/``<T>x``: the expression is the one child not a type.
        value = next(
            (
                c
                for c in inner
                if not c.type.endswith("type")
                and c.type
                not in (
                    "type_identifier",
                    "type_arguments",
                    "predefined_type",
                    "union_type",
                    "literal_type",
                    "function_type",
                    "generic_type",
                )
            ),
            None,
        )
        if value is None:
            return node
        node = value
    return node


_callee = script_callee


def _forwarded(callee):
    """The names a call of ``callee`` calls with its own arguments: the
    name itself (``f(x)``), the function a wrapper call is given first
    (``retry(f)(x)``, as ``useCallback(fn, deps)`` and ``debounce(fn)``
    return a function that calls it with the same arguments), and either
    branch of a conditional (``(again ? retry(f) : f)(x)``)."""
    callee = _unwrapped(callee)
    if callee is None:
        return []
    if callee.type == "identifier":
        return [callee]
    if callee.type == "ternary_expression":
        return [
            name
            for branch in ("consequence", "alternative")
            for name in _forwarded(callee.child_by_field_name(branch))
        ]
    if callee.type == "call_expression":
        given = callee.child_by_field_name("arguments")
        first = next(
            (
                c
                for c in (given.named_children if given is not None else ())
                if c.type != "comment"
            ),
            None,
        )
        first = _unwrapped(first)
        if first is not None and first.type == "identifier":
            return [first]
    return []


def _this_is_class(node, body):
    """``this`` at ``node`` is an instance of the class whose body is
    ``body``: no ordinary function or other class lies in between."""
    current = node.parent
    while current is not None:
        if current.id == body.id:
            return True
        if current.type in _THIS_BREAKERS:
            return False
        current = current.parent
    return False


def _assigns_this(cls, name, content):
    """Code of the class ``cls`` assigns ``this.NAME``."""
    stack = [cls]
    while stack:
        node = stack.pop()
        stack.extend(node.named_children)
        target = None
        if node.type in ("assignment_expression", "augmented_assignment_expression"):
            target = node.child_by_field_name("left")
        elif node.type == "update_expression":
            target = node.child_by_field_name("argument")
        if (
            target is not None
            and target.type == "member_expression"
            and target.child_by_field_name("object").type == "this"
            and text(target.child_by_field_name("property"), content) == name
        ):
            return True
    return False


def _constructor_value(cls, name, content):
    """The value node of the one ``this.NAME = value`` statement written
    directly in the body of the constructor of ``cls``, when nothing else in
    the class assigns ``this.NAME``; None otherwise."""
    body = cls.child_by_field_name("body")
    constructor = next(
        (
            m
            for m in (body.named_children if body is not None else ())
            if m.type == "method_definition"
            and text(m.child_by_field_name("name"), content) == "constructor"
        ),
        None,
    )
    block = constructor.child_by_field_name("body") if constructor else None
    if block is None:
        return None
    found = []
    for statement in block.named_children:
        expression = (
            statement.named_children[0]
            if statement.type == "expression_statement" and statement.named_children
            else None
        )
        if expression is None or expression.type != "assignment_expression":
            continue
        target = expression.child_by_field_name("left")
        if (
            target is not None
            and target.type == "member_expression"
            and target.child_by_field_name("object").type == "this"
            and text(target.child_by_field_name("property"), content) == name
        ):
            found.append(expression)
    if len(found) != 1:
        return None
    count, stack = 0, [cls]
    while stack:
        node = stack.pop()
        stack.extend(node.named_children)
        target = None
        if node.type in ("assignment_expression", "augmented_assignment_expression"):
            target = node.child_by_field_name("left")
        elif node.type == "update_expression":
            target = node.child_by_field_name("argument")
        if (
            target is not None
            and target.type == "member_expression"
            and target.child_by_field_name("object").type == "this"
            and text(target.child_by_field_name("property"), content) == name
        ):
            count += 1
    return found[0].child_by_field_name("right") if count == 1 else None


def _constructor_parameters(cls, content):
    """The parameter nodes of the constructor of ``cls`` (``[]`` without
    one), None when one is a rest parameter."""
    body = cls.child_by_field_name("body")
    constructor = next(
        (
            m
            for m in (body.named_children if body is not None else ())
            if m.type == "method_definition"
            and text(m.child_by_field_name("name"), content) == "constructor"
        ),
        None,
    )
    if constructor is None:
        return []
    listed = constructor.child_by_field_name("parameters")
    found = []
    for parameter in listed.named_children if listed is not None else ():
        if parameter.type == "comment":
            continue
        pattern = parameter.child_by_field_name("pattern") or parameter
        if pattern.type in ("rest_pattern", "rest_parameter"):
            return None
        if pattern.type == "assignment_pattern":
            pattern = pattern.child_by_field_name("left")
        found.append(pattern)
    return found


def _parameter_index(cls, node, content):
    """The position of the constructor parameter of ``cls`` the identifier
    ``node`` names, else None."""
    if node is None or node.type != "identifier":
        return None
    listed = _constructor_parameters(cls, content) or ()
    names = [text(p, content) if p.type == "identifier" else None for p in listed]
    name = text(node, content)
    return names.index(name) if names.count(name) == 1 else None


def _super_arguments(cls, content):
    """The argument nodes of the one ``super(...)`` statement written
    directly in the body of the constructor of ``cls``; None without one,
    or when an argument is spread."""
    body = cls.child_by_field_name("body")
    constructor = next(
        (
            m
            for m in (body.named_children if body is not None else ())
            if m.type == "method_definition"
            and text(m.child_by_field_name("name"), content) == "constructor"
        ),
        None,
    )
    block = constructor.child_by_field_name("body") if constructor else None
    calls = []
    for statement in block.named_children if block is not None else ():
        expression = (
            statement.named_children[0]
            if statement.type == "expression_statement" and statement.named_children
            else None
        )
        if (
            expression is not None
            and expression.type == "call_expression"
            and expression.child_by_field_name("function").type == "super"
        ):
            calls.append(expression)
    if len(calls) != 1:
        return None
    arguments = calls[0].child_by_field_name("arguments")
    found = [
        a
        for a in (arguments.named_children if arguments is not None else ())
        if a.type != "comment"
    ]
    if any(a.type == "spread_element" for a in found):
        return None
    return found


def _known_start(value):
    """``value`` when it is text whose start is known, else None: a value
    handed through a constructor whose leading part did not fold could
    match any address ending the same way."""
    if isinstance(value, str) and value and not value.startswith(PLACEHOLDER):
        return value
    return None


def _called_value(folder, value, arguments, depth):
    """What the function ``value`` names returns (folded in ``folder``)
    with its parameters taking ``arguments``, when that is a string."""
    function = folder.function_value(value) if value is not None else None
    if function is None:
        return None
    returned = _returned(function.child_by_field_name("body"))
    if returned is None:
        return None
    found = folder.with_arguments(function, arguments).evaluate(returned, depth + 1)
    return found if isinstance(found, str) else None


class _SubclassFields:
    """The values a concrete subclass gives instance members: the
    initializer of the nearest field declaration from the subclass up to
    (not including) the class whose members are read, or the one value its
    own constructor assigns the member, folded in the declaring module.
    Field initializers and constructor bodies of a subclass run after the
    base constructor returns, so either wins over what the base assigns. A
    member a constructor parameter property declares, or that the declaring
    module assigns through ``this`` elsewhere, has none. A member the
    constructor of a class above assigns from one of its parameters
    (``this.baseRoute = baseRoute``) holds what the class below hands that
    parameter in its ``super(...)`` call (``_handed``)."""

    def __init__(self, folder_of, node, file, above, files, top=None, beyond=()):
        self.folder_of = folder_of
        self.node = node
        self.file = file
        self.above = above
        self.files = files
        # (file, node) of the class whose members are read.
        self.top = top
        # [(file, node)] of the bases above that class, nearest first, in
        # its own module or others: a member none of the classes below
        # gives holds what they give.
        self.beyond = list(beyond)
        self._values = {}

    def _chain(self):
        """[(folder, class node)] from the subclass up to the class whose
        members are read, then on through the bases its own file declares
        (where that class's code finds a constructor-assigned member)."""
        found = []
        node, file = self.node, self.file
        while node is not None:
            found.append((self.folder_of(file), node))
            if node.id not in self.above:
                break
            base = self.above[node.id][1]
            file = self.files.get(base.id)
            if file is None and self.top is not None and base.id == self.top[1].id:
                file = self.top[0]
            node = base if file is not None else None
        if found and self.top is not None and found[-1][1].id == self.top[1].id:
            folder, node = found[-1]
            seen = {node.id}
            node = folder._base_class(node)
            while node is not None and node.id not in seen:
                seen.add(node.id)
                found.append((folder, node))
                node = folder._base_class(node)
        return found

    def _handed(self, name):
        """(folder, node) of the argument handed through ``super(...)`` calls
        to the nearest constructor above the subclass that assigns
        ``this.NAME`` from its parameter (directly, or as a parameter
        property): the argument each class below passes at that position,
        followed down while it is that class's own constructor parameter.
        None when no such chain gives one."""
        chain = self._chain()
        for level, (folder, node) in enumerate(chain):
            if level == 0:
                continue
            content = folder.content
            fields, parameter = folder._fields(node, name)
            index = None
            if parameter is not None:
                listed = _constructor_parameters(node, content) or []
                pattern = parameter.child_by_field_name("pattern")
                index = next(
                    (i for i, p in enumerate(listed) if p.id == pattern.id), None
                )
            elif not fields or fields[0].child_by_field_name("value") is None:
                index = _parameter_index(
                    node, _constructor_value(node, name, content), content
                )
            if index is None:
                if fields or parameter is not None:
                    return None  # declared here with a value of its own
                continue
            # Down the chain: what each class's super(...) passes there.
            for below in range(level - 1, -1, -1):
                handing, cls = chain[below]
                if _constructor_parameters(cls, handing.content) == [] and not any(
                    m.type == "method_definition"
                    and text(m.child_by_field_name("name"), handing.content)
                    == "constructor"
                    for m in cls.child_by_field_name("body").named_children
                ):
                    if below == 0:
                        return None
                    continue  # no constructor: its arguments pass through
                arguments = _super_arguments(cls, handing.content)
                if arguments is None or index >= len(arguments):
                    return None
                argument = arguments[index]
                inner = _parameter_index(cls, argument, handing.content)
                if inner is None or below == 0:
                    return handing, argument
                index = inner
            return None
        return None

    def get(self, name, default=None):
        if name not in self._values:
            self._values[name] = self._value(name)
        value = self._values[name]
        return default if value is None else value

    def _value(self, name):
        node, file = self.node, self.file
        start = self.folder_of(file).content
        while node is not None:
            folder = self.folder_of(file)
            content = folder.content
            fields, parameter = folder._fields(node, name)
            if parameter is not None or len(fields) > 1:
                return None
            assigned = _constructor_value(node, name, content)
            if assigned is not None and not (
                fields and fields[0].child_by_field_name("value") is not None
            ):
                return folder.argument(assigned)
            if fields:
                value = fields[0].child_by_field_name("value")
                if value is None or any(
                    _assigns_this(c, name, t)
                    for c, t in ((self.node, start), (node, content))
                ):
                    return None
                return folder.argument(value)
            node, file = (
                (self.above[node.id][1], self.files.get(self.above[node.id][1].id))
                if node.id in self.above
                else (None, None)
            )
            if node is not None and file is None:
                break  # the class whose members are read
        handed = self._handed(name)
        if handed:
            return _known_start(handed[0].argument(handed[1]))
        for file, node in self.beyond:
            folder = self.folder_of(file)
            content = folder.content
            fields, parameter = folder._fields(node, name)
            if parameter is not None or len(fields) > 1:
                return None
            assigned = _constructor_value(node, name, content)
            if assigned is not None and not (
                fields and fields[0].child_by_field_name("value") is not None
            ):
                return folder.argument(assigned)
            if fields:
                value = fields[0].child_by_field_name("value")
                if value is None or _assigns_this(node, name, content):
                    return None
                return folder.argument(value)
        return None

    def called(self, name, arguments, depth=0):
        """What ``this.NAME(...)`` returns for this subclass's instances when
        the nearest declaration of NAME from the subclass up to (not
        including) the class whose code calls it is a field holding a
        function (written in place or named: ``itemRoute = routes.itemOf``),
        with that function's parameters taking ``arguments``; None
        otherwise."""
        node, file = self.node, self.file
        while node is not None:
            folder = self.folder_of(file)
            fields, parameter = folder._fields(node, name)
            if parameter is not None or len(fields) > 1:
                return None
            if not fields and folder._methods(node, name):
                return None  # a method of its own: not followed here
            if fields:
                value = fields[0].child_by_field_name("value")
                return _called_value(folder, value, arguments, depth)
            node, file = (
                (self.above[node.id][1], self.files.get(self.above[node.id][1].id))
                if node.id in self.above
                else (None, None)
            )
            if node is not None and file is None:
                break
        # A function handed to the base constructor (super(r, (id) => ...)).
        handed = self._handed(name)
        if handed is None:
            return None
        return _known_start(_called_value(*handed, arguments, depth))

    def __eq__(self, other):
        return self is other

    def __hash__(self):
        return id(self)


class _InheritedMembers(_SubclassFields):
    """What a concrete class's bases, one of them in another module, give
    its instances, for code of the class itself: a member read follows the
    class and its bases up (``_SubclassFields`` with no class above it),
    and ``this.NAME(...)`` of a method a base declares is that method's
    returned value folded in the base's module for this class's instances,
    its parameters taking the call's arguments."""

    def called(self, name, arguments, depth=0):
        value = super().called(name, arguments, depth)
        if value is not None:
            return value
        chain = self._chain()
        for level, (folder, node) in enumerate(chain):
            fields, parameter = folder._fields(node, name)
            methods = folder._methods(node, name)
            if parameter is not None or fields or len(methods) > 1:
                return None
            if not methods:
                continue
            if level == 0:
                return None  # its own method: folded where it is
            method = methods[0]
            returned = _returned(method.child_by_field_name("body"))
            if returned is None:
                returned = several_returned(method)
            if returned is None:
                return None
            below = {n.id: self.files[n.id] for _, n in chain[:level]}
            given = _SubclassFields(
                self.folder_of,
                self.node,
                self.file,
                self.above,
                below,
                top=(self.files[node.id], node),
            )
            inner = folder.with_arguments(method, arguments)
            inner.substitutions[node.id] = given
            if isinstance(returned, list):
                found = inner.returned_value(returned, depth + 1)
            else:
                found = inner.evaluate(returned, depth + 1)
            return found if isinstance(found, str) else None
        return None


class ScriptCalls:
    """The values that calls of a module-level function pass to its
    parameters: calls in the function's own module, and in modules that
    import it by name, or import the module as a namespace and call
    ``ns.name(...)``."""

    def __init__(self, constants):
        self.constants = constants
        self._importers = None
        self._imported = None
        self._extending = None
        # ``indexed_calls.IndexedCalls`` of the scripts, when there is an
        # index: it finds a class's subclasses.
        self.indexed = None
        self._found = {}

    def _imports(self):
        """{(target file, exported name): [(importing file, local name)]}.
        An import of a name another module re-exports
        (``export { f } from './f'``, ``export * from './f'``) is also an
        import of the module that declares it."""
        if self._importers is None:
            self._importers = {}
            constants = self.constants
            reexports = self._reexports()
            for file, (tree, content, _) in constants.sources.items():
                for node in tree.root_node.named_children:
                    if node.type != "import_statement":
                        continue
                    source = _module_text(node.child_by_field_name("source"), content)
                    target = constants.resolve(file, source) if source else None
                    if target is None:
                        continue
                    for clause in node.named_children:
                        if clause.type != "import_clause":
                            continue
                        for item in clause.named_children:
                            if item.type == "identifier":
                                # import local from './m': the module's
                                # default export.
                                self._importers.setdefault(
                                    (target, self._default_name(target)), []
                                ).append((file, text(item, content)))
                                continue
                            if item.type == "namespace_import":
                                local = text(item.named_children[-1], content)
                                self._importers.setdefault((target, "*"), []).append(
                                    (file, local)
                                )
                                continue
                            if item.type != "named_imports":
                                continue
                            for spec in item.named_children:
                                if spec.type != "import_specifier":
                                    continue
                                name = text(spec.child_by_field_name("name"), content)
                                alias = spec.child_by_field_name("alias")
                                local = text(alias, content) if alias else name
                                for key in _declared_by(reexports, target, name):
                                    self._importers.setdefault(key, []).append(
                                        (file, local)
                                    )
        return self._importers

    def _default_name(self, file):
        """The name of the module-level declaration ``file`` exports as its
        default (``export default name``, ``export default function name``),
        "default" for an anonymous one (``export default (x) => ...``)."""
        if file not in self.constants.sources:
            return "default"
        tree, content, _ = self.constants.sources[file]
        for node in tree.root_node.named_children:
            if node.type != "export_statement" or not any(
                c.type == "default" for c in node.children
            ):
                continue
            value = node.child_by_field_name("value") or node.child_by_field_name(
                "declaration"
            )
            if value is None:
                return "default"
            if value.type == "identifier":
                return text(value, content)
            named = value.child_by_field_name("name")
            return text(named, content) if named is not None else "default"
        return "default"

    def _reexports(self):
        """{file: ({exported name: (module, its name)}, [modules of
        ``export *``])} of the modules that re-export names."""
        constants = self.constants
        found = {}
        for file, (tree, content, _) in constants.sources.items():
            for node in tree.root_node.named_children:
                source = (
                    node.child_by_field_name("source")
                    if node.type == "export_statement"
                    else None
                )
                if source is None:
                    continue
                module = _module_text(source, content)
                target = constants.resolve(file, module) if module else None
                if target is None:
                    continue
                named, stars = found.setdefault(file, ({}, []))
                clause = next(
                    (c for c in node.named_children if c.type == "export_clause"), None
                )
                if clause is None:
                    if not any(c.type == "namespace_export" for c in node.children):
                        stars.append(target)
                    continue
                for spec in clause.named_children:
                    if spec.type != "export_specifier":
                        continue
                    name = text(spec.child_by_field_name("name"), content)
                    alias = spec.child_by_field_name("alias")
                    named[text(alias, content) if alias else name] = (target, name)
        return found

    def calls(self, file, name, method=None, depth=0):
        """[({index: value}, "file:line")] for each call of the module-level
        function ``name`` of ``file``, or, with ``method`` (a class method
        node), of ``this.name(...)`` in the method's class: the arguments
        folded in the calling module (none from a spread argument on). An
        argument built from parameters of the calling function takes, in
        turn, what calls of that function pass (``_CALL_DEPTH`` levels)."""
        key = (
            file,
            name,
            method.id if method is not None else None,
            depth,
            lists_folding(),
            _NEEDED.get(),
        )
        if key not in self._found:
            self._found[key] = []  # a call cycle finds nothing more
            if method is not None and method.type in _JS_CLASSES:
                # The subclasses the index resolves (through re-exports and
                # path aliases), else those its importers declare.
                found = (
                    self.indexed.calls(file, method) if self.indexed is not None else []
                )
                self._found[key] = (
                    found
                    or self._subclass_values(file, name, method)
                    or self._inherited_values(file, method)
                )
            elif method is not None and _local_function(method):
                self._found[key] = self._local_calls(
                    file, name, method, depth
                ) + self._indexed_value_calls(file, method, depth)
            elif (
                method is not None
                and method.type in _SCRIPT_VALUES
                and method.parent is not None
                and method.parent.type == "arguments"
            ):
                # A function value given to a wrapper call whose result a
                # name holds (``const get = useCallback((url) => ..., [])``).
                self._found[key] = self._indexed_value_calls(file, method, depth)
            elif method is not None and _member_value(method):
                # A function value an object literal's member holds (``{ get:
                # (url) => ... }`` returned by a hook).
                self._found[key] = self._indexed_value_calls(file, method, depth)
            elif method is not None:
                self._found[key] = self._method_calls(file, name, method, depth)
            else:
                self._found[key] = self._function_calls(file, name, depth)
        return self._found[key]

    def _function_calls(self, file, name, depth):
        imports = self._imports()
        callers = (
            [(file, name, True)]
            + [
                (caller, local, False)
                for caller, local in imports.get((file, name), [])
            ]
            # import * as ns: ns.name(...)
            + [
                (caller, f"{local}.{name}", False)
                for caller, local in imports.get((file, "*"), [])
            ]
        )
        if "." in name:
            # A member of a module-level object: holder.key(...) here, and
            # local.key(...) where the holder is imported by name.
            holder, _, key = name.partition(".")
            callers = [(file, name, True)] + [
                (caller, f"{local}.{key}", False)
                for caller, local in imports.get((file, holder), [])
            ]
        found = []
        seen = set()
        for caller, local, own in callers:
            tree, content, language = self.constants.sources[caller]
            folder = Folder(
                language, tree.root_node, content, self.constants.externals(caller)
            )
            stack = [tree.root_node]
            while stack:
                node = stack.pop()
                stack.extend(node.named_children)
                if node.type != "call_expression":
                    continue
                function = _callee(node)
                if text(function, content) != local:
                    continue
                if function.type == "member_expression":
                    function = function.child_by_field_name("object")
                    if function.type != "identifier":
                        continue
                    if own:
                        # holder.key(...) of the module's own object literal
                        bound = folder.binding(function)
                        if bound is None or folder.scope_of(bound[0]) is not (
                            folder.root
                        ):
                            continue
                    elif folder._bound(function):
                        continue
                elif function.type != "identifier":
                    continue
                elif own:
                    # The name must be the module's own declaration.
                    bound = folder.binding(function)
                    if bound is None and folder._bound(function):
                        continue
                    if bound is not None and function_name(bound[1]) is None:
                        continue
                elif folder._bound(function):
                    continue  # shadowed by a local name
                seen.add((caller, node.id))
                found.extend(self._call(folder, node, caller, depth))
        found.extend(self._indexed_function_calls(file, name, depth, seen))
        return found

    def _indexed_function_calls(self, file, name, depth, seen):
        """Calls of the module-level function ``name`` of ``file`` that its
        name in the caller does not show: those the index resolves to it
        through what holds it (an object's property it is given as,
        ``const api: Api = { send }`` called as ``api.send(...)``). A
        ``holder.key`` name is the function written as the ``key`` member of
        the module-level object ``holder``: calls the index resolves to the
        member. None without an index."""
        if self.indexed is None:
            return []
        tree, content, _ = self.constants.sources[file]
        named = None
        name, _, key = name.partition(".")
        for statement in tree.root_node.named_children:
            if statement.type == "export_statement":
                statement = statement.child_by_field_name("declaration") or next(
                    iter(statement.named_children), statement
                )
            if statement.type in (
                "function_declaration",
                "generator_function_declaration",
            ):
                candidate = statement.child_by_field_name("name")
                if candidate is not None and text(candidate, content) == name:
                    named = candidate
            elif statement.type in ("lexical_declaration", "variable_declaration"):
                for declarator in statement.named_children:
                    candidate = declarator.child_by_field_name("name")
                    if (
                        declarator.type == "variable_declarator"
                        and candidate is not None
                        and text(candidate, content) == name
                    ):
                        named = candidate
        if named is not None and key:
            named = _object_key(named, key, content)
            name = key
        if named is None:
            return []
        site = (file, named.start_point.row + 1, named.start_point.column)
        found = []
        for caller, call, resolved in self.indexed._callers(name, site):
            if not resolved or (caller, call.id) in seen:
                continue
            if caller in self.indexed.tests and file not in self.indexed.tests:
                continue
            if caller not in self.constants.sources:
                continue
            seen.add((caller, call.id))
            found.extend(self._call(self._folder(caller), call, caller, depth))
        return found

    def _call(self, folder, node, caller, depth, chosen=None):
        """[({index: value}, "file:line")] of a call: its arguments, or,
        when they are built from parameters of one function around the call,
        the arguments each call of that function gives them. ``chosen``, the
        index of a computed callee (``obj[verb](...)``), is folded with them
        under ``_CHOSEN``."""
        needed = _NEEDED.get()
        if needed is not None and chosen is not None:
            needed = needed | {_CHOSEN}
        folder.parameters_seen = {}
        folder.indexes_seen = {}
        call = _call(folder, node, caller, chosen)
        if call is None:
            return []
        values, site = call
        narrowed = needed is not None and not values.spread
        if narrowed:
            # Only the arguments the value folded needs (or the properties
            # of an object argument it reads): others left unknown do not
            # send it further out.
            values_needed = {item: _needed_value(values, item) for item in needed}
            if depth >= _CALL_DEPTH or not _has_unknown(values_needed):
                return [call]
        elif depth >= _CALL_DEPTH or not _has_unknown(values):
            return [call]
        functions = folder.parameters_seen
        if narrowed:
            # The functions whose parameters what is needed reads.
            read = set()
            for item in needed:
                read |= set(_needed_reads(values, item))
            functions = {i: f for i, f in functions.items() if i in read} or functions
        if len(functions) != 1:
            return [call]
        function = next(iter(functions.values()))
        outer = _callable_name(function, folder.content)
        if outer is None:
            return [call]
        name, method = outer
        further = None
        if narrowed:
            further = set()
            for item in needed:
                further |= _needed_reads(values, item).get(function.id, set())
        token = _NEEDED.set(frozenset(further) if further else None)
        try:
            found = self.calls(caller, name, method, depth + 1)
        finally:
            _NEEDED.reset(token)
        if not found:
            return [call]
        passed = []
        for arguments, outer_site in found:
            given = _call(
                folder.with_arguments(function, arguments), node, caller, chosen
            )
            if given is not None and given[0] != values:
                # The outer call reaches the site through this one.
                through = (*getattr(outer_site, "through", ()), site)
                passed.append((given[0], CallSite(outer_site, through)))
        return passed or [call]

    def base_of(self, file, cls):
        """(file, class node, folder) of the class in another module that
        ``cls`` (a class of ``file``) extends, through an import of it by
        name or as a namespace (``extends ns.Base``); None otherwise."""
        base = _heritage(cls)
        if file not in self.constants.sources or base is None:
            return None
        content = self.constants.sources[file][1]
        written = text(base, content)
        if self._imported is None:
            self._imported = {}
            for key, importers in self._imports().items():
                for importer in importers:
                    self._imported.setdefault(importer, set()).add(key)
        if base.type == "identifier":
            keys = self._imported.get((file, written), set())
        elif base.type == "member_expression" and written.count(".") == 1:
            space, name = written.split(".")
            keys = {
                (target, name)
                for target, star in self._imported.get((file, space), set())
                if star == "*"
            }
        else:
            return None
        found = []
        for target, name in keys:
            if target not in self.constants.sources or target == file:
                continue
            tree, target_content, _ = self.constants.sources[target]
            for node in tree.root_node.named_children:
                declared = node.child_by_field_name("declaration") or node
                if declared.type in _JS_CLASSES:
                    named = declared.child_by_field_name("name")
                    if named is not None and text(named, target_content) == name:
                        found.append((target, declared))
        if len(found) != 1:
            return None
        target, node = found[0]
        return target, node, self._folder(target)

    def bases(self, file, cls):
        """[(file, class node)] of the classes ``cls`` (a class of ``file``)
        extends, nearest first: in its own module, then through imports in
        others (``base_of``)."""
        found, seen = [], {cls.id}
        node, at = cls, file
        while True:
            base = self._folder(at)._base_class(node)
            above = (at, base) if base is not None else self.base_of(at, node)
            if above is None or above[1].id in seen:
                return found
            seen.add(above[1].id)
            found.append(above[:2])
            at, node = above[0], above[1]

    def _inherited_values(self, file, cls):
        """[(members, "file:line")] for a concrete class ``cls`` of ``file``
        whose bases, one of them in another module, give members its own
        code reads (``_InheritedMembers``); [] otherwise."""
        if cls.type == "abstract_class_declaration":
            return []
        bases = self.bases(file, cls)
        if all(at == file for at, _ in bases):
            return []
        above, files = {}, {cls.id: file}
        below = cls
        for at, node in bases:
            above[below.id] = (files[below.id], node)
            files[node.id] = at
            below = node
        members = _InheritedMembers(self._folder, cls, file, above, files)
        return [(members, f"{file}:{cls.start_point.row + 1}")]

    def _folder(self, file):
        tree, content, language = self.constants.sources[file]
        return Folder(language, tree.root_node, content, self.constants.externals(file))

    def _classes(self):
        """{file: [(class node, extended expression text)]} of the classes
        that extend something."""
        if self._extending is None:
            self._extending = {}
            for file, (tree, content, _) in self.constants.sources.items():
                stack = [tree.root_node]
                while stack:
                    node = stack.pop()
                    stack.extend(node.named_children)
                    if node.type in _JS_CLASSES:
                        base = _heritage(node)
                        if base is not None and base.type in (
                            "identifier",
                            "member_expression",
                        ):
                            self._extending.setdefault(file, []).append(
                                (node, text(base, content))
                            )
        return self._extending

    def _subclasses(self, file, name, cls):
        """[(file, class node, base class node)] of the classes that extend
        the class ``name`` of ``file`` (``cls``), at any depth: in its own
        module, and in modules that import it by name or as a namespace."""
        imports = self._imports()
        found, seen = [], {(file, cls.id)}
        frontier = [(file, name, cls)]
        while frontier:
            file, name, cls = frontier.pop()
            referrers = (
                [(file, name)]
                + imports.get((file, name), [])
                + [(c, f"{local}.{name}") for c, local in imports.get((file, "*"), [])]
            )
            for referrer, local in referrers:
                tree, content, language = self.constants.sources[referrer]
                folder = None
                for node, base in self._classes().get(referrer, ()):
                    if base != local or (referrer, node.id) in seen:
                        continue
                    if referrer != file and "." not in local:
                        folder = folder or Folder(
                            language,
                            tree.root_node,
                            content,
                            self.constants.externals(referrer),
                        )
                        if folder._bound(_heritage(node)):
                            continue  # shadowed by a local name
                    seen.add((referrer, node.id))
                    found.append((referrer, node, cls))
                    named = node.child_by_field_name("name")
                    if named is not None:
                        frontier.append((referrer, text(named, content), node))
        return found

    def _subclass_values(self, file, name, cls):
        """[({member: value}, "file:line")] for each concrete class that
        extends ``cls`` (the class ``name`` of ``file``): the values its
        field initializers, or those of the classes between it and ``cls``,
        give the instance members (``Folder.unset_member``). The site is the
        subclass's declaration."""
        found = self._subclasses(file, name, cls)
        above = {node.id: (f, base) for f, node, base in found}
        files = {node.id: f for f, node, _ in found}
        beyond = self.bases(file, cls)
        values = []
        for subclass_file, node, _ in found:
            if node.type == "abstract_class_declaration":
                continue
            given = _SubclassFields(
                self._folder,
                node,
                subclass_file,
                above,
                files,
                top=(file, cls),
                beyond=beyond,
            )
            values.append((given, f"{subclass_file}:{node.start_point.row + 1}"))
        return values

    def _local_calls(self, file, name, function, depth=0):
        """Calls of a function value a function body binds to a name
        (``const ping = (subject) => ...``): the calls of that name, in the
        body, that the binding reaches."""
        tree, content, language = self.constants.sources[file]
        folder = Folder(
            language, tree.root_node, content, self.constants.externals(file)
        )
        declarator = function.parent
        scope = folder.scope_of(declarator)
        found = []
        stack = [scope]
        while stack:
            node = stack.pop()
            stack.extend(node.named_children)
            if node.type != "call_expression":
                continue
            if not any(
                text(called, content) == name
                and (bound := folder.binding(called)) is not None
                and bound[1] == function
                for called in _forwarded(_callee(node))
            ):
                continue
            found.extend(self._call(folder, node, file, depth))
        return found

    def _indexed_value_calls(self, file, function, depth):
        """Calls of a function value bound to a name inside a function
        (``const get = (url) => ...``, ``const get = useCallback((url) =>
        ..., deps)``) that the index resolves to that name outside its own
        scope: through the properties of the objects it is given as
        (``{ get }`` held by a context or returned), called as
        ``api.get(...)`` or after ``const { get } = useApi()``. None without
        an index; the calls ``_local_calls`` finds are left out."""
        if self.indexed is None:
            return []
        named = script_function_name(function)
        if named is None:
            return []
        declarator = named.parent
        if declarator is None or (
            not (
                named.type == "identifier" and declarator.type == "variable_declarator"
            )
            and not (named.type == "property_identifier" and declarator.type == "pair")
        ):
            return []
        tree, content, _ = self.constants.sources[file]
        folder = self._folder(file)
        # A member's calls are all made through the object it is in.
        scope = folder.scope_of(declarator) if declarator.type != "pair" else None
        site = (file, named.start_point.row + 1, named.start_point.column)
        found = []
        for caller, call, resolved in self.indexed._callers(text(named, content), site):
            if not resolved:
                continue
            if (
                scope is not None
                and caller == file
                and scope.start_byte <= call.start_byte < scope.end_byte
            ):
                callee = _callee(call)
                if callee is not None and callee.type == "identifier":
                    continue  # a call of the name itself: ``_local_calls``
            if caller in self.indexed.tests and file not in self.indexed.tests:
                continue
            if caller not in self.constants.sources:
                continue
            found.extend(self._call(self._folder(caller), call, caller, depth))
        return found

    def _method_calls(self, file, name, method, depth=0):
        tree, content, language = self.constants.sources[file]
        folder = Folder(
            language, tree.root_node, content, self.constants.externals(file)
        )
        body = method.parent
        found = []
        seen = set()
        stack = [body]
        while stack:
            node = stack.pop()
            stack.extend(node.named_children)
            if node.type != "call_expression":
                continue
            function = _callee(node)
            if function.type != "member_expression":
                continue
            owner = function.child_by_field_name("object")
            if owner.type != "this" or text(function, content) != f"this.{name}":
                continue
            if not _this_is_class(node, body):
                continue
            seen.add((file, node.id))
            found.extend(self._call(folder, node, file, depth))
        return found + self._indexed_method_calls(file, method, depth, seen)

    def _indexed_method_calls(self, file, method, depth, seen):
        """Calls of the class method ``method`` of ``file`` outside its own
        ``this.name(...)`` calls: those the index resolves to the method
        (``instance.name(...)``, ``make().name(...)``), with their arguments
        folded as ``_call`` folds them; none without an index."""
        # A method, or a class field holding the function (``post = (path)
        # => ...``), which instances call the same way.
        if self.indexed is None or method.type not in (
            "method_definition",
            "public_field_definition",
            "field_definition",
        ):
            return []
        named = method.child_by_field_name("name") or method.child_by_field_name(
            "property"
        )
        if named is None:
            return []
        site = (file, named.start_point.row + 1, named.start_point.column)
        name = text(named, self.constants.sources[file][1])
        found = []
        for caller, call, resolved in self.indexed._callers(name, site):
            if not resolved or (caller, call.id) in seen:
                continue
            if caller in self.indexed.tests and file not in self.indexed.tests:
                continue
            if caller not in self.constants.sources:
                continue
            seen.add((caller, call.id))
            found.extend(self._call(self._folder(caller), call, caller, depth))
        cls = method.parent.parent if method.parent is not None else None
        named = cls.child_by_field_name("name") if cls is not None else None
        if named is None:
            return found
        class_site = (file, named.start_point.row + 1, named.start_point.column)
        for caller, call, index in self.indexed.computed_callers(name, class_site):
            if (caller, call.id) in seen or caller not in self.constants.sources:
                continue
            if caller in self.indexed.tests and file not in self.indexed.tests:
                continue
            seen.add((caller, call.id))
            # Only where the method chosen folds to this one: its index is
            # folded with the arguments, through the same calls.
            for arguments, site in self._call(
                self._folder(caller), call, caller, depth, index
            ):
                chosen = arguments.get(_CHOSEN)
                if isinstance(chosen, str) and name in chosen.replace(
                    ALTERNATIVES, ITEMS
                ).split(ITEMS):
                    kept = Arguments(
                        {i: v for i, v in arguments.items() if i != _CHOSEN}
                    )
                    kept.spread, kept.undefined = arguments.spread, arguments.undefined
                    kept.reads, kept.lists = arguments.reads, arguments.lists
                    found.append((kept, site))
        return found


# The key ``_call`` gives a computed call's method value (``obj[verb](...)``)
# under, beside its arguments.
_CHOSEN = "chosen method"


# How many levels of calling functions an argument is followed through.
_CALL_DEPTH = 5

# The parameter indexes of the function whose calls ``ScriptCalls.calls``
# is finding that the value being folded reads: a call whose arguments at
# those indexes are known gives the value itself, whatever its other
# arguments hold. None: every argument counts.
_NEEDED = contextvars.ContextVar("needed_arguments", default=None)


def _needed_value(values, item):
    """The argument a needed ``item`` names: an index, or (index, key) for
    one property of an object argument."""
    if isinstance(item, tuple):
        index, key = item
        value = values.get(index)
        if isinstance(value, Fields):
            found = value.lookup(key)
            return PLACEHOLDER if found is None else ("" if found is MISSING else found)
        return value
    return values.get(item)


def _needed_reads(values, item):
    """{function id: parameter items} the needed argument ``item`` reads."""
    if isinstance(item, tuple) and item in values.reads:
        return values.reads[item]
    index = item[0] if isinstance(item, tuple) else item
    return values.reads.get(index, {})


def _has_unknown(value):
    """A value (text, ``Fields`` or {index: value}) holds unknown text, or
    is an object that may hold keys not known (``Fields.open``)."""
    if isinstance(value, dict):
        return getattr(value, "open", False) or any(
            _has_unknown(v) for v in value.values()
        )
    return value is None or PLACEHOLDER in value


_SCRIPT_VALUES = ("arrow_function", "function_expression", "function")


def _member_value(function):
    """Whether ``function`` is the value an object literal's member holds,
    directly or through a wrapper call (``{ get: (url) => ... }``, ``{ get:
    useCallback((url) => ..., []) }``)."""
    named = script_function_name(function)
    return (
        named is not None
        and named.type == "property_identifier"
        and named.parent is not None
        and named.parent.type == "pair"
    )


def _local_function(function):
    """Whether ``function`` is a function value bound to a variable inside
    a function (not at module level, not a class field)."""
    holder = function.parent
    if (
        function.type not in _SCRIPT_VALUES
        or holder is None
        or holder.type != "variable_declarator"
        or holder.child_by_field_name("value") != function
    ):
        return False
    current = holder.parent
    while current is not None:
        if current.type in (
            "function_declaration",
            "generator_function_declaration",
            "method_definition",
            *_SCRIPT_VALUES,
        ):
            return True
        current = current.parent
    return False


def script_function_name(function):
    """The name node a JavaScript or TypeScript function is reached by: a
    declaration's or method's own name; for a function value, the variable
    (``const get = (url) => ...``) or the object key (``{ get: (url) =>
    ... }``) it is the value of, directly or as the first argument of the
    call that is (a callback wrapper such as ``useCallback(fn, deps)`` or
    ``debounce(fn)``, whose result calls it with the same arguments). None
    otherwise."""
    if function.type in ("function_declaration", "method_definition"):
        return function.child_by_field_name("name")
    if function.type not in _SCRIPT_VALUES:
        return None
    holder = function.parent
    if holder is not None and holder.type == "arguments":
        first = next((c for c in holder.named_children if c.type != "comment"), None)
        call = holder.parent
        if first != function or call is None or call.type != "call_expression":
            return None
        function, holder = call, call.parent
    if holder is None:
        return None
    if holder.type == "pair" and holder.child_by_field_name("value") == function:
        key = holder.child_by_field_name("key")
        return key if key is not None and key.type == "property_identifier" else None
    if (
        holder.type == "variable_declarator"
        and holder.child_by_field_name("value") == function
    ):
        name = holder.child_by_field_name("name")
        return name if name is not None and name.type == "identifier" else None
    return None


def _callable_name(function, content):
    """(name, method node or None) that ``ScriptCalls.calls`` finds calls of
    ``function`` by, or None. A class (whose members its subclasses give,
    ``Folder.unset_member``) is (its name, the class)."""
    if function.type in _JS_CLASSES:
        named = function.child_by_field_name("name")
        return (text(named, content), function) if named is not None else None
    name = function_name(function)
    if name is not None:
        return text(name, content), None
    member = object_member_name(function)
    if member is not None:
        return member, None
    name = method_name(function)
    if name is not None:
        # The member of the class body: the method, or the field holding
        # the function.
        member = function if function.type == "method_definition" else function.parent
        return text(name, content), member
    if (
        function.type == "method_definition"
        and function.parent is not None
        and function.parent.type == "class_body"
        and any(c.type == "static" for c in function.children)
        and not any(c.type in ("get", "set") for c in function.children)
    ):
        # A static method: its calls (``Class.name(...)``) are the ones the
        # index resolves to it.
        name = function.child_by_field_name("name")
        if name is not None and name.type == "property_identifier":
            return text(name, content), function
        return None
    # A function another function declares or returns in an object
    # (``return { get }``, ``{ get: useCallback((url) => ...) }``): its
    # calls are the ones the index resolves to it, through the properties
    # they are destructured or read from.
    name = script_function_name(function)
    if name is not None:
        return text(name, content), function
    if (
        function.parent is not None
        and function.parent.type == "export_statement"
        and any(c.type == "default" for c in function.parent.children)
    ):
        # The module's anonymous default export (``export default (x) =>
        # ...``): its calls are where modules import it by any name.
        return "default", None
    return None


def _call(folder, node, caller, chosen=None):
    """({index: value}, "file:line") of a call, or None; with ``chosen``
    (the index node of a computed callee) its value under ``_CHOSEN``."""
    arguments = node.child_by_field_name("arguments")
    if arguments is None or arguments.type != "arguments":
        return None
    positional = [c for c in arguments.named_children if c.type != "comment"]
    values = Arguments()
    undefined = set()
    lists = set()
    reads = {}
    if chosen is not None:
        before = folder.indexes_seen
        folder.indexes_seen = {}
        with lists_fold():
            values[_CHOSEN] = folder.evaluate(chosen)
        reads[_CHOSEN] = folder.indexes_seen
        for function, indexes in reads[_CHOSEN].items():
            before.setdefault(function, set()).update(indexes)
        folder.indexes_seen = before
    for index, argument in enumerate(positional):
        if argument.type == "spread_element":
            values.spread = True
            break
        before = folder.indexes_seen
        folder.indexes_seen = {}
        values[index] = folder.argument(argument)
        reads[index] = folder.indexes_seen
        for function, indexes in reads[index].items():
            before.setdefault(function, set()).update(indexes)
        folder.indexes_seen = before
        if isinstance(values[index], Fields):
            # What each property of an object literal reads.
            for key, seen in _property_reads(folder, argument).items():
                reads[(index, key)] = seen
        if folder._omitted(argument):
            undefined.add(index)
        if argument.type == "array":
            lists.add(index)
    values.undefined = frozenset(undefined)
    values.nulls = null_literals(arguments)
    values.lists = frozenset(lists)
    # {argument index: {function id: parameter indexes}} each argument read.
    values.reads = reads
    return values, f"{caller}:{node.start_point.row + 1}"


# How many modules re-exporting a name are followed to its declaration.
_REEXPORT_DEPTH = 8


def _property_reads(folder, node):
    """{key: {function id: parameter items}} of the parameters each plain
    property of an object literal argument reads."""
    while node is not None and node.type in (
        "as_expression",
        "satisfies_expression",
        "non_null_expression",
        "parenthesized_expression",
    ):
        node = next((c for c in node.named_children if c.type != "comment"), None)
    if node is None or node.type != "object":
        return {}
    found = {}
    for pair in node.named_children:
        if pair.type == "shorthand_property_identifier":
            key, value = text(pair, folder.content), pair
        elif pair.type == "pair" and pair.child_by_field_name("key").type in (
            "property_identifier",
            "string",
        ):
            key = text(pair.child_by_field_name("key"), folder.content)
            if pair.child_by_field_name("key").type == "string":
                key = key[1:-1]
            value = pair.child_by_field_name("value")
        else:
            continue
        before = folder.indexes_seen
        folder.indexes_seen = {}
        folder.evaluate(value)
        found[key] = folder.indexes_seen
        folder.indexes_seen = before
    return found


def _declared_by(reexports, target, name):
    """The (module, name) keys an import of ``name`` from ``target`` reaches:
    the module itself and, through its re-exports, the modules that may
    declare the name (each module ``export *`` names, when the name is not
    re-exported by name)."""
    keys, pending, seen = [], [(target, name, 0)], set()
    while pending:
        module, exported, depth = pending.pop()
        if (module, exported) in seen:
            continue
        seen.add((module, exported))
        keys.append((module, exported))
        if depth >= _REEXPORT_DEPTH or module not in reexports:
            continue
        named, stars = reexports[module]
        if exported in named:
            pending.append((*named[exported], depth + 1))
        else:
            pending.extend((star, exported, depth + 1) for star in stars)
    return keys


def _found_calls(folder, function, calls_of):
    """``calls_of`` for the function or class whose parameters (or
    instance members) ``folder`` saw."""
    # Python and Go: ``calls_of(function node)``
    # (``indexed_calls.IndexedCalls``).
    outer = (
        (function,)
        if folder.language in ("python", "go")
        else _callable_name(function, folder.content)
    )
    needed = folder.indexes_seen.get(function.id)
    token = _NEEDED.set(frozenset(needed) if needed else None)
    try:
        if outer is None:
            return None
        if len(outer) == 1 or outer[1] is None:
            return calls_of(outer[0])
        return calls_of(*outer)
    finally:
        _NEEDED.reset(token)


def fold_through_calls(folder, compute, calls_of, unknown=None):
    """[(value, calls)] for the text ``compute(folder)`` gives. When it has
    unknown text from parameters of exactly one module-level function or
    class method, and ``calls_of(name)`` (``calls_of(name, method)`` for a
    method) finds calls of it, each call gives the
    value with its arguments in place of the parameters; ``calls`` lists the
    calls ("file:line") that give each value. ``unknown(value)`` tells
    whether a value is not fixed (by default: it has unknown text)."""
    if unknown is None:

        def unknown(value):
            return PLACEHOLDER in value

    folder.parameters_seen = {}
    folder.indexes_seen = {}
    value = compute(folder)
    if not unknown(value) or calls_of is None:
        return [(value, ())]
    seen = list(folder.parameters_seen.values())
    classes = [f for f in seen if f.type in _JS_CLASSES]
    others = [f for f in seen if f not in classes]
    if len(seen) == 1:
        choices = seen
    elif len(classes) == 1:
        # Instance members the class's instances give and parameters of
        # functions: what the instances give is folded (the parameters
        # stay unknown), else what the calls of the one function pass.
        choices = classes + (others if len(others) == 1 else [])
    else:
        return [(value, ())]
    found, function = None, None
    for function in choices:
        found = _found_calls(folder, function, calls_of)
        if found:
            break
    if not found:
        return [(value, ())]
    values = {}
    method = others[0] if function in classes and len(others) == 1 else None
    method_calls = None
    given = {}
    for arguments, call in found:
        held = folder.with_arguments(function, arguments)
        passed = compute(held)
        if method is not None and unknown(passed):
            # The instance gives its members (a base address) and the
            # method's own callers give its parameters (the path): both.
            if method_calls is None:
                method_calls = _found_calls(folder, method, calls_of) or []
            # Instances constructed alike give the base once.
            key = (
                repr(sorted(arguments.items(), key=repr))
                if isinstance(arguments, dict)
                else id(arguments)
            )
            if key in given:
                continue
            given[key] = True
            for passes, site in method_calls:
                both = compute(held.with_arguments(method, passes))
                values.setdefault(both, [])
                if both != value:
                    values[both].append(site)
            if method_calls:
                continue
        # A call that leaves the value as it was does not give it.
        values.setdefault(passed, [])
        if passed != value:
            values[passed].append(call)
    return [
        (v, tuple(sorted(values[v]))) for v in sorted(values, key=lambda v: repr(v))
    ]
