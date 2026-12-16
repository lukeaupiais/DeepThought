"""Go HTTP routes from the Go type checker's facts (``go_facts``).

A route is a method call whose receiver go/types types as a router of gin,
Echo, chi, Fiber, httprouter or PocketBase, so the router is known by its type, not by the name the
code gives it. The router's prefix is followed through the references
gofacts gives: the variable or struct field it is assigned to, the call it
is (``r.Group("/v1").GET(...)``), the parameter of a module function a call
passes it to, or a func literal's parameter (chi's ``r.Route(prefix,
func(r chi.Router) {...})``), also one a module function returns
(``r.Route(prefix, routes(api))``). The handler is the module function or method
the handler argument names, or the one a call there calls (a handler
factory, ``h.Create()``).

The libraries' APIs (which methods register routes, where the handler and
the path are among the arguments) are written here: no tool states what a
router method does.
"""

import re
from dataclasses import dataclass, replace

from .folding import ALTERNATIVES as _ALTERNATIVES
from .go_modules import nearest
from .http import ANY_METHOD, HTTP_METHODS, PLACEHOLDER


@dataclass(frozen=True)
class _Framework:
    name: str
    # Verb methods: method name -> HTTP method.
    verbs: dict
    # Methods registering any method: (path index, handler index).
    any: dict
    # Methods taking the method first: name -> (path index, first handler
    # index); the methods are a string (Handle, Add) or []string (Match).
    explicit: dict
    # Handler position among the arguments after the path: 0 or -1.
    handler: int
    # Methods returning a router under a prefix written first (Group).
    groups: frozenset
    # Methods returning the same router (Use, With).
    same: frozenset
    # Methods calling a func literal with the router under a prefix written
    # first (chi Route), or with the same router (chi Group).
    scoped: frozenset = frozenset()
    scoped_same: frozenset = frozenset()
    # The router types, and among them the roots, which no prefix is
    # added to (gin's Engine).
    types: frozenset = frozenset()
    roots: frozenset = frozenset()
    # Methods mounting a router under a prefix: (prefix, router) arguments
    # (chi's Mount, Fiber's Mount).
    mounts: frozenset = frozenset()


