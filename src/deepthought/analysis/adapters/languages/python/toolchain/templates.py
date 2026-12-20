"""Jinja templates: the fields a template reads off the context the Python
code renders it with, and the code that renders it.

A render call (Flask's ``render_template``/``stream_template``, Starlette's
and FastAPI's ``Jinja2Templates.TemplateResponse``: ``RENDERERS``) names its
template with a constant and hands it a context: keywords, or a dict built
in place, held by a local (with its later ``ctx["k"] = v``), or returned by
a function of the project (each ``return`` of a dict there). The template is
the project's template file whose path ends with the name, nearest the
calling file.

The template's syntax tree (Jinja's own parser) is written back as Python
the type checker reads in place of the code: right before the statement
holding the context, each key becomes a variable assigned the key's own
expression, and each expression of the template the Python it stands for
(``post.author.name``; ``for``, ``with`` and ``set`` bind their names;
included and extended templates are read with the same context). Pyright
then says where each attribute is defined, as it does for code: a field or
method a class of the project declares is a read of it. Nothing is executed
and the project's files are not changed: the written Python is only handed
to the type checker.
"""

import ast
import os
from dataclasses import dataclass
from pathlib import Path

from deepthought.core.tools.evidence import EvidenceRule, register_rule

TEMPLATE_READ_RULE = register_rule(
    EvidenceRule(
        "jinja.template-read",
        "resolved",
        "The Jinja template reads this field or method at this line: a "
        "render call of the project (Flask's render_template or "
        "stream_template, Starlette's Jinja2Templates.TemplateResponse) "
        "names the template with a constant and hands it a context whose "
        "keys are expressions of the project; the template's syntax tree, "
        "written back as Python over those expressions (for, with, set, "
        "include and extends followed), is resolved by pyright, which "
        "defines the attribute at the field's or method's declaration.",
    )
)
TEMPLATE_RUN_RULE = register_rule(
    EvidenceRule(
        "jinja.template-run",
        "resolved",
        "This function renders the Jinja template file: its call of a "
        "renderer (Flask's render_template or stream_template, Starlette's "
        "Jinja2Templates.TemplateResponse, as pyright resolves the callee) "
        "names the template with a constant, matched to the project's "
        "template file whose path ends with it nearest the calling file; the "
        "file holds that template or one it includes or extends.",
    )
)

# The functions that render a Jinja template, by name: the file of the
# library that defines them, and how they take the template name and context
# ("keywords": the name first or as template_name_or_list, the context as
# the other keywords; "starlette": (request, name, context) or the older
# (name, context), or the keywords name and context).
RENDERERS = {
    "render_template": ("flask/templating.py", "keywords"),
    "stream_template": ("flask/templating.py", "keywords"),
    "TemplateResponse": ("starlette/templating.py", "starlette"),
}
# The packages whose import says a renderer is theirs when the type checker
# cannot resolve it (the library is not installed).
_PACKAGES = {
    "flask/templating.py": ("flask",),
    "starlette/templating.py": ("starlette", "fastapi"),
}
TEMPLATE_SUFFIXES = (".html", ".htm", ".jinja", ".jinja2", ".j2", ".xml")
_SKIPPED = {"node_modules", "site-packages", "__pycache__", "venv"}
_DEPTH = 3
_PREFIX = "_dt_"


@dataclass(frozen=True)
class TemplateRead:
    file: str
    line: int
    column: int
    kind: str
    target: str
    rule: EvidenceRule = TEMPLATE_READ_RULE


@dataclass(frozen=True)
class TemplateRun:
    caller: str
    line: int
    column: int
    file: str
    rule: EvidenceRule = TEMPLATE_RUN_RULE


def template_files(root):
    """{workspace-relative path: text} of the files Jinja parses, under
    ``root`` (not hidden folders, packages or environments)."""
    root = Path(root)
    found = {}
    for base, folders, names in os.walk(root):
        folders[:] = sorted(
            f for f in folders if not f.startswith(".") and f not in _SKIPPED
        )
        for name in sorted(names):
            if name.endswith(TEMPLATE_SUFFIXES):
                path = Path(base) / name
                try:
                    found[path.relative_to(root).as_posix()] = path.read_text(
                        encoding="utf-8"
                    )
                except (OSError, UnicodeDecodeError):
                    continue
    return found


