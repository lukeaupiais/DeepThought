"""Ports that programs of the repository listen on.

A request to a loopback host (``localhost``, ``127.0.0.1``) with a literal
port reaches whichever program listens on that port. When the repository
declares that program, only the routes it serves are candidates.

The general reading is the program's own listen call, with a fixed port:
Go's net/http ``ListenAndServe``, ``net.Listen`` and an ``http.Server``'s
``Addr`` (gofacts, as the type checker resolves them); a JavaScript or
TypeScript server's ``listen(port)`` (Node's http, https, http2 and net
servers, and Express, Koa and Fastify apps, which take the same call); and
Python's ``socket.bind((host, port))``, ``uvicorn.run(port=)``, Flask's
``app.run(port=)`` and aiohttp's ``web.run_app(port=)``. A port read from
the environment with a fallback (``process.env.PORT || 3000``,
``int(os.getenv("PORT", 8000))``) is what the deployments running the
program set, else the fallback. The program is the project (nearest build
manifest) holding the call.

On top of that, framework configuration that a framework reads to listen:
Kratos service configuration, ``configs/*.yaml`` whose ``server.http.addr``
is ``host:port`` (the layout ``kratos new`` creates and the ``conf.Server``
message reads). The program is the directory holding ``configs``.
"""

import re

from .deployed import _yaml_files

LOOPBACK = frozenset({"localhost", "127.0.0.1", "0.0.0.0", "[::1]"})


def kratos_ports(root):
    """{port: {program directory ("" for the root)}} of Kratos configs."""
    try:
        import yaml
    except ImportError:
        return {}
    found = {}
    for path, relative in _yaml_files(root):
        parts = relative.split("/")
        if len(parts) < 2 or parts[-2] != "configs":
            continue
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, yaml.YAMLError, ValueError):
            continue
        server = data.get("server") if isinstance(data, dict) else None
        http = server.get("http") if isinstance(server, dict) else None
        address = http.get("addr") if isinstance(http, dict) else None
        match = (
            re.fullmatch(r"[^:\s]*:(\d+)", address)
            if isinstance(address, str)
            else None
        )
        if match:
            found.setdefault(int(match.group(1)), set()).add("/".join(parts[:-2]))
    return found


def under(file, directory):
    return directory == "" or file == directory or file.startswith(directory + "/")


def address_port(address):
    """The port of a listen address (``:8080``, ``0.0.0.0:8000``,
    ``[::]:9000``, ``8080``), or None."""
    if isinstance(address, int):
        return address if 0 < address < 65536 else None
    text = str(address).strip()
    match = re.fullmatch(r"(?:(?:\[[^\]]*\]|[^:\s\[\]]*):)?(\d{1,5})", text)
    if match is None:
        return None
    port = int(match.group(1))
    return port if 0 < port < 65536 else None


def program_ports(listens, project):
    """{port: {program directory ("" for the root)}} of ``(file, port)``
    listen sites, by the project holding each (None: not known)."""
    found = {}
    for file, port in listens:
        program = project(file)
        if port is None or program is None:
            continue
        found.setdefault(port, set()).add("" if program == "." else program)
    return found


def merge_ports(*maps):
    merged = {}
    for ports in maps:
        for port, programs in ports.items():
            merged.setdefault(port, set()).update(programs)
    return merged


# Modules whose servers listen with ``listen(port)`` or ``listen({port})``.
SCRIPT_SERVERS = frozenset(
    {"http", "https", "http2", "net", "express", "koa", "fastify"}
)


def _text(node, content):
    return content[node.start_byte : node.end_byte].decode("utf-8", "replace")


def _walk(node):
    stack = [node]
    while stack:
        current = stack.pop()
        yield current
        stack.extend(current.named_children)


def _script_modules(root, content):
    """The modules a script imports or requires."""
    found = set()
    for node in _walk(root):
        if node.type == "import_statement":
            source = node.child_by_field_name("source")
            if source is not None:
                found.add(_text(source, content).strip("'\"`"))
        elif node.type == "call_expression":
            function = node.child_by_field_name("function")
            arguments = node.child_by_field_name("arguments")
            if (
                function is not None
                and _text(function, content) == "require"
                and arguments is not None
                and arguments.named_children
                and arguments.named_children[0].type == "string"
            ):
                found.add(_text(arguments.named_children[0], content).strip("'\"`"))
    return {m.removeprefix("node:") for m in found}


