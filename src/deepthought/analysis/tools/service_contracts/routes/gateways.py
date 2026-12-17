"""Gateway routes that forward a path prefix to a backend service.

Read: Spring Cloud Gateway routes in a module's ``application``/``bootstrap``
YAML (``spring.cloud.gateway.routes``, or ``spring.cloud.gateway.server.
webflux.routes``) with ``Path=`` predicates ending in ``/**``, ``uri`` of
``lb://service`` or ``http(s)://host``, and ``StripPrefix``/``PrefixPath``
filters or a ``RewritePath`` that replaces a literal path prefix; and nginx
``location /prefix/ { proxy_pass ...; }`` blocks in ``*.conf`` and
``*.conf.template`` files; YARP ``ReverseProxy`` routes in .NET JSON
configuration (``yarp_routes``); Ocelot routes (``ocelot_routes``); and
Caddyfile ``handle``/``handle_path`` blocks that ``reverse_proxy`` a path
matcher's requests (``caddy_routes``). A route with any other filter that changes
the path (another ``RewritePath``, ``SetPath``, a regex location) is
recorded as unread rather than guessed.
"""

import dataclasses
from dataclasses import dataclass
import re


@dataclass(frozen=True)
class GatewayRoute:
    """``prefix`` (literal segments) is replaced by ``replacement`` segments
    when a request is forwarded to ``target`` (a service name or host, None
    when not literal). The route takes a path with between ``min_rest`` and
    ``max_rest`` (None: any number of) segments after the prefix, sent with
    one of ``methods`` (empty: any method). ``port`` is the port of a
    loopback ``target`` (``localhost:3001``): the program listening there.
    """

    file: str
    line: int
    kind: str  # spring-cloud-gateway | nginx | yarp | ocelot | caddy
    prefix: tuple[str, ...]
    replacement: tuple[str, ...]
    target: str | None
    methods: tuple[str, ...] = ()
    min_rest: int = 0
    max_rest: int | None = None
    port: int | None = None


@dataclass(frozen=True)
class GatewayUnread:
    file: str
    line: int
    reason: str


def _segments(path):
    return tuple(part for part in path.split("/") if part)


def _line_of(text, needle, default=1):
    index = text.find(needle)
    return default if index < 0 else text.count("\n", 0, index) + 1


def _target(uri):
    match = re.match(r"(?i)^(lb|https?)://([^/:${}]+)(?::\d+)?/?$", uri or "")
    return match.group(2).lower() if match else None


def _shortcut(item):
    """(name, [args]) of a predicate or filter, shortcut or full form."""
    if isinstance(item, str):
        name, _, args = item.partition("=")
        return name.strip(), [a.strip() for a in args.split(",") if a.strip()]
    if isinstance(item, dict):
        args = item.get("args") or {}
        values = list(args.values()) if isinstance(args, dict) else [args]
        flat = []
        for value in values:
            flat.extend(value if isinstance(value, list) else [value])
        return str(item.get("name", "")), [str(v) for v in flat]
    return "", []


# RewritePath regexes that replace a literal prefix and keep the rest:
# /old/?(?<rest>.*) or /old(?<rest>/?.*), optionally anchored.
_REWRITE = re.compile(
    r"\^?(?P<old>(?:/[\w.~-]+)*)(?P<separator>/\??)?"
    r"\((?:\?<(?P<name>\w+)>)?(?P<body>/\??)?\.\*\)\$?"
)


def _rewrite(args):
    """(old prefix segments, new prefix segments) of a ``RewritePath`` that
    swaps a literal path prefix and keeps the rest of the path, else None."""
    if len(args) != 2:
        return None
    match = _REWRITE.fullmatch(args[0])
    if match is None or bool(match["separator"]) == bool(match["body"]):
        return None  # exactly one of the two must carry the slash
    references = ["$1", "${1}", "$\\{1}"]
    if match["name"]:
        references += ["${" + match["name"] + "}", "$\\{" + match["name"] + "}"]
    reference = next((r for r in references if args[1].endswith(r)), None)
    if reference is None:
        return None
    new = args[1][: -len(reference)]
    if "$" in new or "\\" in new or not (new == "" or new.startswith("/")):
        return None
    # /old/?(.*) -> /new/$1 joins with a slash in the replacement; /old(/?.*)
    # -> /new$1 joins with the captured one.
    if bool(match["separator"]) != (new.endswith("/") or new == "/"):
        return None
    if match["body"] and new.endswith("/"):
        return None
    return _segments(match["old"]), _segments(new)


