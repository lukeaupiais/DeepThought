"""The operations of the OpenAPI documents a repository keeps.

A client generated from an OpenAPI document, by any generator and in any
style (a ``callApi('/pets/{petId}', 'GET', ...)`` helper, a request options
object, a path variable beside a method), writes each operation's path
template and HTTP method into the code it generates. With the document in
the repository, those two literals are the operation the code sends.
``operations`` reads every OpenAPI 3 or Swagger 2 document (YAML or JSON) of
the repository; ``path_key`` is the form a path and a literal are compared
in: each ``{parameter}`` segment, or one built from text unknown before run
time, is any one segment.
"""

import json
from pathlib import Path
import re

from .http import PLACEHOLDER

HTTP_METHODS = ("get", "put", "post", "delete", "options", "head", "patch", "trace")
_SUFFIXES = (".yaml", ".yml", ".json")
# Larger files are data, not API documents.
_LARGEST = 8 * 1024 * 1024
_MARKER = re.compile(rb"""^\s*["']?(openapi|swagger)["']?\s*:""", re.MULTILINE)


def is_candidate(name):
    return name.endswith(_SUFFIXES)


def path_keys(path):
    """The keys ``path`` may have: its own and, when its last segment is
    literal text followed by text unknown before run time (a query string
    appended: ``/pets${query}``), the key with that text dropped."""
    found = []
    own = path_key(path)
    if own is not None:
        found.append(own)
    last = path.rstrip("/").rpartition("/")[2]
    if last.endswith(PLACEHOLDER) and last.rstrip(PLACEHOLDER):
        if PLACEHOLDER not in last.rstrip(PLACEHOLDER):
            trimmed = path_key(
                path.rstrip("/")[: -len(last)] + last.rstrip(PLACEHOLDER)
            )
            if trimmed is not None and trimmed not in found:
                found.append(trimmed)
    return found


def base_path(document):
    """The path every operation of ``document`` is served under: Swagger 2's
    ``basePath``, or the path of the URL its OpenAPI 3 ``servers`` agree on
    (``https://{host}/api`` or ``/api``); "" when there is none or it is not
    fixed."""
    if isinstance(document.get("basePath"), str):
        found = {document["basePath"]}
    else:
        servers = document.get("servers")
        if not isinstance(servers, list) or not servers:
            return ""
        found = set()
        for server in servers:
            url = server.get("url") if isinstance(server, dict) else None
            if not isinstance(url, str):
                return ""
            if "://" in url:
                url = "/" + url.split("://", 1)[1].partition("/")[2]
            found.add(url)
    if len(found) != 1:
        return ""
    base = found.pop().split("?", 1)[0].rstrip("/")
    if "{" in base or not base.startswith("/"):
        return ""
    return base


def path_key(path):
    """The segments of ``path`` with each parameter (``{id}``) or unknown
    part as ``{}``; None for a path with no literal segment."""
    segments = []
    for segment in path.split("?", 1)[0].strip("/").split("/"):
        if PLACEHOLDER in segment or re.fullmatch(r"\{[^{}]*\}", segment):
            segments.append("{}")
        else:
            segments.append(re.sub(r"\{[^{}]*\}", "{}", segment))
    if not any(s and s != "{}" for s in segments):
        return None
    return tuple(segments)


def _document(path):
    try:
        if path.stat().st_size > _LARGEST:
            return None
        raw = path.read_bytes()
    except OSError:
        return None
    if b"paths" not in raw or _MARKER.search(raw[:4096]) is None:
        return None
    try:
        if path.suffix == ".json":
            return json.loads(raw)
        import yaml

        return yaml.safe_load(raw)
    except Exception:  # an unreadable document is not an API document
        return None


def operations(root, files):
    """{path_key: {HTTP method (upper case): (spec path under its base
    path, spec file)}} of the OpenAPI documents among ``files`` (repository
    paths). A path two documents declare differently keeps the first
    one's."""
    found = {}
    for file in files:
        document = _document(Path(root) / file)
        if not isinstance(document, dict):
            continue
        if not ({"openapi", "swagger"} & set(document)):
            continue
        paths = document.get("paths")
        if not isinstance(paths, dict):
            continue
        base = base_path(document)
        for route, item in paths.items():
            if not isinstance(route, str) or not isinstance(item, dict):
                continue
            key = path_key(route)
            if key is None:
                continue
            for method in HTTP_METHODS:
                if isinstance(item.get(method), dict):
                    found.setdefault(key, {}).setdefault(
                        method.upper(), (base + route, file)
                    )
    return found