_UPPER = {m: m for m in ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS")}
_TITLE = {m.title(): m for m in HTTP_METHODS}

_GIN = _Framework(
    "gin",
    _UPPER,
    {"Any": (0, -1)},
    {"Handle": (1, 2), "Match": (1, 2)},
    -1,  # middleware first, the handler last
    frozenset({"Group"}),
    frozenset({"Use"}),
    types=frozenset({"Engine", "RouterGroup", "IRouter", "IRoutes"}),
    roots=frozenset({"Engine"}),
)
_ECHO = _Framework(
    "echo",
    _UPPER,
    {"Any": (0, 1)},
    {"Add": (1, 2), "Match": (1, 2)},
    0,  # the handler first, then route middleware
    frozenset({"Group"}),
    frozenset(),
    types=frozenset({"Echo", "Group"}),
    roots=frozenset({"Echo"}),
)
_CHI = _Framework(
    "chi",
    _TITLE,
    {"Handle": (0, -1), "HandleFunc": (0, -1)},
    {"Method": (1, 2), "MethodFunc": (1, 2)},
    -1,
    frozenset({"Route"}),
    frozenset({"With"}),
    frozenset({"Route"}),
    frozenset({"Group"}),
    types=frozenset({"Mux", "Router"}),
    roots=frozenset({"Mux"}),
    mounts=frozenset({"Mount"}),
)
# Fiber v2: Get(path, handlers ...Handler), run in order; the endpoint is
# the first that does not call c.Next() (GoRoute.candidates), by
# convention the last.
_FIBER_V2 = _Framework(
    "fiber",
    _TITLE,
    {"All": (0, -1)},
    {"Add": (1, 2)},
    -1,
    frozenset({"Group"}),
    frozenset({"Use"}),
    frozenset({"Route"}),
    types=frozenset({"App", "Group", "Router"}),
    roots=frozenset({"App"}),
    mounts=frozenset({"Mount"}),
)
# Fiber v3: Get(path, handler, middleware ...Handler), which registers
# append([]any{handler}, middleware...) run in order: the endpoint is the
# first that does not call c.Next() (GoRoute.candidates), written last
# (auth.Post("/logout", Protected(), Logout)) or first
# (Get("/x", ctl.Get, Restrict())); Route(path) returns a Register whose
# verbs take no path.
_FIBER_V3 = _Framework(
    "fiber",
    _TITLE,
    {"All": (0, -1)},
    {"Add": (1, 2)},
    -1,
    frozenset({"Group", "Route"}),
    frozenset({"Use"}),
    types=frozenset({"App", "Group", "Router", "Register"}),
    roots=frozenset({"App"}),
)

# julienschmidt/httprouter: GET(path, handle) and the other verbs;
# Handle/Handler/HandlerFunc(method, path, handler). No groups or
# middleware: a Router is the root.
_HTTPROUTER = _Framework(
    "httprouter",
    _UPPER,
    {},
    {"Handle": (1, 2), "Handler": (1, 2), "HandlerFunc": (1, 2)},
    0,
    frozenset(),
    frozenset(),
    types=frozenset({"Router"}),
    roots=frozenset({"Router"}),
)

# PocketBase's router (tools/router): GET(path, action) and the other
# verbs, Any(path, action) and Route(method, path, action) on a
# RouterGroup, which Router embeds; Group(prefix) is a group under the
# prefix, and Bind/BindFunc/Unbind return the same group.
_POCKETBASE = _Framework(
    "pocketbase",
    _UPPER,
    {"Any": (0, 1)},
    {"Route": (1, 2)},
    0,
    frozenset({"Group"}),
    frozenset({"Bind", "BindFunc", "Unbind"}),
    types=frozenset({"Router", "RouterGroup"}),
    roots=frozenset({"Router"}),
)

# gorilla/mux: Handle/HandleFunc(path, handler) return a Route, whose
# Methods(...) call names the methods (any method without one);
# PathPrefix/Path(prefix).Subrouter() is a router under the prefix, and
# NewRoute() a route with its router's matchers and no path of its own.
_GORILLA = _Framework(
    "gorilla-mux",
    {},
    {"Handle": (0, 1), "HandleFunc": (0, 1)},
    {},
    0,
    frozenset({"PathPrefix", "Path"}),
    frozenset(
        {"Subrouter", "NewRoute", "Methods", "Name", "Schemes", "Host", "Headers"}
    ),
    types=frozenset({"Router", "Route"}),
)

# gorilla/mux: Handler/HandlerFunc on the Route a Path or PathPrefix call
# returns give that route its handler.
_GORILLA_ROUTE_HANDLERS = frozenset({"Handler", "HandlerFunc"})

# A router the module writes itself (a type serving HTTP whose method
# registers a route, see GoRouters._own_registrars): the handler last.
_OWN = _Framework(
    "go-own-router",
    {},
    {},
    {},
    -1,
    frozenset(),
    frozenset(),
)


# Huma (an OpenAPI framework over a router): an operation registers where a
# call is given a huma.Operation and then its handler (huma.Register(api,
# op, handler), or a module function wrapping it), its method and path the
# Operation literal's; the verb functions (huma.Get(api, path, handler))
# register one each. An API made from a router (an adapter such as
# humaecho.NewWithGroup(e, group, config), or a module function returning
# one) serves under that router's prefixes.
_HUMA = {"github.com/danielgtaylor/huma/v2": "huma"}
# Packages whose importers register routes without a router package.
API_PACKAGES = _HUMA
_HUMA_VERBS = {m.title(): m for m in ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD")}


def _huma(type_name):
    """The Huma type ``(import path, name)`` names, else None."""
    if type_name is None or nearest(_HUMA, type_name[0]) is None:
        return None
    return type_name[1]


def _http_methods(texts):
    """The HTTP methods ``texts`` name, each one or a comma-separated list
    ("GET,POST"); None when one is not an HTTP method."""
    found = []
    for text in texts or ():
        if text is None:
            return None
        for method in text.split(","):
            method = method.strip()
            if method not in HTTP_METHODS:
                return None
            if method not in found:
                found.append(method)
    return tuple(found) or None


def _own_part(part):
    """A record field's part as a path part: ("s", text), ("p", index),
    ("f", field reference) or ("?",)."""
    if part[0] == "s":
        return part
    if part[0] == "p":
        return ("p", part[1])
    if part[0] == "f" and part[1] is not None:
        return part
    return ("?",)


def _record_methods(parts):
    """The methods of a record field made of ``parts``: a parameter, or
    HTTP methods written as constants."""
    if not parts:
        return None
    if len(parts) == 1 and parts[0][0] == "p":
        return ("param", parts[0][1])
    if all(p[0] == "s" for p in parts):
        listed = _http_methods([p[1] for p in parts])
        return ("fixed", listed) if listed else None
    return None


def _collapse(path):
    """Slashes doubled where parts are joined made single."""
    while "//" in path:
        path = path.replace("//", "/")
    return path


ROUTER_PACKAGES = {
    "github.com/gorilla/mux": _GORILLA,
    "github.com/gin-gonic/gin": _GIN,
    "github.com/labstack/echo/v4": _ECHO,
    "github.com/labstack/echo": _ECHO,
    "github.com/go-chi/chi/v5": _CHI,
    "github.com/go-chi/chi": _CHI,
    "github.com/gofiber/fiber/v2": _FIBER_V2,
    "github.com/gofiber/fiber/v3": _FIBER_V3,
    "github.com/julienschmidt/httprouter": _HTTPROUTER,
    # PocketBase, under both module paths it has been published at.
    "github.com/pocketbase/pocketbase/tools/router": _POCKETBASE,
    "ganigeorgiev.com/pocketbase/pocketbase/tools/router": _POCKETBASE,
}


def router_framework(package):
    """The router model of a Go package path: ``ROUTER_PACKAGES``' entry,
    or its module's nearest known major version (``go_modules``)."""
    found = nearest(ROUTER_PACKAGES, package)
    return None if found is None else ROUTER_PACKAGES[found]


@dataclass(frozen=True)
class GoRoute:
    """A route call: its framework, methods, full paths (PLACEHOLDER where
    the code does not fix the text, at the start for a router whose prefix
    is not followed), the reference of its handler function, and of the
    first parameter of a handler written as a func literal."""

    file: str
    line: int
    column: int  # 0-based
    method: str  # the router method called
    framework: str
    methods: tuple[str, ...]
    paths: tuple[str, ...]
    handler: tuple | None
    literal: tuple | None = None
    # Fiber: (function reference, func literal parameter reference, whether
    # the argument is a call, a factory returning the handler) of each
    # handler argument in the order Fiber runs them, when more than one.
    candidates: tuple = ()
    # The module functions run before the handler as middleware (the
    # function each names or calls): the route call's other handler
    # arguments, the router's Use calls, and the middleware arguments of the
    # groups (Group, With) it is made under.
    middleware: tuple = ()
    # The startup values its paths take where they hold a read_token: (token,
    # "config" or "env", configuration key path or variable, the code's
    # text for an unset variable or None, file reading it).
    reads: tuple = ()


# A path part the program reads at startup (a configuration key, an
# environment variable): PLACEHOLDER marked with the read's number, resolved
# where the deployments and configuration documents are known
# (resolve_reads); taken as PLACEHOLDER when they give no one text.
_READ = re.compile("\x00\x01(\\d+)\x01")


def read_token(number):
    return f"{PLACEHOLDER}\x01{number}\x01"


def resolve_reads(route, config_value, environment_value):
    """The paths of ``route`` with its read_tokens replaced: a
    configuration read by ``config_value(key, file)``, an environment read
    by ``environment_value(file)(variable, fallback)`` (texts joined by
    ``alternatives`` give one path each). PLACEHOLDER where neither gives
    a literal text."""
    if not route.reads:
        return route.paths
    texts = {}
    for token, kind, key, default, file in route.reads:
        if kind == "config":
            text = config_value(key, file)
        else:
            text = environment_value(file)(key, default)
        options = set((PLACEHOLDER if text is None else text).split(_ALTERNATIVES))
        texts[token] = sorted(options)[:8]
    paths = set()
    for path in route.paths:
        found = [path]
        for token, options in texts.items():
            if token in path:
                found = [p.replace(token, o) for p in found for o in options]
        for p in found:
            if path.startswith(PLACEHOLDER + "\x01") and not p.startswith(
                ("/", PLACEHOLDER)
            ):
                # A prefix read without its slash ("api"): routers join it
                # under the root.
                p = "/" + p
            paths.add(_READ.sub(PLACEHOLDER, re.sub("/{2,}", "/", p)))
    return tuple(sorted(paths))


def _joined(prefix, path):
    if not path:
        return prefix
    if path.startswith(PLACEHOLDER) and not prefix.strip(PLACEHOLDER + "/"):
        # An unknown prefix before a path that starts unknown: one unknown
        # base (a router not followed, under baseURL + "/items").
        return path
    return prefix.rstrip("/") + "/" + path.lstrip("/") if prefix else path


@dataclass(frozen=True)
class _Registrar:
    """What a module function registering routes from its parameters does:
    the framework of the router call it reaches; the path, a parameter or
    the elements of one ("param"/"element", index); the methods, fixed
    ("fixed", methods) or a parameter ("param", index); the handlers in
    the order the router call takes them (("param", index) or ("fn",
    function reference or None)); and the router, a parameter ("param",
    index), the router call inside it ("call", call), or a reference the
    function's caller passes ("ref", reference)."""

    framework: _Framework
    path: tuple
    methods: tuple
    handlers: tuple
    router: tuple


class GoRouters:
    """The routes of every router call in ``facts`` (a GoFacts)."""

    def __init__(self, facts):
        self.calls = {c.reference: c for c in facts.calls if c.reference is not None}
        # {(kind, key, default, file): read_token} of the startup values
        # router paths take.
        self.reads = {}
        self.assigned = {}
        self.scopes = {}
        for call in facts.calls:
            if self._framework(call) is None:
                continue
            if call.assigned is not None:
                self.assigned.setdefault(call.assigned, []).append(("call", call))
            # The router parameter of a func literal (r.Route("/x",
            # func(r chi.Router) {...})) or of a function or method passed
            # as a value (r.Route("/x", api.ConfigureRouter)).
            for parameters in (call.literal_parameters, call.callback_parameters):
                for index, parameter in enumerate(parameters):
                    if parameter is not None:
                        self.scopes.setdefault(parameter, []).append((call, index))
        # Routers mounted under a prefix, by the reference of the variable
        # or field they are held in: one mounted directly, or the variable
        # a module function returns when the mount is given its call
        # (chi's r.Mount("/ui", web.Mount(...))).
        returned = {}
        for function, variable in facts.returns:
            if function is not None and variable is not None:
                returned.setdefault(function, set()).add(variable)
        self.mounted = {}
        for call in facts.calls:
            framework = self._framework(call)
            if (
                framework is None
                or call.method not in framework.mounts
                or len(call.refs) < 2
                or call.refs[1] is None
            ):
                continue
            if call.refs[1][0] == "o":
                self.mounted.setdefault(call.refs[1], []).append(call)
            elif call.refs[1][0] == "c" and len(call.functions) > 1:
                for variable in returned.get(call.functions[1], ()):
                    self.mounted.setdefault(variable, []).append(call)
        self.constructed = set()
        for new in facts.constructors:
            if new.type is not None and router_framework(new.type[0]) is not None:
                self.constructed.add(new.reference)
                if new.assigned is not None:
                    self.assigned.setdefault(new.assigned, []).append(("new", None))
        # Huma APIs made from a router: (call, router argument index) by
        # what the call is assigned to, and by the call.
        self.api_made = {}
        self.literals = {}
        for literal in getattr(facts, "literals", ()):
            if _huma(literal.type) == "Operation":
                self.literals.setdefault(literal.file, []).append(literal)
        for call in (*facts.calls, *getattr(facts, "module_calls", ())):
            if not any(_huma(t) == "API" for t in call.result_types):
                continue
            routers = [
                i
                for i, t in enumerate(call.types)
                if t is not None
                and router_framework(t[0]) is not None
                and t[1] in router_framework(t[0]).types
                and i < len(call.refs)
                and call.refs[i] is not None
            ]
            if not routers:
                continue
            made = (call, routers[-1])
            if call.assigned is not None:
                self.api_made.setdefault(call.assigned, []).append(made)
            if call.reference is not None:
                self.api_made.setdefault(call.reference, []).append(made)
        # Calls made on a call's result, by the call (gorilla/mux's
        # Handle(...).Methods("PUT")).
        self.chained = {}
        for call in facts.calls:
            if call.operand is not None and call.operand[0] == "c":
                self.chained.setdefault(call.operand, []).append(call)
        # Use calls by the router they are made on.
        self.uses = {}
        for call in facts.calls:
            if (
                call.method == "Use"
                and call.operand is not None
                and self._framework(call) is not None
            ):
                self.uses.setdefault(call.operand, []).append(call)
        self.passed = {}
        for left, right in facts.aliases:
            if left is not None and right is not None:
                self.passed.setdefault(left, []).append(right)
        for passing in facts.passes:
            for argument, parameter in passing.arguments:
                if argument is not None and parameter is not None:
                    self.passed.setdefault(parameter, []).append(argument)
        # The module's functions shaped like a route registration: which
        # function and parameter each parameter reference (or range
        # variable over a parameter) is.
        self.params = getattr(facts, "params", {})
        self.param_of, self.element_of = {}, {}
        for function, params in self.params.items():
            for index, reference in enumerate(params.params):
                if reference is not None:
                    self.param_of[reference] = (function, index)
            for reference, index in params.ranges.items():
                self.element_of[reference] = (function, index)
        self.module_calls = list(getattr(facts, "module_calls", ()))
        # The library-typed fields the values module functions return hold,
        # and the calls of those functions by what they are assigned to.
        self.built = getattr(facts, "built", {})
        self.made = {}
        for call in (*facts.calls, *self.module_calls):
            if call.callee in self.built and call.assigned is not None:
                self.made.setdefault(call.assigned, []).append(call)
        self._all_calls = (*self.calls.values(), *self.module_calls)
        # Routers the module writes itself: route-shaped methods of types
        # serving HTTP; route records by the fields they set; the methods
        # of the module a call through an interface method runs, by the
        # interface method's (file, line); the calls giving a func
        # literal's parameter, by the parameter.
        self.serves_http = getattr(facts, "serves_http", set())
        self.scoped = getattr(facts, "scoped", {})
        self.field_reads = getattr(facts, "field_reads", {})
        self.records = {}
        for record in getattr(facts, "records", ()):
            for reference in record.fields:
                if reference is not None:
                    self.records.setdefault(reference, []).append(record)
        known = {}
        for reference in self.params:
            known.setdefault(reference[1:3], []).append(reference)
        self.dispatch = {}
        for implements in getattr(facts, "implementations", ()):
            for method, target in implements.dispatches:
                for reference in known.get(target[:2], ()):
                    targets = self.dispatch.setdefault(method[:2], [])
                    if reference not in targets:
                        targets.append(reference)
        self.callbacks = {}
        for call in self._all_calls:
            for parameter in call.literal_parameters:
                if parameter is not None:
                    self.callbacks.setdefault(parameter, []).append(call)

    @staticmethod
    def _framework(call):
        if call.receiver is None:
            return None
        framework = router_framework(call.receiver[0])
        if framework is None or call.receiver[1] not in framework.types:
            return None
        return framework

    def _parents(self, call, seen):
        """The prefixes of the router a router call is made on."""
        framework = self._framework(call)
        if call.receiver[1] in framework.roots:
            mounts = self.mounted.get(call.operand, ())
            if not mounts:
                return {""}
            # A root router mounted under a prefix (chi's r.Mount("/api",
            # api)) takes the prefix of each mount.
            found = set()
            for mount in mounts:
                own = self._path_text(mount, 0)
                found |= {_joined(p, own) for p in self._parents(mount, seen)}
            return found
        return self.prefixes(call.operand, seen)

    def prefixes(self, ref, seen=frozenset()):
        """The prefixes of the router ``ref`` holds; PLACEHOLDER for one
        that is not followed."""
        if ref is None or ref in seen or len(seen) > 24:
            return {PLACEHOLDER}
        seen = seen | {ref}
        if ref in self.api_made:
            found = set()
            for call, index in self.api_made[ref]:
                found |= self.prefixes(call.refs[index], seen)
            if ref[0] == "c":
                return found or {PLACEHOLDER}
        if ref[0] == "c":
            if ref in self.constructed:
                return {""}
            call = self.calls.get(ref)
            if call is None:
                return {PLACEHOLDER}
            return self._made(call, seen)
        found = set()
        for call, index in self.api_made.get(ref, ()):
            found |= self.prefixes(call.refs[index], seen)
        for kind, call in self.assigned.get(ref, ()):
            found |= {""} if kind == "new" else self._made(call, seen)
        for call, index in self.scopes.get(ref, ()):
            framework = self._framework(call)
            parents = self._parents(call, seen)
            if call.method in framework.scoped:
                own = self._path_text(call, 0)
                found |= {_joined(p, own) for p in parents}
            elif call.method in framework.scoped_same:
                found |= parents
        for argument in self.passed.get(ref, ()):
            found |= self.prefixes(argument, seen)
        return found or {PLACEHOLDER}

    def _made(self, call, seen):
        """The prefixes of the router a router call returns."""
        framework = self._framework(call)
        if framework is None:
            return {PLACEHOLDER}
        parents = self._parents(call, seen)
        if call.method in framework.groups:
            own = self._path_text(call, 0)
            return {_joined(p, own) for p in parents}
        if (
            call.method in framework.same
            or call.method in framework.verbs
            or call.method in framework.any
            or call.method in framework.explicit
        ):
            # A route call returning a router returns the one it was made
            # on (gin's r.GET(...).POST(...), Fiber's chained verbs).
            return parents
        return {PLACEHOLDER}

    def middleware(self, ref, seen=frozenset()):
        """The middleware run before the routes of the router ``ref`` holds,
        as (function reference, file, line of the Use call or None): its
        own Use calls, and those of the router it is made from (a Group's or
        With's middleware arguments, the router a scoped func literal is
        given, one it is mounted on or passed from). A Use call applies to
        the routes registered after it."""
        if ref is None or ref in seen or len(seen) > 24:
            return set()
        seen = seen | {ref}
        found = {
            (f, use.file, use.line)
            for use in self.uses.get(ref, ())
            for f in use.functions
            if f is not None
        }
        if ref[0] == "c":
            call = self.calls.get(ref)
            return found | (self._made_middleware(call, seen) if call else set())
        for kind, call in self.assigned.get(ref, ()):
            if kind == "call":
                found |= self._made_middleware(call, seen)
        for call, _ in self.scopes.get(ref, ()):
            found |= self.middleware(call.operand, seen)
        for mount in self.mounted.get(ref, ()):
            found |= self.middleware(mount.operand, seen)
        for argument in self.passed.get(ref, ()):
            found |= self.middleware(argument, seen)
        return found

    def _made_middleware(self, call, seen):
        """The middleware of the router a router call returns."""
        framework = self._framework(call)
        if framework is None:
            return set()
        own = ()
        if call.method in framework.groups and call.method not in framework.scoped:
            own = call.functions[1:]
        elif call.method in framework.same:
            own = call.functions
        elif not (
            call.method in framework.verbs
            or call.method in framework.any
            or call.method in framework.explicit
        ):
            return set()
        # The router made takes the middleware its parent has when it is
        # made: Use calls written after this call do not reach it.
        return {(f, None, None) for f in own if f is not None} | {
            (f, None, None)
            for f, file, line in self.middleware(call.operand, seen)
            if file != call.file or line < call.line
        }

    @staticmethod
    def _text(call, index):
        texts = call.texts[index] if index < len(call.texts) else None
        return texts[0] if texts and len(texts) == 1 else PLACEHOLDER

    def _path_text(self, call, index):
        """The path text of the argument; with a read_token for a value the
        program reads at startup."""
        text = self._text(call, index)
        if PLACEHOLDER in text:
            return self._read(call, index) or text
        return text

    def _read(self, call, index):
        """The argument's text with a read_token where it is a configuration
        key or an environment variable the program reads (gofacts
        ``config``, ``env``), or holds one (``part``: "/" + cfg.Prefix);
        else None."""
        texts = call.texts[index] if index < len(call.texts) else None
        value = call.values[index] if index < len(call.values) else None
        if value is None:
            return None
        before = after = ""
        if texts and len(texts) == 1 and texts[0].count(PLACEHOLDER) == 1:
            value = value.part
            before, _, after = texts[0].partition(PLACEHOLDER)
        elif texts:
            return None
        if value is None or not (value.config or value.env):
            return None
        read = (
            ("config", value.config, None, call.file)
            if value.config
            else ("env", value.env, value.default, call.file)
        )
        if read not in self.reads:
            self.reads[read] = read_token(len(self.reads))
        return before + self.reads[read] + after

    def routes(self):
        """GoRoute of each route call; with the reason for each router call
        that registers a route the reader cannot read: (routes, unread)."""
        found, unread = [], []
        registrars, forwarding = self._registrars()
        for call in self.calls.values():
            framework = self._framework(call)
            if framework is None:
                continue
            if call.reference in forwarding:
                # Read where the function around it is called: a route with
                # no paths here keeps the file's reader from reading it.
                found.append(self._marker(call, framework))
                continue
            route = self._route(call, framework)
            if route is None:
                continue
            if isinstance(route, str):
                unread.append((call.file, call.line, route))
                continue
            found.append(route)
        found.extend(self._huma_routes())
        done = set()
        for call, callee in self._sites(registrars):
            key = (call.file, call.line, call.column, call.method)
            if key in done:
                continue
            registrar = self._through(call, callee, registrars[callee])
            if call.reference in forwarding:
                done.add(key)
                found.append(self._marker(call, registrar.framework))
                continue
            route = self._forwarded_route(call, callee, registrar)
            if route is None:
                continue
            done.add(key)
            if isinstance(route, str):
                unread.append((call.file, call.line, route))
            else:
                found.append(route)
        tokens = {token: read for read, token in self.reads.items()}
        found = [
            replace(
                route,
                reads=tuple(
                    (token, *read)
                    for token, read in tokens.items()
                    if any(token in path for path in route.paths)
                ),
            )
            if tokens and any("\x01" in path for path in route.paths)
            else route
            for route in found
        ]
        return found, unread

    def _huma_routes(self):
        """GoRoute of each Huma operation registration."""
        found = []
        registrations = []
        for call in self._all_calls:
            handler = None
            if (
                call.receiver is None
                and nearest(_HUMA, call.declared or "")
                and (call.method in _HUMA_VERBS)
            ):
                texts = call.texts[1] if len(call.texts) > 1 else None
                handler = self._handler(call, 2)
                literal = self._literal(call, 2)
                if (handler is None and literal is None) or not texts:
                    continue
                methods, paths = (_HUMA_VERBS[call.method],), tuple(texts)
                found.append((call, methods, paths, handler, literal))
                continue
            for index, kind in enumerate(call.types):
                if _huma(kind) != "Operation":
                    continue
                argument = call.refs[index] if index < len(call.refs) else None
                if argument is not None and argument[0] != "c":
                    continue  # an operation held in a variable or parameter
                handler = self._handler(call, index + 1)
                literal = self._literal(call, index + 1)
                if handler is not None or literal is not None:
                    registrations.append((call, handler, literal))
                break
        by_file = {}
        for call, handler, literal in registrations:
            by_file.setdefault(call.file, []).append((call, handler, literal))
        for file, calls in by_file.items():
            calls.sort(key=lambda c: (c[0].line, c[0].column))
            literals = sorted(
                self.literals.get(file, ()), key=lambda lit: (lit.line, lit.column)
            )
            for position, (call, handler, function) in enumerate(calls):
                start = (call.line, call.column)
                end = (
                    (calls[position + 1][0].line, calls[position + 1][0].column)
                    if position + 1 < len(calls)
                    else None
                )
                literal = next(
                    (
                        lit
                        for lit in literals
                        if (lit.line, lit.column) >= start
                        and (end is None or (lit.line, lit.column) < end)
                    ),
                    None,
                )
                if literal is None:
                    continue
                elements = dict(literal.elements)
                method = elements.get("Method")
                path = elements.get("Path")
                method = method.text.upper() if method and method.text else None
                path = path.text if path and path.text is not None else None
                if method not in HTTP_METHODS or path is None:
                    continue
                found.append((call, (method,), (path,), handler, function))
        routes = []
        for call, methods, paths, handler, function in found:
            api = next(
                (
                    call.refs[i]
                    for i, t in enumerate(call.types)
                    if _huma(t) == "API" and i < len(call.refs)
                ),
                None,
            )
            parents = self.prefixes(api) if api is not None else {PLACEHOLDER}
            routes.append(
                GoRoute(
                    call.file,
                    call.line,
                    call.column,
                    call.method,
                    "huma",
                    methods,
                    tuple(sorted({_joined(p, t) for p in parents for t in paths})),
                    handler,
                    function,
                )
            )
        return routes

    @staticmethod
    def _marker(call, framework):
        return GoRoute(
            call.file,
            call.line,
            call.column,
            call.method,
            framework.name,
            (),
            (),
            None,
        )

    # Routes registered through the module's own functions: a function
    # whose parameters a router call takes as its path (and handlers,
    # method, router) registers a route wherever it is called, with what
    # that call passes (a route group type wrapping gin's, a helper
    # registering one handler under several paths). The function is known
    # by what it does with its parameters, followed through the module's
    # functions calling it with theirs, not by its name.
    #
    # A router the module writes itself is known the same way: a method of
    # a module type serving HTTP (a ServeHTTP method) taking two strings
    # and handlers, one string an HTTP method wherever a caller writes it
    # (r.Handle("GET", pattern, h)). Routes kept as records and registered
    # later (for _, r := range rr.routes { router.Handle(r.method,
    # r.pattern, r.handlers) }) are registered where each record literal
    # is made, from what its fields are made of: the parameters of the
    # function making it (a route method), the fields of the value it is
    # called on (a prefix), constants. A field of a value given to a func
    # literal by a call whose function makes a record of it (rr.Group(
    # "/api", func(api RouteRegister) {...}), that function's record of
    # prefix: rr.prefix + pattern) is what that record sets it to.

    def _sites(self, registrars):
        """(call, function) of each call of the module's functions that
        register routes, a call through an interface method once for each
        method of the module it runs."""
        return [
            (call, callee)
            for call in self._all_calls
            for callee in self._callees(call)
            if callee in registrars
        ]

    @staticmethod
    def _through(call, callee, registrar):
        """``registrar`` as a call through an interface reaches it: the
        value may be any type implementing the interface, a library's
        router too, so the router the module's type holds says nothing of
        the prefix."""
        if callee != call.callee and registrar.router[0] == "call":
            return replace(registrar, router=("ref", None))
        return registrar

    def _callees(self, call):
        if call.callee is None:
            return ()
        return (call.callee, *self.dispatch.get(call.callee[1:3], ()))

    def _arguments(self, call, index, params):
        """The argument indices of ``call`` that give parameter ``index``
        of a function with ``params`` (GoParams): one, or each variadic
        argument (the spread slice when the call spreads one)."""
        count = len(call.refs)
        if params.variadic and index == len(params.params) - 1 and not call.ellipsis:
            return list(range(index, count))
        return [index] if index < count else []

    def _parameter(self, reference, function=None):
        """("param" or "element", function, index) of a parameter reference
        (or range variable over one), optionally of ``function``."""
        for kind, table in (("param", self.param_of), ("element", self.element_of)):
            found = table.get(reference)
            if found is not None and (function is None or found[0] == function):
                return kind, found[0], found[1]
        return None

    def _registrars(self):
        """({function reference: _Registrar} of the module's functions that
        register a route from their parameters; the references of the
        router and helper calls inside them that are read where the
        function is called)."""
        registrars, forwarding = {}, set()
        for call in self.calls.values():
            framework = self._framework(call)
            if framework is None or framework in (_GORILLA, _FIBER_V3):
                continue
            for function, registrar in self._base_registrars(call, framework):
                registrars.setdefault(function, registrar)
                forwarding.add(call.reference)
        for function, registrar in self._own_registrars():
            registrars.setdefault(function, registrar)
        for _ in range(6):
            grew = False
            for call, callee in self._sites(registrars):
                registrar = self._through(call, callee, registrars[callee])
                made = self._record_registrars(call, callee, registrar)
                if not made:
                    made = self._derived_registrar(call, callee, registrar)
                    made = [made] if made is not None else []
                for function, derived in made:
                    forwarding.add(call.reference)
                    if function not in registrars:
                        registrars[function] = derived
                        grew = True
            if not grew:
                break
        return registrars, forwarding

    def _own_registrars(self):
        """(method, _Registrar) of each method of a module type serving HTTP
        that takes two strings, one an HTTP method wherever a caller writes
        it and the other a path, and handlers."""
        for method in sorted(self.serves_http):
            params = self.params.get(method)
            if params is None:
                continue
            strings = [i for i, k in enumerate(params.kinds) if k == "s"]
            handlers = [i for i, k in enumerate(params.kinds) if k == "h"]
            if len(strings) != 2 or not handlers:
                continue
            calls = [c for c in self._all_calls if method in self._callees(c)]

            def written(call, index, params=params):
                at = self._arguments(call, index, params)
                if len(at) == 1 and at[0] < len(call.texts):
                    return call.texts[at[0]]
                return None

            # The string callers write HTTP methods to, at the calls writing
            # one; the other string is the path, a path wherever written.
            chosen = []
            for verb in strings:
                path = next(j for j in strings if j != verb)
                naming = [
                    c for c in calls if _http_methods(written(c, verb)) is not None
                ]
                if naming and all(
                    t.startswith("/") or not t
                    for c in naming
                    for t in written(c, path) or ()
                ):
                    chosen.append((verb, path))
            if len(chosen) != 1:
                continue
            ((verb, path),) = chosen
            yield (
                method,
                _Registrar(
                    _OWN,
                    ("param", path),
                    ("param", verb),
                    tuple(("param", h) for h in handlers),
                    ("self",),
                ),
            )

    def _base_registrars(self, call, framework):
        made = self._base_registrar(call, framework)
        if made is None:
            return []
        if made[0] != "records":
            return [made]
        _, field, registrar = made
        return self._from_records(
            call,
            field,
            registrar,
            lambda index: [call.refs[index]] if index < len(call.refs) else [],
        )

    def _base_registrar(self, call, framework):
        if call.method in framework.verbs:
            methods, path_at, first = ("fixed", (framework.verbs[call.method],)), 0, 1
        elif call.method in framework.any:
            path_at, _ = framework.any[call.method]
            methods, first = ("fixed", (ANY_METHOD,)), 1
        elif call.method in framework.explicit:
            path_at, first = framework.explicit[call.method]
            methods = None
        else:
            return None
        if path_at >= len(call.refs):
            return None
        if methods is None:
            texts = call.texts[0] if call.texts else None
            listed = _http_methods(texts) if texts else None
            if listed is not None:
                methods = ("fixed", listed)
        place = self._parameter(call.refs[path_at])
        if place is None:
            # A record's field (r.pattern): read where records are made.
            if call.refs[path_at] in self.records:
                return (
                    "records",
                    call.refs[path_at],
                    _Registrar(
                        framework,
                        ("param", path_at),
                        methods or ("param", 0),
                        tuple(("param", i) for i in range(first, len(call.refs))),
                        ("call", call),
                    ),
                )
            return None
        kind, function, index = place
        if methods is None:
            given = self._parameter(call.refs[0], function) if call.refs else None
            if given is not None and given[0] == "param":
                methods = ("param", given[2])
            else:
                return None
        count = len(call.refs)
        handlers = []
        for at in range(first, count):
            given = self._parameter(call.refs[at], function)
            if given is not None and given[0] == "param":
                handlers.append(("param", given[2]))
            else:
                handlers.append(("fn", self._handler(call, at)))
        router = self._parameter(call.operand, function)
        return function, _Registrar(
            framework,
            (kind, index),
            methods,
            tuple(handlers),
            ("param", router[2]) if router and router[0] == "param" else ("call", call),
        )

    def _record_registrars(self, call, callee, registrar):
        """(function, _Registrar) of each function making a record whose
        fields ``call`` (of ``registrar``'s function ``callee``) passes as
        its path, methods and handlers."""
        params = self.params.get(callee)
        if params is None or registrar.path[0] != "param":
            return []
        at = self._arguments(call, registrar.path[1], params)
        if len(at) != 1 or call.refs[at[0]] not in self.records:
            return []
        return self._from_records(
            call,
            call.refs[at[0]],
            registrar,
            lambda index: [call.refs[a] for a in self._arguments(call, index, params)],
        )

    def _from_records(self, call, path_field, registrar, given):
        made = []
        for record in self.records[path_field]:
            function = record.function
            if function not in self.params:
                continue
            path = tuple(_own_part(p) for p in record.fields[path_field])
            methods = registrar.methods
            if methods[0] == "fixed":
                # A router call fixing the method reads only some of the
                # records (if r.method == "GET" { router.Get(...) }).
                if methods[1] != (ANY_METHOD,):
                    continue
            else:
                refs = given(methods[1])
                parts = record.fields.get(refs[0]) if len(refs) == 1 else None
                methods = _record_methods(parts)
                if methods is None:
                    continue
            handlers = []
            for entry in registrar.handlers:
                if entry[0] != "param":
                    handlers.append(entry)
                    continue
                for reference in given(entry[1]):
                    for part in record.fields.get(reference, ()):
                        if part[0] == "p":
                            handlers.append(("param", part[1]))
                        elif part[0] == "fn":
                            handlers.append(("fn", part[1]))
            if not handlers:
                continue
            router = registrar.router
            if router[0] == "param":
                refs = given(router[1])
                router = ("ref", refs[0] if len(refs) == 1 else None)
            elif router[0] == "self":
                router = ("ref", call.operand)
            made.append(
                (
                    function,
                    _Registrar(
                        registrar.framework,
                        ("parts", path),
                        methods,
                        tuple(handlers),
                        router,
                    ),
                )
            )
        return made

    def _derived_registrar(self, call, callee, registrar):
        """The registrar a function calling ``registrar`` with its own
        parameters as the path is, or None."""
        params = self.params.get(callee)
        if params is None:
            return None
        if registrar.path[0] == "parts":
            return self._derived_parts(call, callee, registrar, params)
        kind, index = registrar.path
        at = self._arguments(call, index, params)
        if len(at) != 1:
            return None
        place = self._parameter(call.refs[at[0]])
        if place is None or place[1] == callee:
            return None
        path_kind, function, path_index = place
        if kind == "element" and path_kind != "param":
            return None
        own = self.params.get(function)
        if own is None:
            return None
        if kind == "element":
            # The callee loops over the path parameter: the caller's
            # variadic parameter passed on whole (paths...) loops the same.
            if not (
                call.ellipsis and own.variadic and path_index == len(own.params) - 1
            ):
                return None
            path = ("element", path_index)
        else:
            path = (path_kind, path_index)
        return self._derived_rest(call, registrar, params, function, path)

    def _derived_parts(self, call, callee, registrar, params):
        """A registrar whose path is made of parts, derived for the function
        whose parameters ``call`` passes as the parts that are parameters."""
        function, parts = None, []
        receiver = None
        for part in registrar.path[1]:
            if part[0] == "f":
                parts.append(part)
                continue
            if part[0] != "p":
                parts.append(part)
                continue
            at = self._arguments(call, part[1], params)
            if len(at) != 1:
                return None
            place = self._parameter(call.refs[at[0]])
            if place is not None and place[0] == "param" and place[1] != callee:
                if function is not None and place[1] != function:
                    return None
                function = place[1]
                parts.append(("p", place[2]))
                continue
            texts = call.texts[at[0]] if at[0] < len(call.texts) else None
            if texts and len(texts) == 1:
                parts.append(("s", texts[0]))
            else:
                return None
        if function is None:
            return None
        own = self.params.get(function)
        if own is None:
            return None
        receiver = own.receiver
        # A field of the value the callee is called on is one of the
        # caller's own value when it calls it on its receiver; else what the
        # value's field is known to hold.
        resolved = []
        for part in parts:
            if part[0] == "f" and (receiver is None or call.operand != receiver):
                texts = self._field_texts(call.operand, part[1], site=call)
                part = ("s", next(iter(texts)) if len(texts) == 1 else PLACEHOLDER)
            resolved.append(part)
        return self._derived_rest(
            call, registrar, params, function, ("parts", tuple(resolved))
        )

    def _derived_rest(self, call, registrar, params, function, path):
        methods = registrar.methods
        if methods[0] == "param":
            given = self._arguments(call, methods[1], params)
            if len(given) != 1:
                return None
            texts = call.texts[given[0]] if given[0] < len(call.texts) else None
            mine = self._parameter(call.refs[given[0]], function)
            listed = _http_methods(texts) if texts else None
            if listed is not None:
                methods = ("fixed", listed)
            elif mine is not None and mine[0] == "param":
                methods = ("param", mine[2])
            else:
                return None
        handlers = []
        for entry in registrar.handlers:
            if entry[0] != "param":
                handlers.append(entry)
                continue
            for argument in self._arguments(call, entry[1], params):
                mine = self._parameter(call.refs[argument], function)
                if mine is not None and mine[0] == "param":
                    handlers.append(("param", mine[2]))
                else:
                    handlers.append(("fn", self._handler(call, argument)))
        router = registrar.router
        if router[0] == "param":
            given = self._arguments(call, router[1], params)
            if len(given) != 1:
                return None
            mine = self._parameter(call.refs[given[0]], function)
            if mine is not None and mine[0] == "param":
                router = ("param", mine[2])
            else:
                router = ("ref", call.refs[given[0]])
        elif router[0] == "self":
            router = ("ref", call.operand)
        return function, _Registrar(
            registrar.framework, path, methods, tuple(handlers), router
        )

    def _scoped(self, site, value, field):
        """(group call, parts) of the innermost call around ``site`` (whose
        func literal argument ``site`` is written in) made on ``value`` to a
        method setting ``field`` of its receiver before it calls that func
        parameter (a group setting the prefix while its callback runs), or
        None."""
        around, seen = site.inside if site is not None else None, set()
        while around is not None and around not in seen:
            seen.add(around)
            group = self.calls.get(around)
            if group is None:
                return None
            if group.operand == value:
                for callee in self._callees(group):
                    scoped = self.scoped.get(callee)
                    if scoped is not None and field in scoped[1]:
                        return group, scoped[1][field]
            around = group.inside
        return None

    def _reads(self, function, seen=None):
        """The fields of its receiver ``function`` reads, itself or through
        the methods it calls on its receiver."""
        seen = set() if seen is None else seen
        if function is None or function in seen or len(seen) > 16:
            return set()
        seen.add(function)
        fields, methods = self.field_reads.get(function, ((), ()))
        found = set(fields)
        for method in methods:
            found |= self._reads(method, seen)
        return found

    def _group_settings(self, call):
        """(prefixes or None, middleware) a route call written inside the
        callbacks of group calls on the same router gets from them: the
        fields of the router the groups set while their callbacks run (see
        ``_scoped``) that the called method reads. A string field is the
        prefix when it is the only one; a handler field's functions run
        before the route's handler. None when no group sets one."""
        if call.inside is None or call.operand is None:
            return None
        read = self._reads(call.callee)
        fields = {
            field
            for around in self._around(call)
            for callee in self._callees(around)
            if around.operand == call.operand and callee in self.scoped
            for field in self.scoped[callee][1]
            if field in read
        }
        if not fields:
            return None
        texts, functions = [], set()
        for field in sorted(fields, key=repr):
            group, parts = self._scoped(call, call.operand, field)
            kinds = getattr(self.params.get(group.callee), "kinds", ()) or ()
            if any(
                p[0] == "s" or p[0] == "p" and p[1] < len(kinds) and kinds[p[1]] == "s"
                for p in parts
            ):
                texts.append(field)
            else:
                functions |= self._scoped_functions(call, call.operand, field)
        prefixes = None
        if len(texts) == 1:
            prefixes = self._field_texts(call.operand, texts[0], site=call)
        return prefixes, functions

    def _around(self, call):
        """The calls whose func literal arguments ``call`` is written in,
        innermost first."""
        found, seen = [], set()
        around = call.inside
        while around is not None and around not in seen:
            seen.add(around)
            group = self.calls.get(around)
            if group is None:
                break
            found.append(group)
            around = group.inside
        return found

    def _scoped_functions(self, site, value, field, depth=0):
        """The functions a handler field the groups around ``site`` set
        holds: what each group is given for it, and what the field held
        around the group."""
        scoped = self._scoped(site, value, field) if depth < 8 else None
        if scoped is None:
            return set()
        group, parts = scoped
        params = self.params.get(group.callee)
        found = set()
        for part in parts:
            if part[0] == "fn" and part[1] is not None:
                found.add(part[1])
            elif part[0] == "p" and params is not None:
                for argument in self._arguments(group, part[1], params):
                    function = self._handler(group, argument)
                    if function is not None:
                        found.add(function)
            elif part[0] == "f" and part[1] is not None:
                found |= self._scoped_functions(
                    group, group.operand, part[1], depth + 1
                )
        return found

    def _field_texts(self, value, field, depth=0, site=None):
        """The texts field ``field`` of the value ``value`` holds: what the
        record a function makes sets it to, where the value is the func
        literal's parameter of a call of that function (a group's callback)
        or assigned the call; PLACEHOLDER when not known."""
        if value is None or depth > 8:
            return {PLACEHOLDER}
        scoped = self._scoped(site, value, field)
        if scoped is not None:
            # Set by the group call the route is registered inside, from
            # the group's arguments and what the field held around it.
            group, parts = scoped
            texts = self._parts_texts(
                tuple(_own_part(p) for p in parts),
                group,
                self.params.get(group.callee),
                depth + 1,
            )
            return texts if isinstance(texts, set) else {PLACEHOLDER}
        calls = list(self.callbacks.get(value, ()))
        calls += [c for c in self._all_calls if c.assigned == value]
        found = set()
        for call in calls:
            for callee in self._callees(call):
                params = self.params.get(callee)
                for record in self.records.get(field, ()):
                    if record.function != callee:
                        continue
                    texts = self._parts_texts(
                        tuple(_own_part(p) for p in record.fields[field]),
                        call,
                        params,
                        depth + 1,
                    )
                    if isinstance(texts, set):
                        found |= texts
                    else:
                        found.add(PLACEHOLDER)
        return found or {PLACEHOLDER}

    def _parts_texts(self, parts, call, params, depth=0):
        """The texts a path made of ``parts`` has at ``call``; None when a
        part is a parameter of the function around the call (read where
        that one is called), or the reason it cannot be read."""
        texts = {""}
        for part in parts:
            if part[0] == "s":
                options = {part[1]}
            elif part[0] == "f":
                options = self._field_texts(call.operand, part[1], depth, site=call)
            elif part[0] == "p" and params is not None:
                at = self._arguments(call, part[1], params)
                if len(at) != 1:
                    return None
                found = call.texts[at[0]] if at[0] < len(call.texts) else None
                if not found:
                    if self._parameter(call.refs[at[0]]) is not None:
                        return None
                    return "path_not_literal"
                options = set(found)
            else:
                options = {PLACEHOLDER}
            texts = {t + o for t in texts for o in options}
            if len(texts) > 64:
                return "path_not_literal"
        return {_collapse(t) for t in texts}

    def _held(self, value, field, depth=0):
        """The reference of what field ``field`` of the value ``value``
        holds: the argument the one call making the value (assigned to it
        once) sets the field from, through fields copied from the value it
        is made on (g.With(policy) keeps g's router); None when not
        known."""
        if value is None or field is None or depth > 8:
            return None
        made = self.made.get(value, ())
        if len(made) != 1:
            return None
        call = made[0]
        source = self.built.get(call.callee, {}).get(field)
        if source is None:
            return None
        if source[0] == "field":
            return self._held(call.operand, source[1], depth + 1)
        if source[1] >= len(call.refs):
            return None
        return call.refs[source[1]]

    def _forwarded_route(self, call, callee, registrar):
        """The GoRoute a call of a route-registering function registers, the
        reason it cannot be read, or None when its path is a parameter of
        the function around it (read where that one is called)."""
        params = self.params.get(callee)
        if params is None:
            return None
        kind, index = registrar.path
        if kind == "parts":
            texts = self._parts_texts(index, call, params)
            if not isinstance(texts, set):
                return texts
        else:
            at = self._arguments(call, index, params)
            if not at:
                return None
            texts = set()
            for argument in at:
                found = call.texts[argument] if argument < len(call.texts) else None
                if not found:
                    if self._parameter(call.refs[argument]) is not None:
                        return None
                    if call.refs[argument] in self.records:
                        return None
                    return "path_not_literal"
                texts |= set(found)
            if kind == "param" and len(at) != 1:
                return None
        if registrar.methods[0] == "fixed":
            methods = list(registrar.methods[1])
        else:
            given = self._arguments(call, registrar.methods[1], params)
            found = (
                call.texts[given[0]]
                if len(given) == 1 and given[0] < len(call.texts)
                else None
            )
            listed = _http_methods(found) if found else None
            if listed is None:
                if found and registrar.framework is _OWN:
                    # A text that is no HTTP method: the module's own
                    # method is called for something else.
                    return None
                return "method_not_literal"
            methods = list(listed)
        handlers = []
        for entry in registrar.handlers:
            if entry[0] == "fn":
                handlers.append(entry[1])
            else:
                handlers.extend(
                    self._handler(call, argument)
                    for argument in self._arguments(call, entry[1], params)
                )
        if not handlers:
            return None
        endpoint = len(handlers) - 1 if registrar.framework.handler == -1 else 0
        router = registrar.router
        held = (
            self._held(call.operand, router[1].operand) if router[0] == "call" else None
        )
        if held is not None:
            # The router the value the call is made on holds, where that
            # value was made (agents := g.group(r.Group("/agents"))).
            router = ("ref", held)
        if router[0] == "call":
            # The router the function holds (a field of its receiver): each
            # value of it the module makes may be the one this call's
            # receiver holds, so only one known value says what it is.
            parents = self._parents(router[1], frozenset())
            inherited = self.middleware(router[1].operand)
            if len(parents) != 1:
                parents, inherited = {PLACEHOLDER}, set()
        else:
            if router[0] == "param":
                given = self._arguments(call, router[1], params)
                reference = call.refs[given[0]] if len(given) == 1 else None
            elif router[0] == "self":
                reference = call.operand
            else:
                reference = router[1]
            parents = self.prefixes(reference)
            inherited = {
                (f, file, line)
                for f, file, line in self.middleware(reference)
                if file != call.file or line is None or line < call.line
            }
        grouped = self._group_settings(call)
        if grouped is not None:
            if parents == {PLACEHOLDER} and grouped[0] is not None:
                parents = grouped[0]
            inherited |= {(f, None, None) for f in grouped[1]}
        middleware = {
            f for i, f in enumerate(handlers) if i != endpoint and f is not None
        } | {f for f, _, _ in inherited}
        return GoRoute(
            call.file,
            call.line,
            call.column,
            call.method,
            registrar.framework.name,
            tuple(methods),
            tuple(sorted({_joined(p, t) for p in parents for t in texts})),
            handlers[endpoint],
            None,
            (),
            tuple(sorted(middleware, key=repr)),
        )

    def _route(self, call, framework):
        if framework is _GORILLA and call.method in _GORILLA_ROUTE_HANDLERS:
            return self._gorilla_route_handler(call)
        count = len(call.refs)
        register = (
            framework is _FIBER_V3
            and call.receiver[1] == "Register"
            and call.method in framework.verbs
        )
        if register:
            methods, path_at, first = [framework.verbs[call.method]], None, 0
        elif call.method in framework.verbs:
            methods, path_at, first = [framework.verbs[call.method]], 0, 1
        elif call.method in framework.any:
            path_at, _ = framework.any[call.method]
            methods, first = [ANY_METHOD], 1
        elif call.method in framework.explicit:
            path_at, first = framework.explicit[call.method]
            value = call.values[0] if call.values else None
            if value is not None and value.strings is not None:
                methods = list(value.strings)
            else:
                methods = [self._text(call, 0)]
            if not methods or any(m not in HTTP_METHODS for m in methods):
                return "method_not_literal"
        else:
            return None
        if framework is _GORILLA:
            chained = self._chained_methods(call)
            if isinstance(chained, str):
                return chained
            if chained:
                methods = chained
            count = min(count, 2)
        handlers = list(range(first, count))
        if not handlers:
            return None
        handler_at = handlers[framework.handler]
        if register:
            paths = sorted(self._parents(call, frozenset()))
        else:
            texts = call.texts[path_at] if path_at < len(call.texts) else None
            read = self._read(call, path_at)
            if read is not None:
                texts = (read,)
            if not texts:
                return "path_not_literal"
            parents = self._parents(call, frozenset())
            paths = sorted({_joined(p, t) for p in parents for t in texts})
        middleware = {
            f
            for i in handlers
            if i != handler_at
            for f in [self._handler(call, i)]
            if f is not None
        } | {
            f
            for f, file, line in self.middleware(call.operand)
            if file != call.file or line < call.line
        }
        return GoRoute(
            call.file,
            call.line,
            call.column,
            call.method,
            framework.name,
            tuple(methods),
            tuple(paths),
            self._handler(call, handler_at),
            self._literal(call, handler_at),
            (
                tuple(
                    (
                        self._handler(call, i),
                        self._literal(call, i),
                        i < len(call.refs)
                        and call.refs[i] is not None
                        and call.refs[i][0] == "c",
                    )
                    for i in handlers
                )
                if framework in (_FIBER_V2, _FIBER_V3) and len(handlers) > 1
                else ()
            ),
            tuple(sorted(middleware, key=repr)),
        )

    def _gorilla_route_handler(self, call):
        """A gorilla/mux route made by ``Path(path)`` or ``PathPrefix(prefix)``
        and given its handler by ``Handler``/``HandlerFunc`` on the Route it
        returns (``r.PathPrefix("/files").Handler(h).Methods("GET")``). A
        Path route matches its path; a PathPrefix route every path under its
        prefix (gorilla/mux documents PathPrefix as a prefix match), written
        as a trailing rest segment. The methods are a chained Methods(...)
        call's, any method without one."""
        operand, before = call.operand, []
        while True:
            made = (
                self.calls.get(operand)
                if operand is not None and operand[0] == "c"
                else None
            )
            if made is None or self._framework(made) is not _GORILLA:
                return None
            if made.method in ("Path", "PathPrefix"):
                break
            if made.method not in _GORILLA.same or made.method == "Subrouter":
                return None
            # Route settings written before the handler
            # (``PathPrefix(p).Methods("GET").Handler(h)``).
            if made.method == "Methods":
                for index in range(len(made.texts)):
                    method = self._text(made, index).upper()
                    if method not in HTTP_METHODS:
                        return "method_not_literal"
                    before.append(method)
            operand = made.operand
        if not call.refs:
            return None
        texts = made.texts[0] if made.texts else None
        if not texts and self._read(made, 0) is None:
            return "path_not_literal"
        methods = self._chained_methods(call)
        if isinstance(methods, str):
            return methods
        methods = sorted(set(methods) | set(before))
        paths = self.prefixes(operand)
        if made.method == "PathPrefix":
            paths = {_joined(p, "{*rest}") for p in paths}
        middleware = {
            f
            for f, file, line in self.middleware(made.operand)
            if file != call.file or line < call.line
        }
        return GoRoute(
            call.file,
            call.line,
            call.column,
            call.method,
            _GORILLA.name,
            tuple(methods or [ANY_METHOD]),
            tuple(sorted(paths)),
            self._handler(call, 0),
            self._literal(call, 0),
            (),
            tuple(sorted(middleware, key=repr)),
        )

    def _chained_methods(self, call, seen=frozenset()):
        """The methods a Methods(...) call on the Route a gorilla/mux
        Handle/HandleFunc call returns names, through calls returning the
        same Route (Name, Schemes); [] without one, or the reason the
        methods cannot be read."""
        if call.reference is None or call.reference in seen:
            return []
        seen = seen | {call.reference}
        found = []
        for chained in self.chained.get(call.reference, ()):
            if self._framework(chained) is not _GORILLA:
                continue
            if chained.method == "Methods":
                for index in range(len(chained.texts)):
                    method = self._text(chained, index).upper()
                    if method not in HTTP_METHODS:
                        return "method_not_literal"
                    found.append(method)
            elif chained.method in _GORILLA.same:
                found += self._chained_methods(chained, seen)
        return sorted(set(found))

    def _handler(self, call, index):
        """The function the handler argument names or calls; for a call
        that names no function of the module but is given exactly one as a
        value (auth(patchChannel), a wrapper adding checks around it), that
        one."""
        for found in (call.functions, call.wrapped):
            if index < len(found) and found[index] is not None:
                return found[index]
        return None

    @staticmethod
    def _literal(call, index):
        parameters = call.literal_parameters
        return parameters[index] if index < len(parameters) else None
