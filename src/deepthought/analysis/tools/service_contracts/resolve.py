"""Link client requests to the routes servers declare, by declared rules.

Every link is ``pattern_matched``: it rests on the request's method and path
fitting a route template, and on service names, never on a traced value. A
request that no rule ties to exactly one route stays unresolved or ambiguous,
with a reason, and produces no link.
"""

from collections import Counter
from dataclasses import dataclass, replace
import re

from .routes.gateways import forward
from .routes.http import (
    PLACEHOLDER,
    best_routes,
    match_rank,
    request_target,
    route_template,
)
from .environment.listeners import LOOPBACK, under

HTTP_SERVICE_PATH = "service-contracts.http-service-path"
HTTP_PATH = "service-contracts.http-path"
HTTP_GATEWAY = "service-contracts.http-gateway"
HTTP_STATIC_ORIGIN = "service-contracts.http-static-origin"
HTTP_LOCAL_PORT = "service-contracts.http-local-port"
HTTP_UNKNOWN_BASE = "service-contracts.http-path-unknown-base"
HTTP_REQUEST_BASE = "service-contracts.http-path-request-base"


@dataclass(frozen=True)
class RequestResolution:
    request_id: str
    status: str  # linked | ambiguous | unresolved
    route_id: str | None = None
    rule_id: str | None = None
    reason: str | None = None
    candidates: tuple[str, ...] = ()
    path: str = ""  # the request path as read, unknown text shown as {?}
    target_service: str | None = None
    gateway: str | None = None  # "file:line" of the gateway route followed