def spring_gateway_routes(path, text, file):
    """Routes and unread routes of one Spring configuration YAML file."""
    try:
        import yaml
    except ImportError:  # pyyaml comes with the languages extra
        return [], [GatewayUnread(file, 1, "yaml_not_installed")]
    try:
        documents = [d for d in yaml.safe_load_all(text) if isinstance(d, dict)]
    except (yaml.YAMLError, ValueError):
        return [], [GatewayUnread(file, 1, "yaml_not_parsed")]
    routes, unread = [], []
    for document in documents:
        spring = document.get("spring") or {}
        config = spring.get("config") if isinstance(spring, dict) else None
        if isinstance(config, dict) and (config.get("activate") or {}).get(
            "on-profile"
        ):
            continue  # profile documents are not read, as for service names
        gateway = (spring.get("cloud") or {}).get("gateway") or {}
        found = gateway.get("routes")
        if found is None:
            found = ((gateway.get("server") or {}).get("webflux") or {}).get("routes")
        for route in found or []:
            if not isinstance(route, dict):
                continue
            line = _line_of(text, f"id: {route.get('id')}")
            paths, strip, prefix_path, other, rewrite = [], 0, "", [], None
            path_filters = 0
            for name, args in map(_shortcut, route.get("predicates") or []):
                if name == "Path":
                    paths.extend(args)
                else:
                    other.append(name)
            for name, args in map(_shortcut, route.get("filters") or []):
                if name == "StripPrefix" and args and args[0].isdigit():
                    strip, path_filters = int(args[0]), path_filters + 1
                elif name == "PrefixPath" and args:
                    prefix_path, path_filters = args[0], path_filters + 1
                elif name == "RewritePath" and rewrite is None:
                    rewrite, path_filters = _rewrite(args), path_filters + 1
                    if rewrite is None:
                        other.append(name)
                elif name in (
                    "RewritePath",
                    "SetPath",
                    "RewriteLocationResponseHeader",
                ):
                    other.append(name)
            # A RewritePath is read alone: filters apply in order, which the
            # other path filters would make matter.
            if (other and any(n in ("RewritePath", "SetPath") for n in other)) or (
                rewrite is not None and path_filters > 1
            ):
                unread.append(GatewayUnread(file, line, "path_rewritten"))
                continue
            target = _target(str(route.get("uri", "")))
            for pattern in paths:
                if not pattern.endswith("/**") or re.search(r"[*{}?]", pattern[:-3]):
                    unread.append(GatewayUnread(file, line, "path_pattern"))
                    continue
                prefix = _segments(pattern[:-3])
                if rewrite is not None:
                    old, replacement = rewrite
                    if prefix[: len(old)] != old:
                        # The regex does not match every path the route takes.
                        unread.append(GatewayUnread(file, line, "path_rewritten"))
                        continue
                    routes.append(
                        GatewayRoute(
                            file,
                            line,
                            "spring-cloud-gateway",
                            prefix,
                            replacement + prefix[len(old) :],
                            target,
                        )
                    )
                    continue
                if strip > len(prefix):
                    unread.append(GatewayUnread(file, line, "strip_beyond_prefix"))
                    continue
                routes.append(
                    GatewayRoute(
                        file,
                        line,
                        "spring-cloud-gateway",
                        prefix,
                        _segments(prefix_path) + prefix[strip:],
                        target,
                    )
                )
    return routes, unread


_LOCATION = re.compile(
    r"location\s+(\^~\s+|=\s+|~\*?\s+)?(\S+)\s*\{((?:[^{}]|\$\{[^{}]*\})*)\}",
    re.MULTILINE,
)


# ``set $name value;``: a variable a later ``proxy_pass`` names.
_NGINX_SET = re.compile(r"(?<![\w$])set\s+\$(\w+)\s+(\"[^\"]*\"|'[^']*'|[^;\s]+)\s*;")


def _nginx_variables(text):
    """{name: value} of the variables the file sets to one value with no
    variable in it (``set $svc http://cart:8080;``)."""
    values = {}
    for name, value in _NGINX_SET.findall(text):
        values.setdefault(name, set()).add(value.strip("\"'"))
    return {
        name: next(iter(found))
        for name, found in values.items()
        if len(found) == 1 and "$" not in next(iter(found))
    }