def parse_templates(texts):
    """{path: Jinja syntax tree} of the texts Jinja's parser reads."""
    import jinja2

    environment = jinja2.Environment()
    trees = {}
    for path, text in texts.items():
        if "{{" not in text and "{%" not in text:
            continue
        try:
            trees[path] = environment.parse(text)
        except jinja2.TemplateSyntaxError:
            continue
    return trees


def named_templates(name, paths, caller):
    """The template paths a render call in ``caller`` names: those ending
    with ``name`` (whole segments), the nearest the calling file, then the
    fewest folders deep."""
    name = name.lstrip("/")
    matching = [p for p in paths if p == name or p.endswith("/" + name)]
    if len(matching) < 2:
        return matching
    parts = caller.split("/")

    def shared(path):
        count = 0
        for a, b in zip(parts, path.split("/")):
            if a != b:
                break
            count += 1
        return count

    # Then the shortest: a loader's folder holds the name directly.
    best = max(shared(p) for p in matching)
    nearest = [p for p in matching if shared(p) == best]
    shortest = min(p.count("/") for p in nearest)
    return [p for p in nearest if p.count("/") == shortest]


# -- Python side ------------------------------------------------------------


@dataclass
class _Module:
    file: str
    text: str
    tree: ast.Module
    lines: list
    parents: dict


def _module(root, file, cache):
    if file not in cache:
        try:
            text = (Path(root) / file).read_text(encoding="utf-8")
            tree = ast.parse(text)
        except (OSError, UnicodeDecodeError, SyntaxError, ValueError):
            cache[file] = None
            return None
        parents = {}
        for node in ast.walk(tree):
            for child in ast.iter_child_nodes(node):
                parents[child] = node
        cache[file] = _Module(file, text, tree, text.splitlines(), parents)
    return cache[file]


def _enclosing(module, node, kinds):
    while node is not None and not isinstance(node, kinds):
        node = module.parents.get(node)
    return node


def _statement(module, node):
    """The statement holding ``node`` directly in a block."""
    while node is not None:
        parent = module.parents.get(node)
        if isinstance(node, ast.stmt) and parent is not None:
            for field in ("body", "orelse", "finalbody", "handlers"):
                if node in getattr(parent, field, ()):
                    return node
        node = parent
    return None


def _constant(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _render_parts(call, style):
    """(template name expression, context expressions: [(key or None for a
    whole dict, expression)]) of a renderer call."""
    keywords = {k.arg: k.value for k in call.keywords if k.arg}
    spreads = [k.value for k in call.keywords if k.arg is None]
    if style == "keywords":
        name = call.args[0] if call.args else keywords.get("template_name_or_list")
        context = [
            (key, value)
            for key, value in keywords.items()
            if key != "template_name_or_list"
        ]
        return name, context + [(None, s) for s in spreads]
    # Starlette: TemplateResponse(request, name, context) or (name, context).
    args = list(call.args)
    if args and _constant(args[0]) is not None:
        name, rest = args[0], args[1:]
    else:
        name, rest = (args[1] if len(args) > 1 else keywords.get("name")), args[2:]
    context = rest[0] if rest else keywords.get("context")
    return name, [] if context is None else [(None, context)]


@dataclass
class _Context:
    """Keys of a template context and the statement before which their
    expressions are written: (module, statement, {key: expression})."""

    module: _Module
    statement: ast.stmt
    entries: dict


def _dict_entries(node):
    if isinstance(node, ast.Dict):
        found = {}
        for key, value in zip(node.keys, node.values):
            text = _constant(key) if key is not None else None
            if text is not None:
                found[text] = value
        return found
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "dict"
        and not node.args
    ):
        return {k.arg: k.value for k in node.keywords if k.arg}
    return None