def resolve_requests(
    routes,
    requests,
    gateways=(),
    hosts=None,
    project=None,
    ports=None,
    served=None,
    handlers=None,
    origins=None,
):
    """One resolution per request, in request order.

    The target service is the request's explicit service name (a Feign
    client's), else its URL's literal host, or the service that ``hosts``
    ({host name: service}) gives for it. If it equals the name of a
    service that declares routes, only that service's routes are candidates
    (rule ``http-service-path``). Otherwise every route is a candidate (rule
    ``http-path``). The most specific compatible route wins (see
    ``http.best_routes``); a tie is ambiguous.

    A request whose literal host is a public DNS name (dotted, not an IP
    address or a cluster-internal name) that no service or ``hosts`` entry
    names is sent outside the repository: it stays unresolved with reason
    ``external_host``.

    A request with no literal host that names no known service, whose path
    starts with the literal prefix of a gateway route, is forwarded: the
    longest prefix wins, its replacement takes its place, and the route's
    target narrows the candidates as a host would (rule ``http-gateway``).
    Prefixes tied in length with different forwards are ambiguous.

    A request whose URL starts with unknown text (a base URL variable) is
    sent to a host configured elsewhere, so under ``http-path`` the routes
    of its own project (``project``: file -> project directory) are not
    candidates. A file whose project is not known (``project`` gives
    None) excludes nothing, nor does a test's request, since tests
    usually call their own project's service. A test's request with no
    host or a loopback one, in a project that declares routes, has only
    that project's routes as candidates: it calls the service under test
    (often in process, through a router the test builds), not another
    service that happens to serve the same path. A test in a project with
    no routes of its own (an end-to-end suite) keeps every route.
    Under ``http-path`` a route with no literal segment of its own
    (``/{token}``, ``/``) is no candidate: it fits any path, so the path
    alone cannot tell its server from another.

    A route declared under an unknown base written as text
    (``base_written``, such as a FastAPI prefix read from settings, or Go's
    ``baseUrl + "/cart"``) stores only the path after that base. A route
    builder the reader could not follow (an ASP.NET ``app`` parameter) may
    add nothing, so its routes do not take part. When no candidate matches the request's whole path, such a route
    matches the request's path after one or more leading literal segments,
    which stand for the unknown base (rule ``http-path-unknown-base``). Only
    a route with a literal segment of its own takes part (``/{id}`` would fit
    any path). The fewest skipped segments that fit any route win, and the
    request links only when exactly one route fits with that many. A
    request with a literal host names its server, so it does not take part:
    only a relative path, or one under an unknown base of its own, does.

    The other way round, a request under an unknown base of its own
    (``baseUrl + "/version"``) that still fits no route matches a route's
    path after one or more of the route's leading literal segments, which
    stand for the path that base adds (rule ``http-path-request-base``;
    ``_below_request_base``). That base may name any server, the request's
    own program or an outside API among them, so only the routes of another
    known project of the repository take part (none for a request naming a
    service the repository does not serve), and the request links only when
    one route fits.

    A request under an unknown base of its own that fits a route under an
    unknown base matches on its path alone. In the route's own project the
    request reaches its own server and links. From anywhere else nothing
    ties the two bases to one server: the link needs two segments of
    literal text in the request's path (``bases_unknown`` otherwise), and
    it is undone where the request's send site sends more requests to
    paths no route serves than to served ones (``site_unserved``): a helper
    aimed at an outside API meets one of these routes only by chance.
    Skipping a relative request's leading segments as an unknown base is
    not done when its whole path also ends a route under a known base,
    since that reads the text the skip would drop.

    A request with no host (a path such as ``/api/items``) sent from a page
    a server serves as a static file (``origins``: file -> the project of
    that server, ``static_folders``) goes to the origin the page came from:
    only that server's routes are candidates, and only the gateway routes
    its own project declares forward it (rule ``http-static-origin``).
    """
    templates = [
        (
            r.id,
            r.methods,
            route_template(r.path.lower() if r.case_insensitive else r.path),
            r.service,
            r.case_insensitive,
        )
        for r in routes
    ]
    unknown_base = {r.id for r in routes if r.base_unknown and r.base_written}
    services = {r.service for r in routes if r.service}
    route_files = {r.id: r.file for r in routes}
    by_id = {r.id: r for r in routes}
    resolutions = []
    guessed = {}
    for request in requests:
        target = request_target(request.url)
        if target.reason:
            resolutions.append(
                RequestResolution(request.id, "unresolved", reason=target.reason)
            )
            continue
        service = request.target_service or (hosts or {}).get(target.host, target.host)
        if (
            _external(target.host)
            and service == target.host
            and service not in services
        ):
            # A public DNS name nothing in the repository deploys or names:
            # an outside API (api.linkedin.com), not one of these routes.
            resolutions.append(
                RequestResolution(
                    request.id,
                    "unresolved",
                    reason="external_host",
                    target_service=target.host,
                )
            )
            continue
        segments, gateway, forwarded = target.segments, None, False
        origin = (
            origins(request.file)
            if origins is not None
            and project is not None
            and target.host is None
            and request.target_service is None
            and request.url.startswith("/")
            else None
        )
        # The port a gateway forwards to on its own machine.
        gateway_port = None
        if service not in services and target.host is None:
            matches = forward(
                gateways
                if origin is None
                else [g for g in gateways if project(g.file) == origin],
                target.segments,
                request.method,
            )
            if len({(m.replacement, m.target) for m in matches}) > 1:
                resolutions.append(
                    RequestResolution(
                        request.id,
                        "ambiguous",
                        reason="several_gateways",
                        path=target.display,
                    )
                )
                continue
            if matches:
                route = min(matches, key=lambda m: (m.file, m.line))
                segments = route.replacement + target.segments[len(route.prefix) :]
                gateway, forwarded = f"{route.file}:{route.line}", True
                service = route.target
                if route.target in LOOPBACK:
                    gateway_port = route.port
        if service in services:
            candidates = [t[:3] + t[4:] for t in templates if t[3] == service]
            rule, none_reason = HTTP_SERVICE_PATH, "no_route_in_service"
        else:
            candidates = [t[:3] + t[4:] for t in templates]
            if (
                project is not None
                and not forwarded
                and not getattr(request, "test_source", False)
                and request.url.startswith(PLACEHOLDER)
            ):
                own = project(request.file)
                if own is not None:
                    candidates = [
                        c for c in candidates if project(route_files[c[0]]) != own
                    ]
            if (
                project is not None
                and not forwarded
                and getattr(request, "test_source", False)
                and (target.host is None or target.host in LOOPBACK)
            ):
                own = project(request.file)
                served_here = [
                    c
                    for c in candidates
                    if own is not None and project(route_files[c[0]]) == own
                ]
                if served_here:
                    candidates = served_here
            rule, none_reason = HTTP_PATH, "no_route"
            if origin is not None and not forwarded:
                # The page's own server: the origin it was loaded from.
                candidates = [
                    c for c in candidates if project(route_files[c[0]]) == origin
                ]
                rule, none_reason = HTTP_STATIC_ORIGIN, "no_route_on_origin"
            programs = (ports or {}).get(gateway_port if forwarded else target.port)
            if programs and (
                (target.host in LOOPBACK and not forwarded) or gateway_port is not None
            ):
                candidates = [
                    c
                    for c in candidates
                    if any(
                        under(file, program)
                        for file in (served or {}).get(c[0], (route_files[c[0]],))
                        for program in programs
                    )
                ]
                rule, none_reason = HTTP_LOCAL_PORT, "no_route_on_port"
            service = None
        if forwarded:
            rule = HTTP_GATEWAY
        if rule in (HTTP_PATH, HTTP_STATIC_ORIGIN):
            # Nothing names the server, so the path alone picks the route: a
            # route with no literal segment of its own (``/{token}``, ``/``)
            # fits any path and tells no server apart.
            candidates = [c for c in candidates if _literal(c[2])]
        best = best_routes(request.method, segments, candidates)
        if not best and not forwarded and target.host is None:
            best = _under_unknown_base(
                request.method,
                segments,
                [c for c in candidates if c[0] in unknown_base and _literal(c[2])],
            )
            if best and _below_request_base(
                request.method,
                segments,
                [c for c in candidates if c[0] not in unknown_base and _literal(c[2])],
            ):
                # The whole path also ends a route under a known base
                # (``/mcp/info`` ends ``/api/v2/mcp/info``): taking its
                # first segments as the unknown base drops text that
                # route reads. Neither reading is sure.
                best = ()
            if best:
                rule = HTTP_UNKNOWN_BASE
        own = (
            project(request.file)
            if project is not None
            and not best
            and not forwarded
            and target.host is None
            and request.url.startswith(PLACEHOLDER)
            and (request.target_service is None or request.target_service in services)
            else None
        )
        if own is not None:
            # A base the source does not fix may name any server, the
            # request's own program or an outside API among them: only the
            # routes of another project of the repository take part, and a
            # request naming a service nothing here serves takes none.
            best = _below_request_base(
                request.method,
                segments,
                [
                    c
                    for c in candidates
                    if _literal(c[2]) and project(route_files[c[0]]) not in (None, own)
                ],
            )
            if best:
                rule = HTTP_REQUEST_BASE
        shown = "/" + "/".join(s.replace(PLACEHOLDER, "{?}") for s in segments)
        common = {
            "path": shown,
            "target_service": service,
            "gateway": gateway,
        }
        best = _one_handler(best, by_id, handlers)
        if (
            len(best) == 1
            and rule in (HTTP_PATH, HTTP_UNKNOWN_BASE)
            and target.host is None
            and request.url.startswith(PLACEHOLDER)
            and by_id[best[0]].base_unknown
            and not _same_project(project, request.file, route_files[best[0]])
        ):
            # Neither side fixes its base: only the paths agree.
            guessed[request.id] = (request.file, request.line)
            if sum(PLACEHOLDER not in s for s in segments) < 2:
                resolutions.append(
                    RequestResolution(
                        request.id, "unresolved", reason="bases_unknown", **common
                    )
                )
                continue
        if len(best) == 1:
            resolutions.append(
                RequestResolution(request.id, "linked", best[0], rule, **common)
            )
        elif best:
            resolutions.append(
                RequestResolution(
                    request.id,
                    "ambiguous",
                    reason="several_routes",
                    candidates=best,
                    **common,
                )
            )
        else:
            resolutions.append(
                RequestResolution(
                    request.id, "unresolved", reason=none_reason, **common
                )
            )
    return _settled_alternatives(
        requests,
        _through_gateways(
            _served_sites(
                _settled_alternatives(requests, resolutions), requests, guessed
            ),
            routes,
            requests,
            gateways,
            dict(
                hosts=hosts,
                project=project,
                ports=ports,
                served=served,
                handlers=handlers,
                origins=origins,
            ),
        ),
    )