def _nginx_substituted(url, variables):
    """``url`` with the variables ``set`` in the file put in, and whether
    any was; None when it names a variable the file does not set."""
    used = False

    def value(match):
        nonlocal used
        name = match.group(1) or match.group(2)
        if name not in variables:
            raise KeyError(name)
        used = True
        return variables[name]

    try:
        return re.sub(r"\$\{(\w+)\}|\$(\w+)", value, url), used
    except KeyError:
        return None, False


def _nginx_split(route, location, slashed):
    """``route`` limited by a sibling location that differs only by its
    trailing slash (``/a`` takes ``/a``, ``/a/`` the paths under it)."""
    if route.max_rest == 0 or slashed.get((route.prefix, False)) != {True, False}:
        return route
    if location.endswith("/"):
        return dataclasses.replace(route, min_rest=1)
    return dataclasses.replace(route, max_rest=0)


def nginx_routes(text, file):
    """``location`` prefixes forwarded by ``proxy_pass`` in an nginx file.
    A ``location = /path`` takes that path only. A ``proxy_pass`` naming
    variables the file ``set``s to one value is read with them put in; as
    nginx does then, a URI in it is sent as the whole path, so it is read
    for an exact location only."""
    routes, unread = [], []
    stripped = re.sub(r"#[^\n]*", lambda m: " " * len(m.group(0)), text)
    file_variables = _nginx_variables(stripped)
    slashed, location_of = {}, {}
    for match in _LOCATION.finditer(stripped):
        modifier, location, body = (
            (match.group(1) or "").strip(),
            match.group(2),
            match.group(3),
        )
        proxy = re.search(r"proxy_pass\s+([^;\s]+)\s*;", body)
        if proxy is None:
            continue
        line = stripped.count("\n", 0, match.start()) + 1
        if modifier not in ("", "^~", "=") or not location.startswith("/"):
            unread.append(GatewayUnread(file, line, "location_not_prefix"))
            continue
        exact = modifier == "="
        url = proxy.group(1)
        # A variable the location sets itself wins over the file's.
        variables = {**file_variables, **_nginx_variables(body)}
        substituted = False
        if url.startswith("$"):
            # A variable holding the whole URL.
            url, substituted = _nginx_substituted(url, variables)
            if url is None:
                unread.append(GatewayUnread(file, line, "proxy_pass_not_literal"))
                continue
        parsed = re.match(r"(?i)^https?://([^/]+)(/.*)?$", url)
        if parsed is None:
            unread.append(GatewayUnread(file, line, "proxy_pass_not_literal"))
            continue
        host, uri = parsed.group(1), parsed.group(2)
        if "$" in host:
            found, used = _nginx_substituted(host, variables)
            if found is not None:
                host, substituted = found, substituted or used
        if uri and "$" in uri:
            unread.append(GatewayUnread(file, line, "proxy_pass_not_literal"))
            continue
        if substituted and uri and not exact:
            # With variables nginx sends the URI as the whole path.
            unread.append(GatewayUnread(file, line, "proxy_pass_variable_uri"))
            continue
        host = host.split(":")[0]
        target = None if "$" in host else host.lower()
        prefix = _segments(location)
        # A proxy_pass with a URI replaces the matched prefix with it; without
        # one the request path is passed on unchanged. ("location /api" also
        # matches "/apix"; only whole segments are read.)
        replacement = _segments(uri) if uri else prefix
        if not exact and prefix and not location.endswith("/"):
            # nginx matches the raw prefix: "location /a" also takes "/ab",
            # which is not read.
            unread.append(GatewayUnread(file, line, "location_not_segment"))
        location_of[(file, line, prefix, replacement)] = location
        slashed[(prefix, exact)] = slashed.get((prefix, exact), set()) | {
            location.endswith("/")
        }
        routes.append(
            GatewayRoute(
                file,
                line,
                "nginx",
                prefix,
                replacement,
                target,
                max_rest=0 if exact else None,
            )
        )
    # "location /a" beside "location /a/": nginx takes the longer one for
    # paths under /a, so the first takes /a itself only.
    return [
        _nginx_split(
            route,
            location_of[(route.file, route.line, route.prefix, route.replacement)],
            slashed,
        )
        for route in routes
    ], unread