def _module_number(root, content, name):
    """The number literal a module-level ``const`` declares ``name`` with,
    or None."""
    for statement in root.named_children:
        if statement.type != "lexical_declaration" or (
            _text(statement.children[0], content) != "const"
        ):
            continue
        for declarator in statement.named_children:
            found = declarator.child_by_field_name("name")
            value = declarator.child_by_field_name("value")
            if (
                found is not None
                and _text(found, content) == name
                and value is not None
                and value.type == "number"
            ):
                return value
    return None


def script_listens(file, tree, content, evaluate):
    """(file, port) of each ``x.listen(port)`` / ``x.listen({port})`` call in
    a script that imports a server module (``SCRIPT_SERVERS``), the port a
    number or a value ``evaluate(node)`` folds to a number."""
    root = tree.root_node
    if not _script_modules(root, content) & SCRIPT_SERVERS:
        return []
    found = []
    for node in _walk(root):
        if node.type != "call_expression":
            continue
        function = node.child_by_field_name("function")
        arguments = node.child_by_field_name("arguments")
        if (
            function is None
            or arguments is None
            or function.type != "member_expression"
        ):
            continue
        prop = function.child_by_field_name("property")
        if prop is None or _text(prop, content) != "listen":
            continue
        first = next(iter(arguments.named_children), None)
        if first is not None and first.type == "object":
            first = next(
                (
                    item.child_by_field_name("value")
                    for item in first.named_children
                    if item.type == "pair"
                    and _text(item.child_by_field_name("key"), content) == "port"
                ),
                None,
            )
        if first is None:
            continue
        if first.type == "identifier":
            # ``const port = 3001`` at the top of the module.
            first = _module_number(root, content, _text(first, content)) or first
        if first.type == "number":
            value = _text(first, content)
        else:
            value = evaluate(first)
        port = address_port(value) if value and value.isdigit() else None
        if port is not None:
            found.append((file, port))
    return found


# Python calls that listen, by the module the file imports: the keyword
# that holds the port.
_PYTHON_RUNS = {"uvicorn": "run", "flask": "run", "aiohttp": "run_app"}


def _python_port(node, content, evaluate):
    """The port a Python expression gives: an integer, or (``evaluate``) a
    value that folds to digits, through ``int(...)``."""
    if node.type == "integer":
        return address_port(int(_text(node, content)))
    if evaluate is None:
        return None
    if node.type == "call":
        function = node.child_by_field_name("function")
        arguments = node.child_by_field_name("arguments")
        given = (
            [c for c in arguments.named_children if c.type != "comment"]
            if arguments is not None
            else []
        )
        if (
            function is not None
            and _text(function, content) == "int"
            and len(given) == 1
            and given[0].type != "keyword_argument"
        ):
            node = given[0]
    value = evaluate(node)
    return address_port(int(value)) if value and value.isdigit() else None


def python_listens(file, tree, content, evaluate=None):
    """(file, port) of a Python program's listen calls with a fixed port:
    ``socket``'s ``s.bind((host, port))``, ``uvicorn.run(..., port=)``,
    Flask's ``app.run(port=)`` and aiohttp's ``web.run_app(..., port=)``, in
    a file importing that module. The port is an integer, or a value
    ``evaluate(node)`` folds to digits (an environment read with a
    fallback, through ``int(...)``)."""
    root = tree.root_node
    modules = set()
    for node in _walk(root):
        if node.type == "import_statement":
            for name in node.named_children:
                text = _text(name, content).split(" as ")[0]
                modules.add(text.split(".")[0])
        elif node.type == "import_from_statement":
            name = node.child_by_field_name("module_name")
            if name is not None:
                modules.add(_text(name, content).split(".")[0])
    runs = {_PYTHON_RUNS[m] for m in modules if m in _PYTHON_RUNS}
    found = []
    for node in _walk(root):
        if node.type != "call":
            continue
        function = node.child_by_field_name("function")
        arguments = node.child_by_field_name("arguments")
        if function is None or arguments is None:
            continue
        called = _text(function, content).rsplit(".", 1)[-1]
        if called == "bind" and "socket" in modules:
            first = next(iter(arguments.named_children), None)
            if (
                first is not None
                and first.type == "tuple"
                and len(first.named_children) == 2
            ):
                port = _python_port(first.named_children[1], content, evaluate)
                if port is not None:
                    found.append((file, port))
        elif called in runs:
            for item in arguments.named_children:
                if item.type != "keyword_argument":
                    continue
                name = item.child_by_field_name("name")
                value = item.child_by_field_name("value")
                if name is not None and _text(name, content) == "port" and value:
                    port = _python_port(value, content, evaluate)
                    if port is not None:
                        found.append((file, port))
    return [item for item in found if item[1] is not None]