def _settled_alternatives(requests, resolutions):
    """The resolutions with each unresolved request whose site gives another
    text that links (``HttpRequest.alternatives``: the texts the same calls
    give it) marked ``alternative_linked``: one call that may send one of
    several texts (a helper adding a base only to a path lacking it, a host
    only where one is configured) sends the one a route serves, and the
    texts no route serves are not requests of their own."""
    group = {
        r.id: (r.file, r.line, r.column, tuple(r.argument_from))
        for r in requests
        if r.alternatives > 1
    }
    linked = {
        group[r.request_id]
        for r in resolutions
        if r.status == "linked" and r.request_id in group
    }
    if not linked:
        return resolutions
    return [
        replace(r, reason="alternative_linked")
        if r.status == "unresolved" and group.get(r.request_id) in linked
        else r
        for r in resolutions
    ]


_ORIGIN = re.compile(r"(?i)^[a-z][a-z0-9+.-]*://[^/?#]*")


def _through_gateways(resolutions, routes, requests, gateways, options):
    """A request to a loopback host (a browser or script calling the
    gateway on its published port) that no route serves at its path is
    resolved again as the path alone, which a gateway route of the
    repository forwards: the request reaches the gateway, not a server
    that serves the path itself. So is a request to a named service none of
    whose routes serves the path, where a gateway route forwarding it is in
    the same project as that service's routes (the gateway's own
    service)."""
    if not gateways:
        return resolutions
    project = options.get("project")
    # {service: the projects its routes are in}
    projects_of = {}
    if project is not None:
        for route in routes:
            if route.service is not None:
                projects_of.setdefault(route.service, set()).add(project(route.file))
    found = list(resolutions)
    for index, (request, resolution) in enumerate(zip(requests, resolutions)):
        if resolution.status != "unresolved" or resolution.reason not in (
            "no_route",
            "no_route_on_port",
            "no_route_in_service",
        ):
            continue
        target = request_target(request.url)
        if target.reason:
            continue
        matches = forward(gateways, target.segments, request.method)
        if not matches:
            continue
        if resolution.reason == "no_route_in_service":
            # A request to the service the gateway runs in: the gateway
            # serves it, forwarding it on.
            served_by = projects_of.get(resolution.target_service, set()) - {None}
            if not any(project(m.file) in served_by for m in matches):
                continue
        elif target.host not in LOOPBACK:
            continue
        path = _ORIGIN.sub("", request.url, count=1) or "/"
        again = resolve_requests(
            routes, [replace(request, url=path)], gateways, **options
        )[0]
        if again.status != "unresolved":
            found[index] = again
    return found