def _caddy_blocks(text, start):
    """The body of the block whose ``{`` is at ``start`` and the index after
    its ``}``; a ``{$VAR}`` or ``{placeholder}`` on one line is not a
    block."""
    depth, index = 0, start
    while index < len(text):
        char = text[index]
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return text[start + 1 : index], index + 1
        index += 1
    return text[start + 1 :], len(text)


_CADDY_BLOCK = re.compile(r"(?m)^[ \t]*(\S[^\n{]*?)[ \t]*\{[ \t]*$")
_CADDY_MATCHER = re.compile(r"(?m)^[ \t]*(@[\w.-]+)[ \t]+path[ \t]+([^\n{]+)$")
_CADDY_SNIPPET = re.compile(r"(?m)^\(([\w.-]+)\)[ \t]*\{[ \t]*$")
# Directives in a handle block that change the path other than
# ``uri strip_prefix``.
_CADDY_REWRITES = re.compile(r"(?m)^[ \t]*(rewrite|uri[ \t]+(?!strip_prefix)\w+)\b")


def _caddy_path(pattern):
    """(prefix segments, max_rest) of a Caddy path matcher pattern: ``/a/*``
    and ``/a*`` take paths under ``/a``, ``/a`` only itself; None for a
    pattern matching part of a segment (``/a.*``) or with inner wildcards."""
    if not pattern.startswith("/"):
        return None
    if pattern.endswith("*"):
        body = pattern[:-1]
        if "*" in body or (body[-1:] not in ("/", "") and not body[-1].isalnum()):
            return None
        return _segments(body), None
    if "*" in pattern:
        return None
    return _segments(pattern), 0


def _caddy_target(upstream):
    """The service a ``reverse_proxy`` upstream names: the first label of a
    host whose other labels are placeholders (Kubernetes'
    ``server.{$NAMESPACE}.svc``), else the literal host; None when not
    literal."""
    host = re.sub(r"(?i)^(https?|h2c)://", "", upstream).split("/")[0]
    host = re.sub(r":(\d+|\{[^{}]*\})$", "", host)
    first, _, rest = host.partition(".")
    if not first or "{" in first:
        return None
    if rest and "{" not in rest:
        return host.lower()
    return first.lower()


def caddy_routes(text, file):
    """Gateway routes of one Caddyfile: each ``handle @matcher``, ``handle
    /path*`` or ``handle_path /path*`` block that sends its requests on with
    ``reverse_proxy`` (directly or through an imported snippet), after
    ``uri strip_prefix`` removed a literal prefix (``handle_path`` removes
    its own). A block that rewrites the path any other way is unread."""
    stripped = re.sub(r"(?m)(^|[ \t])#[^\n]*", lambda m: " " * len(m.group(0)), text)
    snippets = {}
    for match in _CADDY_SNIPPET.finditer(stripped):
        snippets[match.group(1)] = _caddy_blocks(stripped, match.end() - 1)[0]
    matchers = {}
    for match in _CADDY_MATCHER.finditer(stripped):
        matchers.setdefault(match.group(1), []).extend(match.group(2).split())
    for match in re.finditer(r"(?m)^[ \t]*(@[\w.-]+)[ \t]*\{[ \t]*$", stripped):
        body = _caddy_blocks(stripped, match.end() - 1)[0]
        for line in body.splitlines():
            words = line.split()
            if words[:1] == ["path"]:
                matchers.setdefault(match.group(1), []).extend(words[1:])

    def expanded(body, depth=0):
        if depth > 4:
            return body
        return re.sub(
            r"(?m)^[ \t]*import[ \t]+([\w.-]+)[ \t]*$",
            lambda m: expanded(snippets.get(m.group(1), ""), depth + 1),
            body,
        )

    routes, unread = [], []
    for match in _CADDY_BLOCK.finditer(stripped):
        words = match.group(1).split()
        if words[0] not in ("handle", "handle_path") or len(words) < 2:
            continue
        line = stripped.count("\n", 0, match.start()) + 1
        body = expanded(_caddy_blocks(stripped, match.end() - 1)[0])
        proxy = re.search(r"(?m)^[ \t]*reverse_proxy[ \t]+(\S+)", body)
        if proxy is None:
            continue
        if words[1].startswith("@"):
            patterns = matchers.get(words[1], [])
        else:
            patterns = words[1:]
        if not patterns or _CADDY_REWRITES.search(body):
            unread.append(GatewayUnread(file, line, "caddy_path_not_read"))
            continue
        strip = re.search(r"(?m)^[ \t]*uri[ \t]+strip_prefix[ \t]+(\S+)", body)
        removed = _segments(strip.group(1)) if strip else ()
        target = _caddy_target(proxy.group(1))
        for pattern in patterns:
            read = _caddy_path(pattern)
            if read is None:
                unread.append(GatewayUnread(file, line, "caddy_path_not_prefix"))
                continue
            prefix, max_rest = read
            if not prefix:
                continue
            if words[0] == "handle_path":
                replacement = ()
            elif removed and prefix[: len(removed)] == removed:
                replacement = prefix[len(removed) :]
            else:
                replacement = prefix
            routes.append(
                GatewayRoute(
                    file,
                    line,
                    "caddy",
                    prefix,
                    replacement,
                    target,
                    max_rest=max_rest,
                )
            )
    return routes, unread