def _contexts(root, module, node, at, pyright, cache, depth=0):
    """The contexts ``node`` (a context expression at statement ``at`` of
    ``module``) holds."""
    if depth > _DEPTH:
        return []
    entries = _dict_entries(node)
    if entries is not None:
        return [_Context(module, at, entries)]
    function = _enclosing(module, at, (ast.FunctionDef, ast.AsyncFunctionDef))
    if isinstance(node, ast.Name) and function is not None:
        # The last dict the local is assigned before the statement, with the
        # keys set on it after that.
        built, keys = None, {}
        for statement in ast.walk(function):
            if not isinstance(statement, ast.Assign) or statement.lineno >= at.lineno:
                continue
            for target in statement.targets:
                if (
                    isinstance(target, ast.Name)
                    and target.id == node.id
                    and (built is None or statement.lineno > built.lineno)
                ):
                    built, keys = statement, {}
        if built is None:
            return []
        if _dict_entries(built.value) is None:
            return _contexts(
                root, module, built.value, built, pyright, cache, depth + 1
            )
        for statement in ast.walk(function):
            if (
                isinstance(statement, ast.Assign)
                and built.lineno < statement.lineno < at.lineno
            ):
                for target in statement.targets:
                    if (
                        isinstance(target, ast.Subscript)
                        and isinstance(target.value, ast.Name)
                        and target.value.id == node.id
                        and _constant(target.slice) is not None
                    ):
                        keys[_constant(target.slice)] = statement.value
        return [_Context(module, at, {**_dict_entries(built.value), **keys})]
    if isinstance(node, ast.Call) and isinstance(node.func, (ast.Name, ast.Attribute)):
        # A function of the project returning the dict.
        name = node.func.id if isinstance(node.func, ast.Name) else node.func.attr
        end = node.func.end_col_offset
        line = module.lines[node.func.end_lineno - 1]
        column = _utf16(line, len(line.encode()[:end].decode("utf-8", "replace")) - 1)
        found = []
        for path, def_line, _ in pyright.definition_paths(
            module.file, node.func.end_lineno, column
        ):
            target = _relative(root, path)
            other = _module(root, target, cache) if target else None
            if other is None:
                continue
            for statement in ast.walk(other.tree):
                if (
                    isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and statement.name == name
                    and statement.lineno <= def_line <= statement.end_lineno
                ):
                    for inner in ast.walk(statement):
                        if isinstance(inner, ast.Return) and inner.value is not None:
                            found.extend(
                                _contexts(
                                    root,
                                    other,
                                    inner.value,
                                    inner,
                                    pyright,
                                    cache,
                                    depth + 1,
                                )
                            )
        return found
    return []


def _relative(root, path):
    try:
        return Path(path).resolve().relative_to(Path(root).resolve()).as_posix()
    except ValueError:
        return None


def _utf16(line, index):
    """The UTF-16 column of character ``index`` of ``line``."""
    return len(line[:index].encode("utf-16-le")) // 2


# -- Template side ----------------------------------------------------------


