"""HTTP route templates, request templates and the rule that matches them.

A route is what a server declares (``GET /accounts/{name}``); a request is what
a client writes (``"http://account-service/accounts/" + name``). Both become
segment lists. Matching is structural and declared below, never scored: a
request links to a route only when exactly one route is the most specific
compatible match.
"""

from dataclasses import dataclass
import re

try:  # Python 3.11+
    import re._parser as _sre_parse
    import re._constants as _sre_constants
except ImportError:  # pragma: no cover
    import sre_constants as _sre_constants
    import sre_parse as _sre_parse

HTTP_METHODS = ("GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS")
ANY_METHOD = "*"
# A value the source does not fix (a variable, a call, a URI template
# variable); it stands for text inside one path segment.
PLACEHOLDER = "\x00"

_SCHEME = re.compile(r"(?i)^(?:https?|wss?)://")
_ROUTE_VARIABLE = re.compile(r"\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}")


@dataclass(frozen=True)
class Segment:
    """One path segment.

    ``kind`` is ``literal`` (exact text), ``variable`` (a whole-segment route
    variable such as ``{id}``), ``pattern`` (text with variables or a single
    ``*`` inside, compiled to ``regex``) or ``rest`` (Spring's ``**`` or a
    ``{*name}`` capture: zero or more segments).
    """

    kind: str
    text: str
    regex: str | None = None


def _route_segment(text: str) -> Segment:
    if text == "**" or re.fullmatch(r"\{\*[^{}]*\}|\{[^{}]*\.\.\.\}", text):
        return Segment("rest", "**")
    if text == "*" or _ROUTE_VARIABLE.fullmatch(text):
        return Segment("variable", "{}")
    if "*" in text or "{" in text:
        parts, last = [], 0
        for match in _ROUTE_VARIABLE.finditer(text):
            parts.append(re.escape(text[last : match.start()]))
            parts.append(".+")
            last = match.end()
        parts.append(re.escape(text[last:]))
        regex = "".join(parts).replace(r"\*", ".*")
        display = _ROUTE_VARIABLE.sub("{}", text)
        return Segment("pattern", display, regex)
    return Segment("literal", text)


def _split(path: str) -> list[str]:
    return [part for part in path.split("/") if part]


def join_paths(*parts: str) -> str:
    """Join declared path fragments with single slashes, as Spring does."""
    segments = [s for part in parts for s in _split(part)]
    return "/" + "/".join(segments)


def route_template(path: str) -> tuple[Segment, ...]:
    """A server-declared path; trailing and repeated slashes are ignored."""
    return tuple(_route_segment(s) for s in _split(path))


def display_route(segments) -> str:
    return "/" + "/".join(s.text for s in segments)


@dataclass(frozen=True)
class RequestTarget:
    """What a client URL fixes: the literal host, if any, and its path."""

    host: str | None
    segments: tuple[str, ...]  # PLACEHOLDER marks text the source does not fix
    reason: str | None = None  # why no path could be read
    port: int | None = None  # the literal port after a literal host

    @property
    def display(self) -> str:
        if self.reason:
            return ""
        return "/" + "/".join(s.replace(PLACEHOLDER, "{?}") for s in self.segments)


def request_target(url: str) -> RequestTarget:
    """Read a client URL in which PLACEHOLDER marks unknown text.

    ``scheme://host[:port]/path`` keeps the literal host (lowercased) and
    its literal port. A URL that starts with unknown text (a base URL variable) keeps
    only the path that follows it, which must start with ``/``, a port
    (``:8080/`` or an unknown port), an authority (``://host/``) or a
    path segment written relative to the base (``base + "users/" + id``,
    whose base ends with ``/``); the unknown base is assumed to add no path
    segments. Query strings and fragments are dropped, as are URI
    template variables (``{name}``), which become unknown text.
    """
    url = re.sub(r"\{[^{}/]*\}", PLACEHOLDER, url)
    url = re.split(r"[?#]", url, maxsplit=1)[0]
    host = port = None
    match = _SCHEME.match(url)
    if match:
        rest = url[match.end() :]
        authority, slash, path = rest.partition("/")
        if not authority:
            return RequestTarget(None, (), "no_host")
        name, _, written_port = authority.split("@")[-1].partition(":")
        port = int(written_port) if written_port.isdigit() else None
        if PLACEHOLDER not in name:
            host = name.lower()
        # A host that is not literal ("http://" + host + "/path") leaves the
        # path literal; the host stays unknown. A literal host with no path
        # is the root path; unknown text after the host may hold a path.
        if not slash and PLACEHOLDER in authority:
            return RequestTarget(None, (), "no_literal_path")
        url = (slash + path) or "/"
    elif url.startswith(PLACEHOLDER):
        # Only the rest of an authority may follow the unknown base:
        # host + ":" + port + "/a" or scheme + "://" + host + "/a".
        rest = url.lstrip(PLACEHOLDER)
        separated = re.fullmatch(
            f"(?:://[^/]*|:[0-9{PLACEHOLDER}]*)?(/.*)?",
            rest,
            re.DOTALL,
        )
        if separated:
            url = separated.group(1) or ""
        elif re.match(r"[A-Za-z0-9_]", rest):
            # A relative path after the base (base + "users/" + id): the
            # base ends where its own path does, so the path starts here.
            url = "/" + rest
        else:
            return RequestTarget(None, (), "base_not_separated")
    if not url.startswith("/"):
        return RequestTarget(None, (), "no_literal_path")
    # Adjacent unknown parts are one unknown text.
    segments = tuple(
        re.sub(f"{PLACEHOLDER}+", PLACEHOLDER, part) for part in _split(url)
    )
    # A path with no literal text ("/" + path) fixes nothing to match.
    if segments and all(s == PLACEHOLDER for s in segments):
        return RequestTarget(None, (), "no_literal_path")
    return RequestTarget(host, segments, port=port if host else None)