def _same_project(project, request_file, route_file):
    """Whether a request and a route are in one known project: a program
    reaching its own server, whatever base both leave open."""
    if project is None:
        return False
    own = project(request_file)
    return own is not None and own == project(route_file)


def _served_sites(resolutions, requests, guessed):
    """The resolutions with each link that only guesses both bases
    (``guessed``: request id -> its send site) undone where its send site
    sends more of its requests to paths no route serves than to served
    ones: a helper whose base names this repository's server reaches its
    routes, one that names an outside API meets a route only by chance."""
    if not guessed:
        return resolutions
    site = {r.id: (r.file, r.line) for r in requests}
    served, unserved = Counter(), Counter()
    for resolution in resolutions:
        if resolution.status == "linked":
            served[site[resolution.request_id]] += 1
        elif resolution.reason == "no_route":
            unserved[site[resolution.request_id]] += 1
    return [
        RequestResolution(
            r.request_id,
            "unresolved",
            reason="site_unserved",
            path=r.path,
            target_service=r.target_service,
            gateway=r.gateway,
        )
        if r.status == "linked"
        and r.request_id in guessed
        and unserved[guessed[r.request_id]] > served[guessed[r.request_id]]
        else r
        for r in resolutions
    ]


def _one_handler(best, by_id, handlers=None):
    """The tied routes as one when they are one endpoint: the same
    registration reached through several routers whose prefixes spell the
    same path, or registrations of one handler on the same path (a server
    mounting its API on two routers). Whichever serves the request, the
    same code handles it, so it links to one of them: a route with a fully
    known path first, then the first declared. Routes with different
    handlers stay tied, as do routes whose handler is not known apart from
    the declaration around them (``handlers``: route id -> the handler it
    names as a declaration of its own; None takes ``handler_id``)."""
    if len(best) < 2:
        return best
    tied = [by_id[key] for key in best]
    named = {
        (handlers or {}).get(r.id) if handlers is not None else r.handler_id
        for r in tied
    }
    if len({(r.file, r.line) for r in tied}) > 1 and (len(named) > 1 or None in named):
        return best
    chosen = min(tied, key=lambda r: (r.base_unknown, r.file, r.line, r.id))
    return (chosen.id,)


