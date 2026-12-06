"""Go HTTP routes from the Go type checker's facts (``go_facts``).

A route is a method call whose receiver go/types types as a router of gin,
Echo, chi, Fiber or httprouter, so the router is known by its type, not by the name the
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

from dataclasses import dataclass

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

# gorilla/mux: Handle/HandleFunc(path, handler) return a Route, whose
# Methods(...) call names the methods (any method without one);
# PathPrefix/Path(prefix).Subrouter() is a router under the prefix.
_GORILLA = _Framework(
    "gorilla-mux",
    {},
    {"Handle": (0, 1), "HandleFunc": (0, 1)},
    {},
    0,
    frozenset({"PathPrefix", "Path"}),
    frozenset({"Subrouter", "Methods", "Name", "Schemes", "Host", "Headers"}),
    types=frozenset({"Router", "Route"}),
)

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


def _joined(prefix, path):
    if not path:
        return prefix
    if path.startswith(PLACEHOLDER) and not prefix.strip(PLACEHOLDER + "/"):
        # An unknown prefix before a path that starts unknown: one unknown
        # base (a router not followed, under baseURL + "/items").
        return path
    return prefix.rstrip("/") + "/" + path.lstrip("/") if prefix else path


class GoRouters:
    """The routes of every router call in ``facts`` (a GoFacts)."""

    def __init__(self, facts):
        self.calls = {c.reference: c for c in facts.calls if c.reference is not None}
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
                own = self._text(mount, 0)
                found |= {_joined(p, own) for p in self._parents(mount, seen)}
            return found
        return self.prefixes(call.operand, seen)

    def prefixes(self, ref, seen=frozenset()):
        """The prefixes of the router ``ref`` holds; PLACEHOLDER for one
        that is not followed."""
        if ref is None or ref in seen or len(seen) > 24:
            return {PLACEHOLDER}
        seen = seen | {ref}
        if ref[0] == "c":
            if ref in self.constructed:
                return {""}
            call = self.calls.get(ref)
            if call is None:
                return {PLACEHOLDER}
            return self._made(call, seen)
        found = set()
        for kind, call in self.assigned.get(ref, ()):
            found |= {""} if kind == "new" else self._made(call, seen)
        for call, index in self.scopes.get(ref, ()):
            framework = self._framework(call)
            parents = self._parents(call, seen)
            if call.method in framework.scoped:
                own = self._text(call, 0)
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
            own = self._text(call, 0)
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

    def routes(self):
        """GoRoute of each route call; with the reason for each router call
        that registers a route the reader cannot read: (routes, unread)."""
        found, unread = [], []
        for call in self.calls.values():
            framework = self._framework(call)
            if framework is None:
                continue
            route = self._route(call, framework)
            if route is None:
                continue
            if isinstance(route, str):
                unread.append((call.file, call.line, route))
                continue
            found.append(route)
        return found, unread

    def _route(self, call, framework):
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