class _Writer:
    """Writes a template's expressions as Python over the context's
    variables, and remembers where each attribute it writes was read."""

    def __init__(self, trees, texts, paths):
        self.trees = trees
        self.texts = texts
        self.paths = paths
        self.lines = []
        # (index of the written line, UTF-16 column, attribute, template,
        # line, column)
        self.marks = []
        self.walked = set()
        self._serial = 0

    def template(self, path, scope, indent, depth=0):
        if depth > _DEPTH or path not in self.trees:
            return
        self.walked.add(path)
        saved = self.path
        self.path = path
        self.body(self.trees[path].body, dict(scope), indent, depth)
        self.path = saved

    path = None

    def name(self, text):
        self._serial += 1
        return f"{_PREFIX}{self._serial}_{text}"

    def emit(self, indent, text, marks=()):
        index = len(self.lines)
        self.lines.append("    " * indent + text)
        for offset, attribute, line in marks:
            self.marks.append(
                (
                    index,
                    _utf16(self.lines[-1], 4 * indent + offset),
                    attribute,
                    self.path,
                    line,
                    self._column(line, attribute),
                )
            )

    def _column(self, line, attribute):
        """The 0-based column of ``.attribute`` on the template's line (its
        first such read), else 0."""
        lines = self.texts.get(self.path, "").splitlines()
        if not 0 < line <= len(lines):
            return 0
        found = lines[line - 1].find("." + attribute)
        return found + 1 if found >= 0 else 0

    def body(self, nodes, scope, indent, depth):
        from jinja2 import nodes as j

        for node in nodes:
            if isinstance(node, j.Output):
                for child in node.nodes:
                    if not isinstance(child, j.TemplateData):
                        self.statement(child, scope, indent)
            elif isinstance(node, j.If):
                self.statement(node.test, scope, indent)
                self.body(node.body, dict(scope), indent, depth)
                for branch in node.elif_:
                    self.body([branch], dict(scope), indent, depth)
                self.body(node.else_, dict(scope), indent, depth)
            elif isinstance(node, j.For):
                iterated = self.value(node.iter, scope)
                inner = dict(scope)
                targets = self.targets(node.target, inner)
                if iterated is None or targets is None:
                    for target in _target_names(node.target):
                        inner[target] = None
                    self.statement(node.iter, scope, indent)
                    self.emit(indent, "if True:")
                else:
                    self.emit(indent, f"for {targets} in {iterated[0]}:", iterated[1])
                self.emit(indent + 1, "pass")
                if node.test is not None:
                    self.statement(node.test, inner, indent + 1)
                self.body(node.body, inner, indent + 1, depth)
                self.body(node.else_, dict(scope), indent, depth)
            elif isinstance(node, j.With):
                inner = dict(scope)
                for target, value in zip(node.targets, node.values):
                    self.bind(target, value, scope, inner, indent)
                self.body(node.body, inner, indent, depth)
            elif isinstance(node, j.Assign):
                self.bind(node.target, node.node, scope, scope, indent)
            elif isinstance(node, (j.Block, j.Scope, j.FilterBlock)):
                self.body(node.body, dict(scope), indent, depth)
            elif isinstance(node, (j.Include, j.Extends)):
                name = (
                    node.template.value if isinstance(node.template, j.Const) else None
                )
                if isinstance(name, str):
                    for path in named_templates(name, self.paths, self.path):
                        self.template(path, scope, indent, depth + 1)

    def targets(self, target, scope):
        from jinja2 import nodes as j

        if isinstance(target, j.Name):
            scope[target.name] = self.name(target.name)
            return scope[target.name]
        if isinstance(target, j.Tuple) and all(
            isinstance(i, j.Name) for i in target.items
        ):
            names = []
            for item in target.items:
                scope[item.name] = self.name(item.name)
                names.append(scope[item.name])
            return ", ".join(names)
        return None

    def bind(self, target, value, scope, into, indent):
        from jinja2 import nodes as j

        found = self.value(value, scope)
        if isinstance(target, j.Name) and found is not None:
            variable = self.name(target.name)
            self.emit(
                indent,
                f"{variable} = {found[0]}",
                _shifted(found[1], len(variable) + 3),
            )
            into[target.name] = variable
            return
        self.statement(value, scope, indent)
        for name in _target_names(target):
            into[name] = None

    def statement(self, node, scope, indent):
        """Write ``node``'s reads: as one expression when it has a value,
        else each part that has one."""
        found = self.value(node, scope)
        if found is not None:
            self.emit(indent, found[0], found[1])
            return
        for child in node.iter_child_nodes():
            self.statement(child, scope, indent)

    def value(self, node, scope):
        """(Python text, [(offset, attribute, template line)]) of an
        expression that has a value the type checker can follow, else
        None."""
        from jinja2 import nodes as j

        if isinstance(node, j.Name):
            variable = scope.get(node.name)
            return None if variable is None else (variable, [])
        if isinstance(node, j.Getattr) or (
            isinstance(node, j.Getitem)
            and isinstance(node.arg, j.Const)
            and isinstance(node.arg.value, str)
            and node.arg.value.isidentifier()
        ):
            base = self.value(node.node, scope)
            if base is None:
                return None
            attribute = node.attr if isinstance(node, j.Getattr) else node.arg.value
            text = f"{base[0]}.{attribute}"
            return text, base[1] + [(len(base[0]) + 1, attribute, node.lineno)]
        if (
            isinstance(node, j.Getitem)
            and isinstance(node.arg, j.Const)
            and isinstance(node.arg.value, int)
        ):
            base = self.value(node.node, scope)
            return None if base is None else (f"{base[0]}[{node.arg.value}]", base[1])
        if isinstance(node, j.Call):
            base = self.value(node.node, scope)
            return None if base is None else (f"{base[0]}()", base[1])
        if isinstance(node, j.Filter) and node.node is not None:
            base = self.value(node.node, scope)
            if base is None:
                return None
            if node.name in ("first", "last"):
                return f"{base[0]}[0]", base[1]
            if node.name in ("default", "d"):
                return base
        return None