def _literal(template):
    """Whether a route template fixes some segment as literal text."""
    return any(s.kind == "literal" for s in template)


_INTERNAL_SUFFIXES = (".svc", ".local", ".internal", ".localhost", ".cluster.local")


def _external(host):
    """Whether ``host`` is a public DNS name: dotted, not an IP address, not
    a cluster-internal name (``orders.default.svc``)."""
    if not host or "." not in host or host in LOOPBACK:
        return False
    if all(part.isdigit() for part in host.split(".")):
        return False
    return not host.endswith(_INTERNAL_SUFFIXES) and ".svc." not in host


def _under_unknown_base(method, segments, candidates):
    """The routes declared under an unknown base that match the request's
    path once its leading literal segments are skipped, the skipped text
    being taken as that base. The shortest skip that fits any route wins
    (``/a/x/y`` goes to ``/x/y`` before ``/y``), and the rest of the path
    must fix some text of its own; the keys that tie are returned sorted."""
    for skip in range(1, len(segments)):
        if PLACEHOLDER in segments[skip - 1]:
            return ()
        rest = segments[skip:]
        if all(PLACEHOLDER in s for s in rest):
            return ()
        found = best_routes(method, rest, candidates)
        if found:
            return found
    return ()


def _below_request_base(method, segments, candidates):
    """The routes whose path, after one or more leading literal segments,
    the request's path fits, when the request's own base is unknown
    (``baseUrl + "/tasks/" + id``): the skipped route segments are taken as
    the path the base adds (``/api/v1``). The base may add any number of
    segments, so every route that fits with some number skipped is
    returned, sorted: the request links only when that is one route. The
    request's path must hold two segments of literal text.

    Where the base ends is a guess, so the fit must be exact: the path's
    first segment is literal text equal to the route literal it lands on,
    and no literal text of the path stands for a route variable or pattern
    (``/rag/{?}`` does not fit ``/wf/{id}/reset``)."""
    # One literal segment (``/latest``) is too little to tell this
    # repository's route from an outside API's under a configured base.
    if sum(PLACEHOLDER not in s for s in segments) < 2:
        return ()
    longest = max((len(c[2]) for c in candidates), default=0)
    found = set()
    for skip in range(1, longest):
        shortened = [
            (key, methods, template[skip:], *rest)
            for key, methods, template, *rest in candidates
            if len(template) > skip
            and all(s.kind == "literal" for s in template[:skip])
            and _joined(segments, template[skip:], rest)
        ]
        found.update(best_routes(method, segments, shortened))
    return tuple(sorted(found))


def _joined(segments, template, folded):
    """Whether ``segments`` fit ``template`` exactly enough to place the end
    of an unknown base before them (``_below_request_base``)."""
    if folded and folded[0]:
        segments = tuple(s.lower() for s in segments)
    ranks = match_rank(segments, template)
    if ranks is None or PLACEHOLDER in segments[0] or ranks[0] != 3:
        return False
    return all(
        rank >= 2 or PLACEHOLDER in segment for rank, segment in zip(ranks, segments)
    )