def forward(gateways, segments, method=None):
    """The gateway routes with the longest prefix of ``segments`` that take
    the rest of the path and ``method`` (None: unknown, taken by any)."""
    best, length = [], -1
    for route in gateways:
        size = len(route.prefix)
        if size == 0 or segments[:size] != route.prefix:
            continue
        rest = len(segments) - size
        if rest < route.min_rest or (
            route.max_rest is not None and rest > route.max_rest
        ):
            continue
        if method and route.methods and method not in route.methods:
            continue
        if size > length:
            best, length = [route], size
        elif size == length:
            best.append(route)
    return best


def _json_with_comments(text):
    """``text`` parsed as JSON that may hold ``//`` and ``/* */`` comments
    and trailing commas (as .NET configuration allows), or None."""
    import json

    out, index, size = [], 0, len(text)
    while index < size:
        char = text[index]
        if char == '"':
            end = index + 1
            while end < size and text[end] != '"':
                end += 2 if text[end] == "\\" else 1
            out.append(text[index : end + 1])
            index = end + 1
        elif text.startswith("//", index):
            newline = text.find("\n", index)
            index = size if newline < 0 else newline
        elif text.startswith("/*", index):
            close = text.find("*/", index + 2)
            index = size if close < 0 else close + 2
        else:
            out.append(char)
            index += 1
    cleaned = re.sub(r",(\s*[}\]])", r"\1", "".join(out))
    try:
        return json.loads(cleaned.lstrip("﻿"))
    except ValueError:
        return None


# A YARP match path: literal segments, then a catch-all route parameter.
_YARP_PATH = re.compile(r"(?P<prefix>(?:/[^/{}*?]+)*)/?\{\*\*?(?P<name>[\w-]+)\}")


def _yarp_destination(cluster):
    """(target host or None, path segments) of a cluster's destinations:
    the host when every destination names the same literal one, and the
    path they share (None when they differ or one is not literal)."""
    destinations = (cluster or {}).get("Destinations") or {}
    found = set()
    for destination in destinations.values():
        address = (
            (destination or {}).get("Address")
            if isinstance(destination, dict)
            else None
        )
        match = re.match(
            r"(?i)^https?://([^/:${}]+)(?::\d+)?(/[^?#]*)?$", str(address or "")
        )
        if match is None:
            return None, None
        found.add((match.group(1).lower(), _segments(match.group(2) or "")))
    if len(found) != 1:
        paths = {p for _, p in found}
        return None, (next(iter(paths)) if len(paths) == 1 else None)
    return next(iter(found))


