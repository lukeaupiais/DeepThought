"""Contract facts as written in source; matching them is a separate step."""

from dataclasses import dataclass


class CallSite(str):
    """A call ("file:line") that gives a value folded through the
    parameters of the functions around a site, and ``through``: the calls
    ("file:line") between it and the site, outermost first. It compares,
    hashes and serializes as the plain "file:line"."""

    def __new__(cls, site, through=()):
        made = super().__new__(cls, site)
        made.through = tuple(through)
        return made

    def __reduce__(self):
        return (CallSite, (str(self), self.through))


@dataclass(frozen=True)
class HttpRoute:
    """A route a server declares, such as a Spring ``@GetMapping``.

    ``path`` is the declared path joined with its type-level prefix;
    ``methods`` are HTTP methods or ``("*",)`` for any. ``handler_id`` is the
    declaration that handles it. ``service`` is the logical service name the
    file's build module declares (Spring's ``spring.application.name``), if
    exactly one. ``handler_id`` is None when the handler is not a declaration
    of the file (a closure, or a name that is not unique), and the route is
    then anchored to its file. ``base_unknown`` marks a path declared after
    unknown text (Go's ``baseUrl + "/cart"``); it is matched as if that base
    added no segments, else, when the base is written text
    (``base_written``) and nothing matches the whole request path, as if it
    were the request's leading literal segments.
    """

    id: str
    file: str
    line: int
    column: int
    handler_id: str | None
    methods: tuple[str, ...]
    path: str
    framework: str
    service: str | None = None
    base_unknown: bool = False
    # The unknown base is text written before the path (a variable, or a
    # prefix read from settings), not a route builder the reader could not
    # follow, which may add nothing.
    base_written: bool = False
    # "file:line" of the specification operation that declares the route.
    declared_in: str | None = None
    # Literal path segments match without regard to case (ASP.NET Core).
    case_insensitive: bool = False
    # "package.Service/Method" of the rpc a route transcodes to (an rpc's
    # google.api.http option): the GrpcMethod handles it.
    rpc: str | None = None
    # (direction, start byte, end byte, body key) of the types written for the
    # request body ("request") and the response ("response") on the
    # handler, which the TypeScript compiler resolves (CARRIES).
    payloads: tuple = ()
    # Python: the decorator's receiver is a router another module defines,
    # found through the SCIP index rather than a binding in the file.
    receiver_indexed: bool = False
    # How the receiver was found when not by the index: "access-path" for a
    # call Jelly's access-path patterns match (an app or router passed in).
    found_by: str | None = None
    # Declarations run before the handler as middleware (Express's
    # router.use and the route's own middleware arguments).
    middleware: tuple[str, ...] = ()
    # (line, UTF-8 byte column, name, start byte, end byte) of the handler
    # and of middleware
    # written as names the file does not declare (imported controllers
    # and checks), for the SCIP index to resolve to their declarations.
    handler_written: tuple | None = None
    # The file the handler is defined in, when it is another file than the
    # route's and the name is no parsed declaration (``const create =
    # wrap(async (req, res) => ...)``): HANDLES then comes from that file.
    handler_file: str | None = None
    # The name the route is registered under (FastAPI's ``name=``, Django's
    # ``path(..., name=)`` with its ``app_name`` namespace), which a URL
    # builder (``reverse``, ``url_path_for``) turns back into its path.
    registered_name: str | None = None
    # A route an installed framework plugin declares, served through the
    # repository's mount of it (``include("package.urls")``): the package's
    # top-level name and "file:line" of the declaration in its source. The
    # route is anchored at the mount, not at a handler of the repository.
    package: str | None = None
    package_file: str | None = None
    middleware_written: tuple = ()
    # The last line of the registration call, when the route is registered
    # by a call whose arguments may hold the handler as a function literal
    # (``router.get(path, check, (req, res) => ...)`` over several lines).
    end_line: int | None = None


@dataclass(frozen=True)
class HttpRequest:
    """A client request whose method and URL the source fixes, as written.

    ``url`` keeps unknown text as ``PLACEHOLDER``. ``target_service`` is a
    service name the client names explicitly (a Feign client's name); the
    URL's literal host is read when matching. ``method`` is None when the
    source does not fix it. ``caller_id`` is the innermost enclosing
    declaration, None at file level. A URL chosen in ``if``/``else``
    branches gives one request per branch, each counting ``alternatives``.
    """

    id: str
    file: str
    line: int
    column: int
    caller_id: str | None
    method: str | None
    url: str
    client: str
    target_service: str | None = None
    # How many URLs the call site may request; each is one request.
    alternatives: int = 1
    # "file:line" of the spec operation a generated client method sends.
    declared_in: str | None = None
    # The calls ("file:line") whose arguments, given to the parameters of
    # the function around the site, give this URL and method.
    argument_from: tuple = ()
    # The command line and deployments ("file" or "file:unit") that give a
    # host to a request written without one (Locust's --host).
    host_from: tuple = ()
    # Sent from a test source file.
    test_source: bool = False
    # (variable, file, example) of the environment values the URL holds:
    # the dotenv file or deployment ("file:unit") setting each; example when
    # only a file documenting the variables (``.env.example``) sets it.
    environment_from: tuple = ()


@dataclass(frozen=True)
class Unread:
    """A route or request the extractor saw but could not read, and why."""

    file: str
    line: int
    kind: str  # route | request
    reason: str