def _shifted(marks, by):
    return [(offset + by, attribute, line) for offset, attribute, line in marks]


def _target_names(target):
    from jinja2 import nodes as j

    return [n.name for n in target.find_all(j.Name)] + (
        [target.name] if isinstance(target, j.Name) else []
    )


# -- Reading ----------------------------------------------------------------


def _renderer_sites(root, files, cache):
    """(module, call, renderer name) of the calls named like a renderer."""
    found = []
    for file in files:
        try:
            raw = (Path(root) / file).read_bytes()
        except OSError:
            continue
        if not any(name.encode() in raw for name in RENDERERS):
            continue
        module = _module(root, file, cache)
        if module is None:
            continue
        for node in ast.walk(module.tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = (
                func.attr
                if isinstance(func, ast.Attribute)
                else func.id if isinstance(func, ast.Name) else None
            )
            if name in RENDERERS:
                found.append((module, node, name))
    return found


def _imports(module):
    roots = set()
    for node in ast.walk(module.tree):
        if isinstance(node, ast.Import):
            roots.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            roots.add(node.module.split(".")[0])
    return roots


def _is_renderer(pyright, module, call, name):
    library, _ = RENDERERS[name]
    func = call.func
    line = func.end_lineno
    text = module.lines[line - 1]
    end = len(text.encode()[: func.end_col_offset].decode("utf-8", "replace"))
    places = pyright.definition_paths(module.file, line, _utf16(text, end - 1))
    if places:
        return any(path.replace(os.sep, "/").endswith(library) for path, _, _ in places)
    return bool(_imports(module) & set(_PACKAGES[library]))


def _written(module, insertions):
    """The module's text with each insertion's lines written before its
    statement, at its indentation: (text, {(insertion, written line index):
    1-based line of the text})."""
    lines = module.text.split("\n")
    at = {}
    out = []
    by_line = {}
    for number, (statement, written) in enumerate(insertions):
        by_line.setdefault(statement.lineno, []).append((number, written))
    for index, line in enumerate(lines, start=1):
        for number, written in by_line.get(index, ()):
            indent = line[: len(line) - len(line.lstrip())]
            for position, text in enumerate(written):
                out.append(indent + text)
                at[(number, position)] = (len(out), len(indent))
        out.append(line)
    return "\n".join(out), at


def read(root, result, fields, settings=None, server=None, packages_directory=None):
    """The Jinja templates the Python code of ``result`` renders and the
    members they read, bound to ``fields`` and ``result``'s definitions (the
    tree-sitter tool's ``TEMPLATE_READS``): (reads, runs, unbound)."""
    files = sorted(
        c.file
        for c in result.coverage
        if c.language == "python" and c.file.endswith(".py")
    )
    if not files:
        return [], [], 0
    cache = {}
    sites = _renderer_sites(root, files, cache)
    if not sites:
        return [], [], 0
    texts = template_files(root)
    trees = parse_templates(texts)
    if not trees:
        return [], [], 0
    paths = sorted(trees)
    import tempfile

    from .pyright_calls import PyrightDefinitions, PyrightUnavailable

    with tempfile.TemporaryDirectory(prefix="deepthought-jinja-") as scratch:
        if settings is None:
            settings = _settings(root, scratch)
        try:
            with PyrightDefinitions(root, server=server, settings=settings) as pyright:
                return _read(
                    root, result, fields, sites, texts, trees, paths, pyright, cache
                )
        except PyrightUnavailable:
            return [], [], 0


def _settings(root, scratch):
    """Pyright settings reading the project's declared packages, installed
    under ``scratch`` as for scip-python (``python_dependencies.install``,
    which keeps an installed set between runs); none when nothing is
    declared or installed."""
    from .. import dependencies as python_dependencies

    try:
        installed = python_dependencies.install(root, scratch)
    except (OSError, ValueError, RuntimeError):
        return {}
    if installed.get("status") not in ("installed", "partial"):
        return {}
    return {"python.analysis": {"extraPaths": [installed["site"]]}}


def _read(root, result, fields, sites, texts, trees, paths, pyright, cache):
    runs, unbound = set(), 0
    # Per Python file: [(statement, written lines, marks)].
    insertions = {}
    renders = []
    for module, call, name in sites:
        style = RENDERERS[name][1]
        template, context = _render_parts(call, style)
        text = _constant(template)
        if text is None:
            continue
        named = named_templates(text, paths, module.file)
        if not named or not _is_renderer(pyright, module, call, name):
            continue
        at = _statement(module, call)
        if at is None:
            continue
        renders.append((module, call, named))
        contexts = []
        keywords = {}
        for key, value in context:
            if key is None:
                contexts.extend(_contexts(root, module, value, at, pyright, cache))
            else:
                keywords[key] = value
        if keywords:
            contexts.append(_Context(module, at, keywords))
        for found in contexts:
            writer = _Writer(trees, texts, paths)
            scope = {}
            source = found.module.text
            for key, value in found.entries.items():
                segment = ast.get_source_segment(source, value)
                if not key.isidentifier() or segment is None:
                    continue
                variable = writer.name(key)
                writer.emit(0, f"{variable} = ({' '.join(segment.split())})")
                scope[key] = variable
            for path in named:
                writer.template(path, scope, 0)
            insertions.setdefault(found.module.file, []).append(
                (found.statement, writer.lines, writer.marks)
            )
    positions = []
    for file, items in insertions.items():
        module = cache[file]
        text, at = _written(module, [(s, lines) for s, lines, _ in items])
        pyright.open_text(file, text)
        for number, (_, _, marks) in enumerate(items):
            for index, column, attribute, template, line, template_column in marks:
                written_line, indent = at[(number, index)]
                positions.append(
                    (
                        (file, written_line, column + _utf16(" " * indent, indent)),
                        (attribute, template, line, template_column),
                    )
                )
    pyright.ask_ahead([p for p, _ in positions])
    declared = {}
    for field in fields:
        declared.setdefault((field.file, field.line, field.name), []).append(
            ("Field", field.id)
        )
    methods = {}
    for d in result.definitions:
        if d.kind in ("Method", "Function"):
            methods.setdefault((d.file, d.symbol.rsplit(".", 1)[-1]), []).append(d)
    reads = set()
    for position, (attribute, template, line, column) in positions:
        places = [p for p in pyright.definitions(*position) if p[0] is not None]
        if not places:
            continue
        file, def_line, _ = places[0]
        found = declared.get((file, def_line, attribute), [])
        if not found:
            found = [
                ("Method", d.id)
                for d in methods.get((file, attribute), ())
                if d.kind == "Method" and d.line <= def_line <= (d.end_line or d.line)
            ]
        if len(found) != 1:
            unbound += 1
            continue
        reads.add(TemplateRead(template, line, column, *found[0]))
    by_file = {}
    for d in result.definitions:
        if d.kind in ("Function", "Method"):
            by_file.setdefault(d.file, []).append(d)
    for module, call, named in renders:
        around = [
            d
            for d in by_file.get(module.file, ())
            if d.line <= call.lineno <= (d.end_line or d.line)
        ]
        if not around:
            unbound += 1
            continue
        inner = max(around, key=lambda d: (d.line, d.column))
        walked = set(named)
        for path in named:
            writer = _Writer(trees, texts, paths)
            writer.template(path, {}, 0)
            walked |= writer.walked
        for path in walked:
            runs.add(TemplateRun(inner.id, call.lineno, call.col_offset, path))
    return (
        sorted(reads, key=lambda r: (r.file, r.line, r.column, r.target)),
        sorted(runs, key=lambda r: (r.caller, r.line, r.column, r.file)),
        unbound,
    )