def yarp_routes(text, file):
    """Routes and unread routes of a YARP ``ReverseProxy`` section in one
    .NET JSON configuration file.

    A route's ``Match.Path`` must be literal segments followed by a
    catch-all (``/prefix/{**rest}``). Its path transforms are applied in
    order: ``PathRemovePrefix`` (a prefix of the path so far),
    ``PathPrefix``, and ``PathPattern`` made of literal segments followed by
    the same catch-all. Any other path transform (``PathSet``, query or
    ``PathPattern`` with other values) leaves the route unread. The
    destination's path, the same for every destination of the cluster, is
    prepended, as YARP does."""
    data = _json_with_comments(text)
    proxy = data.get("ReverseProxy") if isinstance(data, dict) else None
    if not isinstance(proxy, dict):
        return [], ([GatewayUnread(file, 1, "json_not_parsed")] if data is None else [])
    clusters = proxy.get("Clusters") or {}
    routes, unread = [], []
    for route_id, route in (proxy.get("Routes") or {}).items():
        if not isinstance(route, dict):
            continue
        line = _line_of(text, f'"{route_id}"')
        match = _YARP_PATH.fullmatch(str((route.get("Match") or {}).get("Path", "")))
        if match is None:
            unread.append(GatewayUnread(file, line, "path_pattern"))
            continue
        prefix = _segments(match["prefix"])
        path, readable = prefix, True
        for transform in route.get("Transforms") or []:
            if not isinstance(transform, dict):
                continue
            if "PathRemovePrefix" in transform:
                removed = _segments(str(transform["PathRemovePrefix"]))
                if path[: len(removed)] != removed:
                    readable = False
                path = path[len(removed) :]
            elif "PathPrefix" in transform:
                path = _segments(str(transform["PathPrefix"])) + path
            elif "PathPattern" in transform:
                pattern = re.fullmatch(
                    r"(?P<prefix>(?:/[^/{}*?]+)*)/?\{\*\*?(?P<name>[\w-]+)\}",
                    str(transform["PathPattern"]),
                )
                if pattern is None or pattern["name"] != match["name"]:
                    readable = False
                else:
                    path = _segments(pattern["prefix"])
            elif any(key.startswith("Path") for key in transform):
                readable = False
        if not readable:
            unread.append(GatewayUnread(file, line, "path_rewritten"))
            continue
        target, base = _yarp_destination(clusters.get(route.get("ClusterId")))
        if base is None:
            unread.append(GatewayUnread(file, line, "destination_not_literal"))
            continue
        routes.append(GatewayRoute(file, line, "yarp", prefix, base + path, target))
    return routes, unread


_OCELOT_PART = re.compile(r"\{([^{}/]+)\}")


def _ocelot_template(template):
    """(literal prefix segments, trailing placeholder names) of an Ocelot
    path template, or None when a placeholder is followed by literal text
    or shares a segment with it."""
    path = str(template).split("?")[0]
    literal, names = [], []
    for segment in _segments(path):
        match = _OCELOT_PART.fullmatch(segment)
        if match:
            names.append(match.group(1))
        elif names or "{" in segment or "}" in segment:
            return None
        else:
            literal.append(segment)
    return tuple(literal), tuple(names)


def ocelot_routes(text, file):
    """Routes and unread routes of an Ocelot configuration file (``Routes``,
    or ``ReRoutes`` before Ocelot 16).

    The upstream and downstream templates must be literal segments followed
    by the same placeholders in the same order (``/merchant/api/{everything}``
    to ``/api/{everything}``): the upstream prefix is replaced by the
    downstream one. A template without placeholders takes only its own path;
    with placeholders, the last one takes the rest of the path (Ocelot
    matches it with ``.+``) and each other one a segment. The target is the
    ``ServiceName`` (service discovery), else the host every
    ``DownstreamHostAndPorts`` entry shares. ``UpstreamHttpMethod`` limits
    the methods. Other templates, and routes that aggregate or rewrite
    further, are unread."""
    data = _json_with_comments(text)
    if not isinstance(data, dict):
        return [], [GatewayUnread(file, 1, "json_not_parsed")]
    found = data.get("Routes", data.get("ReRoutes"))
    routes, unread = [], []
    for route in found if isinstance(found, list) else []:
        if not isinstance(route, dict) or "UpstreamPathTemplate" not in route:
            continue
        upstream = str(route["UpstreamPathTemplate"])
        line = _line_of(text, f'"{upstream}"')
        up = _ocelot_template(upstream)
        down = _ocelot_template(route.get("DownstreamPathTemplate", ""))
        if up is None or down is None or up[1] != down[1] or not up[0]:
            unread.append(GatewayUnread(file, line, "path_pattern"))
            continue
        hosts = {
            str(h.get("Host", "")).lower()
            for h in route.get("DownstreamHostAndPorts") or []
            if isinstance(h, dict)
        }
        target = route.get("ServiceName")
        if target:
            target = str(target).lower()
        elif len(hosts) == 1 and re.fullmatch(r"[\w.-]+", next(iter(hosts))):
            target = next(iter(hosts))
        else:
            target = None
        methods = tuple(
            sorted({str(m).upper() for m in route.get("UpstreamHttpMethod") or []})
        )
        variables = len(up[1])
        routes.append(
            GatewayRoute(
                file,
                line,
                "ocelot",
                up[0],
                down[0],
                target,
                methods,
                variables,
                variables if variables == 0 else None,
            )
        )
    return routes, unread