def _segment_rank(request: str, route: Segment, last: bool = False) -> int | None:
    """How well one request segment fits one route segment; None if not.

    3: equal literal text. 2: unknown request text against a route variable.
    1: literal request text against a route variable or pattern, or unknown
    text that a route literal or pattern could hold.

    Unknown text closing the last segment right after literal text
    (``/thread`` + a built query string) may be empty: the literal before
    it equal to the route literal ranks 3.
    """
    unknown = PLACEHOLDER in request
    if route.kind == "literal":
        if not unknown:
            return 3 if request == route.text else None
        if (
            last
            and request.endswith(PLACEHOLDER)
            and request.count(PLACEHOLDER) == 1
            and request[:-1] == route.text
        ):
            return 3
        pattern = "".join(
            ".+" if part == PLACEHOLDER else re.escape(part)
            for part in re.split(f"({PLACEHOLDER})", request)
            if part
        )
        return 1 if re.fullmatch(pattern, route.text) else None
    if route.kind == "variable":
        return 2 if request == PLACEHOLDER else 1
    if route.kind == "pattern":
        if unknown:
            return 1
        return 1 if re.fullmatch(route.regex, request) else None
    raise ValueError("rest segments are matched by match_rank")


def match_rank(request: tuple[str, ...], route: tuple[Segment, ...]):
    """Per-segment ranks of a compatible match, or None.

    A ``rest`` segment matches any remaining segments and ranks 0 for each.

    A match that guesses both ways is none: unknown request text standing
    for a route literal while literal request text stands for a route
    variable (``/{x}/import/github`` against ``/files/{id}/{name}``). Each
    guess alone is common (``/users/me`` for ``/users/{id}``, a folded
    ``/${kind}/list`` for ``/issues/list``); together they only show that
    the two paths have the same length.
    """
    ranks = []
    guessed_literal = guessed_value = False
    for index, segment in enumerate(route):
        if segment.kind == "rest":
            # Only a trailing rest segment is supported; others never match.
            if index != len(route) - 1:
                return None
            ranks.extend(0 for _ in request[index:])
            guessed_value = guessed_value or any(
                PLACEHOLDER not in part for part in request[index:]
            )
            break
        if index >= len(request):
            return None
        rank = _segment_rank(request[index], segment, last=index == len(request) - 1)
        if rank is None:
            return None
        if rank == 1 and segment.kind == "literal":
            guessed_literal = True
        elif segment.kind == "variable" and PLACEHOLDER not in request[index]:
            guessed_value = True
        ranks.append(rank)
    else:
        if len(request) != len(route):
            return None
    return None if guessed_literal and guessed_value else tuple(ranks)


def method_compatible(request_method: str | None, route_methods) -> bool:
    if request_method is None or ANY_METHOD in route_methods:
        return True
    return request_method in route_methods


def best_routes(request_method, request_segments, routes):
    """The routes tied for the most specific compatible match.

    ``routes`` are (key, methods, segments), or (key, methods, segments,
    case_insensitive) where a true flag compares the request's segments
    lowercased (the route's literals are then lowercase). The ranks are
    compared segment by
    segment from the left, so a literal at the first differing segment beats
    a variable, as in Spring's own route ordering; an exact method beats a
    route that accepts any method. Returns the tied keys, sorted.
    """
    scored = []
    lowered = tuple(s.lower() for s in request_segments)
    for key, methods, segments, *folded in routes:
        if not method_compatible(request_method, methods):
            continue
        rank = match_rank(
            lowered if folded and folded[0] else request_segments, segments
        )
        if rank is None:
            continue
        exact_method = int(request_method is not None and request_method in methods)
        scored.append(((rank, exact_method), key))
    if not scored:
        return ()
    best = max(score for score, _ in scored)
    return tuple(sorted(key for score, key in scored if score == best))


def regex_path(pattern):
    """The path a Python regular expression for a URL matches, with
    ``{var}`` for each group, or None for a construct that is not one fixed
    path. Anchors are dropped and an optional part is left out, the
    shortest form (as Django's ``regex_helper.normalize`` and Tornado read
    their patterns)."""
    try:
        parsed = _sre_parse.parse(pattern)
    except Exception:
        return None
    return _walk_regex(parsed)


def _walk_regex(parsed):
    out = []
    for op, value in parsed:
        if op is _sre_constants.LITERAL:
            out.append(chr(value))
        elif op is _sre_constants.AT:
            continue
        elif op is _sre_constants.SUBPATTERN:
            group = value[0]
            if group is None:
                inner = _walk_regex(value[-1])
                if inner is None:
                    return None
                out.append(inner)
            else:
                out.append("{var}")
        elif op in (_sre_constants.MAX_REPEAT, _sre_constants.MIN_REPEAT):
            low, _high, inner = value
            if low == 0:
                continue  # optional: the shortest form leaves it out
            if low == 1 and _high == 1:
                walked = _walk_regex(inner)
                if walked is None:
                    return None
                out.append(walked)
            else:
                return None
        else:
            return None
    return "".join(out)
