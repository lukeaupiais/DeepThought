"""Breaking contract changes, from the contract tools themselves.

A proposed change to a contract file is checked by the standard tool for
its format, never by a rule of our own:

- Protocol Buffers: ``buf breaking`` (the FILE rule set, buf's default and
  strictest: anything that breaks generated code or the wire). Both sides
  are compiled with protoc (grpcio-tools, as for contract extraction) into
  images with source info, so imports resolve under the same include roots
  the graph reads them with, and buf compares the images.
- OpenAPI 3 and Swagger 2 documents: ``oasdiff breaking``. Its findings at
  level ERR or WARN are kept (INFO is not a break).

The two sides are the workspace (the snapshot's source) and the workspace
with the proposed unified diff applied; with no diff, the workspace's own
edits since its HEAD commit are the proposal and HEAD is the other side.

Each break is placed on the contract element it is about. For a .proto
file that is the innermost declaration (rpc, service, message, field, enum,
value) whose source span holds the line buf reports; when buf reports a
deletion on the enclosing declaration, the elements the old side has under
it and the new side lacks are the ones deleted. For an OpenAPI document it
is the operation (method and path) oasdiff names. ``in_graph`` then finds
the graph's nodes for each element (``GrpcMethod`` by its full name,
``ProtoMessage``/``ProtoEnum``/``ProtoField``, ``HttpRoute`` by method and
path under the document's base path, else the file), so a plan can say
whether a step covers each break.

buf and oasdiff are required, pinned in ``bufcheck/go.mod`` and
``oasdiffcheck/go.mod`` and built into the cache with the Go toolchain
(``DEEPTHOUGHT_BUF`` / ``DEEPTHOUGHT_OASDIFF`` name prebuilt binaries for
offline hosts). A check that cannot run is reported with its reason and
the result is marked incomplete, never silently empty.
"""

from __future__ import annotations

from importlib import resources
import json
import os
import shutil
import sys
import subprocess
import tempfile
from pathlib import Path, PurePosixPath

BUF = {
    "program": "bufcheck",
    "package": "github.com/bufbuild/buf/cmd/buf",
    "environment": "DEEPTHOUGHT_BUF",
    "tool": "buf breaking",
}
OASDIFF = {
    "program": "oasdiffcheck",
    "package": "github.com/oasdiff/oasdiff",
    "environment": "DEEPTHOUGHT_OASDIFF",
    "tool": "oasdiff breaking",
}
# buf's default breaking rule set: what breaks generated code or the wire.
_BUF_CONFIG = json.dumps({"version": "v2", "breaking": {"use": ["FILE"]}})
# oasdiff levels: 3 ERR, 2 WARN, 1 INFO.
_OASDIFF_LEVELS = {3: "error", 2: "warning"}
_TIMEOUT = 300

# FileDescriptorProto / DescriptorProto / EnumDescriptorProto /
# ServiceDescriptorProto field numbers, as source-info paths use them.
_FILE_MESSAGE, _FILE_ENUM, _FILE_SERVICE = 4, 5, 6
_MSG_FIELD, _MSG_NESTED, _MSG_ENUM = 2, 3, 4
_ENUM_VALUE, _SERVICE_METHOD = 2, 2


class ContractToolMissing(RuntimeError):
    """A pinned contract checker cannot be had."""


def locate(spec, environ=None):
    """The checker's binary: ``$DEEPTHOUGHT_*`` when set, else built from its
    pinned module into the cache (downloaded once)."""
    environ = os.environ if environ is None else environ
    configured = environ.get(spec["environment"])
    if configured:
        if not Path(configured).is_file():
            raise ContractToolMissing(
                f"${spec['environment']} names no file: {configured}"
            )
        return Path(configured)
    go = environ.get("DEEPTHOUGHT_GO") or shutil.which("go", path=environ.get("PATH"))
    if not go:
        raise ContractToolMissing(
            f"{spec['tool']} is required to check contract changes, and building "
            "it needs go, which is not on PATH"
        )
    from ..analysis.adapters.languages.go.facts import build

    try:
        return build(
            go,
            timeout=900,
            program=spec["program"],
            package=spec["package"],
            directory=resources.files(__package__).joinpath("native", spec["program"]),
        )[0]
    except (OSError, subprocess.SubprocessError) as error:
        detail = getattr(error, "stderr", None) or error
        raise ContractToolMissing(
            f"{spec['tool']} could not be built: {str(detail)[:300]}"
        ) from None


# ---------------------------------------------------------------- sides


def _is_openapi(path):
    from ..analysis.tools.service_contracts.routes import openapi_specs

    if not openapi_specs.is_candidate(path.name):
        return None
    document = openapi_specs._document(path)
    if isinstance(document, dict) and {"openapi", "swagger"} & set(document):
        return document
    return None


def _sides(workspace, diff, git_dir, scratch):
    """(old root, new root): the proposal applied to a copy, or, when the
    proposal is the workspace's own edits, HEAD written out beside it."""
    from .edit_check import _copy

    workspace = Path(workspace).resolve()
    other = Path(scratch) / "side"
    _copy(workspace, other)
    if diff["own_edits"]:
        _apply(other, diff["text"], reverse=True)
        return other, workspace
    _apply(other, diff["text"], reverse=False)
    return workspace, other


def _apply(root, diff, reverse):
    completed = subprocess.run(
        ["git", "apply", "--recount", "--whitespace=nowarn", "--unidiff-zero"]
        + (["-R"] if reverse else [])
        + ["-"],
        input=diff.encode(),
        cwd=root,
        capture_output=True,
        timeout=120,
    )
    if completed.returncode != 0:
        raise ValueError(
            "the proposal does not apply to the workspace: "
            + completed.stderr.decode(errors="replace").strip()[:500]
        )


def _protos(root):
    from ..common.walk import kept_directories

    found = []
    for directory, dirs, names in os.walk(root):
        dirs[:] = kept_directories(directory, dirs)
        for name in names:
            if name.endswith(".proto"):
                found.append((Path(directory) / name).relative_to(root).as_posix())
    return sorted(found)


# ---------------------------------------------------------------- protobuf


def _image(root, paths, output):
    """Compile ``paths`` (repository paths under ``root``) with their imports
    into a descriptor set with source info. Returns ``(names, error)``:
    ``{descriptor name: repository path}`` of every file in the image."""
    from ..analysis.tools.service_contracts.rpc import protoc

    well_known = protoc.available()
    if well_known is None:
        raise ContractToolMissing(
            "grpcio-tools and protobuf are required to compile .proto files"
        )
    every = _protos(root)
    texts = {}
    for path in every:
        try:
            texts[path] = (Path(root) / path).read_text(errors="replace")
        except OSError:
            texts[path] = ""
    roots = protoc._roots(every, texts)
    includes = []
    for path in paths:
        includes += [r for r in roots.get(path, [""]) if r not in includes]
    arguments = [sys.executable, "-m", "grpc_tools.protoc"]
    arguments += [f"--proto_path={Path(root) / include}" for include in includes]
    arguments += [f"--proto_path={include}" for include in well_known]
    arguments += ["--include_imports", "--include_source_info", f"-o{output}"]
    arguments += [str(Path(root) / path) for path in paths]
    completed = subprocess.run(
        arguments, capture_output=True, timeout=_TIMEOUT, check=False
    )
    if completed.returncode != 0:
        return None, completed.stderr.decode(errors="replace").strip()[:500]
    names = {}
    for path in every:
        for include in includes:
            prefix = f"{include}/" if include else ""
            if path.startswith(prefix):
                names.setdefault(path[len(prefix) :], path)
    return names, None


def _descriptors(image):
    from google.protobuf import descriptor_pb2

    files = descriptor_pb2.FileDescriptorSet()
    files.ParseFromString(Path(image).read_bytes())
    return {f.name: f for f in files.file}


def _elements(descriptor):
    """{source-info path: (kind, full name, parent full name)} of every
    declaration of a compiled file."""
    package = descriptor.package
    out = {}

    def full(prefix, name):
        return f"{prefix}.{name}" if prefix else name

    def enum(path, e, prefix, parent):
        name = full(prefix, e.name)
        out[path] = ("enum", name, parent)
        for k, value in enumerate(e.value):
            out[(*path, _ENUM_VALUE, k)] = ("value", f"{name}.{value.name}", name)

    def message(path, m, prefix, parent):
        name = full(prefix, m.name)
        out[path] = ("message", name, parent)
        for k, field in enumerate(m.field):
            out[(*path, _MSG_FIELD, k)] = ("field", f"{name}.{field.name}", name)
        for k, nested in enumerate(m.nested_type):
            message((*path, _MSG_NESTED, k), nested, name, name)
        for k, e in enumerate(m.enum_type):
            enum((*path, _MSG_ENUM, k), e, name, name)

    for i, m in enumerate(descriptor.message_type):
        message((_FILE_MESSAGE, i), m, package, None)
    for i, e in enumerate(descriptor.enum_type):
        enum((_FILE_ENUM, i), e, package, None)
    for i, s in enumerate(descriptor.service):
        name = full(package, s.name)
        out[(_FILE_SERVICE, i)] = ("service", name, None)
        for k, method in enumerate(s.method):
            out[(_FILE_SERVICE, i, _SERVICE_METHOD, k)] = (
                "rpc",
                f"{name}/{method.name}",
                name,
            )
    spans = {}
    for location in descriptor.source_code_info.location:
        key = tuple(location.path)
        if key in out and key not in spans:
            span = list(location.span)
            spans[key] = (span[0] + 1, (span[2] if len(span) == 4 else span[0]) + 1)
    return {key: (*value, spans.get(key, (0, 0))) for key, value in out.items()}


def _innermost(elements, line):
    best = None
    for kind, name, parent, (first, last) in elements.values():
        if first <= line <= last and (
            best is None or last - first < best[3][1] - best[3][0]
        ):
            best = (kind, name, parent, (first, last))
    return best


def _deleted_under(old_elements, new_elements, container):
    """Full names the old side has directly under ``container`` and the new
    side lacks."""
    have = {name for _, name, _, _ in new_elements.values()}
    return sorted(
        (kind, name)
        for kind, name, parent, _ in old_elements.values()
        if parent == container and name not in have
    )


def _check_protos(old, new, changed, scratch, environ):
    check = {"tool": BUF["tool"], "files": changed, "status": "checked"}
    try:
        buf = locate(BUF, environ)
    except ContractToolMissing as error:
        return {**check, "status": "unavailable", "reason": str(error)}, []
    sides = {}
    for side, root in (("old", old), ("new", new)):
        present = [p for p in changed if (Path(root) / p).is_file()]
        image = Path(scratch) / f"{side}.binpb"
        if not present:
            sides[side] = ({}, {}, image)
            continue
        names, error = _image(root, present, image)
        if error:
            return {
                **check,
                "status": "failed",
                "reason": f"protoc cannot compile the {side} side: {error}",
            }, []
        sides[side] = (names, _descriptors(image), image)
    # A side with no file at all (every changed file added or deleted):
    # an empty image stands for it.
    for side in ("old", "new"):
        if not sides[side][1]:
            from google.protobuf import descriptor_pb2

            sides[side][2].write_bytes(
                descriptor_pb2.FileDescriptorSet().SerializeToString()
            )
    completed = subprocess.run(
        [
            str(buf),
            "breaking",
            str(sides["new"][2]),
            "--against",
            str(sides["old"][2]),
            "--error-format",
            "json",
            "--config",
            _BUF_CONFIG,
        ],
        capture_output=True,
        text=True,
        timeout=_TIMEOUT,
        env={**os.environ, "BUF_CACHE_DIR": str(Path(scratch) / "buf-cache")},
    )
    if completed.returncode not in (0, 100):
        return {
            **check,
            "status": "failed",
            "reason": (completed.stderr or completed.stdout).strip()[:500],
        }, []
    breaks = []
    old_names, old_files, _ = sides["old"]
    new_names, new_files, _ = sides["new"]
    for line in filter(None, completed.stdout.split("\n")):
        try:
            found = json.loads(line)
        except ValueError:
            continue
        name = found.get("path") or ""
        if name in new_files:
            file = new_names.get(name, name)
            elements = _elements(new_files[name])
            old_elements = _elements(old_files[name]) if name in old_files else {}
        else:
            file = old_names.get(name, name)
            elements = {}
            old_elements = _elements(old_files[name]) if name in old_files else {}
        if file not in changed:
            # An unchanged import: buf compares whole images.
            continue
        line_no = int(found.get("start_line") or 0)
        hit = _innermost(elements, line_no) if elements else None
        targets = []
        if hit is not None:
            gone = _deleted_under(old_elements, elements, hit[1])
            if found.get("type", "").endswith("_NO_DELETE") and gone:
                targets = [{"kind": k, "name": n} for k, n in gone]
            else:
                targets = [{"kind": hit[0], "name": hit[1]}]
        else:
            targets = [{"kind": "file", "name": file}]
        breaks.append(
            {
                "tool": BUF["tool"],
                "file": file,
                "line": line_no or None,
                "rule": found.get("type"),
                "message": found.get("message"),
                "elements": targets,
            }
        )
    return check, breaks


# ---------------------------------------------------------------- OpenAPI


def _check_openapi(old, new, changed, environ):
    from ..analysis.tools.service_contracts.routes import openapi_specs

    check = {"tool": OASDIFF["tool"], "files": changed, "status": "checked"}
    try:
        oasdiff = locate(OASDIFF, environ)
    except ContractToolMissing as error:
        return {**check, "status": "unavailable", "reason": str(error)}, []
    breaks = []
    for file in changed:
        before, after = Path(old) / file, Path(new) / file
        old_doc = _is_openapi(before) if before.is_file() else None
        if old_doc is None:
            continue  # a new document breaks nothing
        base = openapi_specs.base_path(old_doc)
        if not after.is_file() or _is_openapi(after) is None:
            # The document is gone: every operation it declared is.
            for route, item in (old_doc.get("paths") or {}).items():
                for method in item if isinstance(item, dict) else ():
                    if method in openapi_specs.HTTP_METHODS:
                        breaks.append(
                            {
                                "tool": OASDIFF["tool"],
                                "file": file,
                                "line": None,
                                "rule": "api-document-removed",
                                "message": "the API document was removed",
                                "elements": [
                                    {
                                        "kind": "operation",
                                        "method": method.upper(),
                                        "path": route,
                                        "base": base,
                                    }
                                ],
                            }
                        )
            continue
        completed = subprocess.run(
            [str(oasdiff), "breaking", str(before), str(after), "--format", "json"],
            capture_output=True,
            text=True,
            timeout=_TIMEOUT,
        )
        if completed.returncode != 0:
            return {
                **check,
                "status": "failed",
                "reason": f"{file}: "
                + (completed.stderr or completed.stdout).strip()[:500],
            }, breaks
        try:
            found = json.loads(completed.stdout or "[]") or []
        except ValueError:
            return {
                **check,
                "status": "failed",
                "reason": f"{file}: oasdiff wrote no JSON",
            }, breaks
        for item in found:
            level = _OASDIFF_LEVELS.get(item.get("level"))
            if level is None:
                continue
            source = item.get("revisionSource") or item.get("baseSource") or {}
            element = (
                {
                    "kind": "operation",
                    "method": item["operation"].upper(),
                    "path": item["path"],
                    "base": base,
                }
                if item.get("operation") and item.get("path")
                else {"kind": "file", "name": file}
            )
            breaks.append(
                {
                    "tool": OASDIFF["tool"],
                    "file": file,
                    "line": source.get("line"),
                    "rule": item.get("id"),
                    "level": level,
                    "message": item.get("text"),
                    "elements": [element],
                }
            )
    return check, breaks


# ---------------------------------------------------------------- checks


def check_contracts(workspace, diff=None, *, git_dir=None, environ=None):
    """What a proposed change breaks in the contract files it touches:
    ``{checks: [...], breaks: [...], complete}``. Each break has the tool,
    file, line, rule, message and the contract ``elements`` it is about."""
    from .edit_check import parse_diff, working_copy_diff
    from ..analysis.tools.service_contracts.routes import openapi_specs

    environ = os.environ if environ is None else environ
    own = not (diff or "").strip()
    if own:
        diff = working_copy_diff(Path(workspace).resolve(), git_dir=git_dir)
        if not diff.strip():
            raise ValueError("the workspace has no edits since its HEAD commit")
    paths = sorted(
        {p for f in parse_diff(diff) for p in (f.old_path, f.new_path) if p is not None}
    )
    candidates = [
        p
        for p in paths
        if p.endswith(".proto") or openapi_specs.is_candidate(PurePosixPath(p).name)
    ]
    checks, breaks = [], []
    if not candidates:
        return {"checks": checks, "breaks": breaks, "complete": True}
    with tempfile.TemporaryDirectory(prefix="deepthought-contracts-") as scratch:
        old, new = _sides(workspace, {"text": diff, "own_edits": own}, git_dir, scratch)
        protos = [p for p in candidates if p.endswith(".proto")]
        documents = [
            p
            for p in candidates
            if not p.endswith(".proto")
            and any(
                (Path(root) / p).is_file() and _is_openapi(Path(root) / p) is not None
                for root in (old, new)
            )
        ]
        if protos:
            check, found = _check_protos(old, new, protos, scratch, environ)
            checks.append(check)
            breaks += found
        if documents:
            check, found = _check_openapi(old, new, documents, environ)
            checks.append(check)
            breaks += found
    return {
        "checks": checks,
        "breaks": breaks,
        "complete": all(c["status"] == "checked" for c in checks),
    }


# ---------------------------------------------------------------- the graph

_PROTO_NODES = """
UNWIND $names AS name
CALL (name) {
  MATCH (m:GrpcMethod {repo_url: $repo_url, snapshot_id: $snapshot_id})
  WHERE (name.kind = 'rpc' AND m.name = name.name)
     OR (name.kind = 'service' AND m.name STARTS WITH name.name + '/')
  RETURN m AS n
  UNION
  MATCH (m:ProtoMessage {repo_url: $repo_url})
  WHERE name.kind IN ['message', 'field'] AND m.full_name IN [name.name, name.parent]
    AND (m.snapshot_id = $snapshot_id OR m.snapshot_id IS NULL)
  RETURN m AS n
  UNION
  MATCH (m:ProtoEnum {repo_url: $repo_url})
  WHERE name.kind IN ['enum', 'value'] AND m.full_name IN [name.name, name.parent]
    AND (m.snapshot_id = $snapshot_id OR m.snapshot_id IS NULL)
  RETURN m AS n
  UNION
  MATCH (m:ProtoField {repo_url: $repo_url})
  WHERE name.kind = 'field' AND m.display_name = name.name
    AND (m.snapshot_id = $snapshot_id OR m.snapshot_id IS NULL)
  RETURN m AS n
  UNION
  // The rpcs that carry a changed message: a step on one of them covers it.
  MATCH (g:GrpcMethod {repo_url: $repo_url, snapshot_id: $snapshot_id})
        -[:CARRIES]->(m:ProtoMessage {repo_url: $repo_url})
  WHERE name.kind IN ['message', 'field'] AND m.full_name IN [name.name, name.parent]
  RETURN g AS n
  UNION
  MATCH (m:File {repo_url: $repo_url, snapshot_id: $snapshot_id, path: name.file})
  RETURN m AS n
}
RETURN name.key AS key,
       collect(DISTINCT {id: elementId(n),
         name: coalesce(n.display_name, n.name, n.path), file: n:File,
         rpc: n:GrpcMethod,
         names: [coalesce(n.full_name, ''), coalesce(n.display_name, ''),
                 coalesce(n.name, '')]}) AS nodes
"""

_ROUTES = """
MATCH (r:HttpRoute {repo_url: $repo_url, snapshot_id: $snapshot_id})
RETURN elementId(r) AS id, r.methods AS methods, r.path AS path,
       r.name AS name
"""

_FILES = """
UNWIND $files AS path
MATCH (f:File {repo_url: $repo_url, snapshot_id: $snapshot_id, path: path})
RETURN path, elementId(f) AS id
"""


async def _read(service, query, **params):
    async with service.driver.session(
        database=service.database, default_access_mode="READ"
    ) as session:
        result = await session.run(query, params)
        return await result.data()


def _route_key(path):
    from ..analysis.tools.service_contracts.routes import openapi_specs

    return openapi_specs.path_key(path)


async def in_graph(service, repo_url, snapshot_id, breaks):
    """Each break's ``nodes``: the graph nodes of its elements, ``covering``:
    those plus the declarations and file that hold it and the rpcs that
    carry a changed message, any of which a plan step may target to cover
    it, and ``step_targets``: the names a step can give for it."""
    names = []
    for i, b in enumerate(breaks):
        for j, e in enumerate(b["elements"]):
            if e["kind"] == "operation":
                continue
            names.append(
                {
                    "key": f"{i}:{j}",
                    "kind": e["kind"],
                    "name": e["name"],
                    "parent": e["name"].rsplit(".", 1)[0]
                    if e["kind"] in ("field", "value")
                    else e["name"],
                    "file": b["file"],
                }
            )
    found = {}
    if names:
        for row in await _read(
            service,
            _PROTO_NODES,
            names=names,
            repo_url=repo_url,
            snapshot_id=snapshot_id,
        ):
            found[row["key"]] = row["nodes"]
    routes = None
    files = {
        row["path"]: row["id"]
        for row in await _read(
            service,
            _FILES,
            files=sorted({b["file"] for b in breaks}),
            repo_url=repo_url,
            snapshot_id=snapshot_id,
        )
    }
    for i, b in enumerate(breaks):
        nodes, covering, carrying, steps = [], set(), set(), []
        for j, e in enumerate(b["elements"]):
            if e["kind"] == "operation":
                if routes is None:
                    routes = await _read(
                        service, _ROUTES, repo_url=repo_url, snapshot_id=snapshot_id
                    )
                want = {
                    k
                    for k in (
                        _route_key(e.get("base", "").rstrip("/") + e["path"]),
                        _route_key(e["path"]),
                    )
                    if k is not None
                }
                for r in routes:
                    if (
                        e["method"] in (r["methods"] or [])
                        and _route_key(r["path"] or "") in want
                    ):
                        nodes.append({"id": r["id"], "name": r["name"]})
                        covering.add(r["id"])
                        if r["name"] not in steps:
                            steps.append(r["name"])
                continue
            for n in found.get(f"{i}:{j}", []):
                own = e["name"] in n["names"] or e["kind"] in ("service", "value")
                if n["rpc"] and not own:
                    carrying.add(n["id"])
                else:
                    covering.add(n["id"])
                # The element itself (a whole service's rpcs, an enum value's
                # enum), not a declaration holding it.
                if not n["file"] and own:
                    nodes.append({"id": n["id"], "name": n["name"]})
                if n["rpc"] and n["name"] not in steps:
                    steps.append(n["name"])
        if b["file"] in files:
            covering.add(files[b["file"]])
        b["nodes"] = nodes
        b["covering"] = sorted(covering)
        b["carrying"] = sorted(carrying)
        # What a plan step can name to cover the break: the rpc or route
        # itself, the rpcs carrying a changed message, else the file.
        b["step_targets"] = sorted(steps) or [b["file"]]
    return breaks


def element_text(element):
    if element["kind"] == "operation":
        return f"{element['method']} {element['path']}"
    return f"{element['kind']} {element['name']}"


def lines(breaks, uncovered_only=False):
    """One line per break: where, the tool's rule and words, what it is
    about, and whether the plan covers it."""
    out = []
    for b in breaks:
        if uncovered_only and b.get("planned"):
            continue
        where = f"{b['file']}:{b['line']}" if b.get("line") else b["file"]
        about = ", ".join(element_text(e) for e in b["elements"])
        text = f"{where} {b['rule']}: {b['message']} ({about})"
        if "planned" in b:
            text += (
                f"; covered by step {', '.join(b['planned_by'])}"
                if b["planned"]
                else "; no step covers it"
                + (
                    f" (a step on {' or '.join(b['step_targets'][:3])} would)"
                    if b.get("step_targets")
                    else ""
                )
            )
        out.append(text)
    return out


def mark_planned(breaks, step_nodes):
    """Set ``planned`` and ``planned_by`` on each break: the steps whose
    resolved nodes include the element, a declaration holding it or its
    file, or, for a step that changes rather than removes, an rpc carrying
    the changed message. ``step_nodes`` is ``{step id: (element ids, op)}``."""
    for b in breaks:
        covering = set(b.get("covering") or ())
        carrying = set(b.get("carrying") or ())
        by = sorted(
            s
            for s, (ids, op) in step_nodes.items()
            if covering & set(ids) or (op != "remove" and carrying & set(ids))
        )
        b["planned"] = bool(by)
        b["planned_by"] = by
    return breaks


async def check_proposal(
    service, repo_url, snapshot_id, workspace, diff, step_nodes, *, git_dir=None
):
    """``check_contracts`` of a proposal, placed in the graph and matched
    with a plan's steps."""
    import asyncio

    report = await asyncio.to_thread(check_contracts, workspace, diff, git_dir=git_dir)
    if report["breaks"]:
        await in_graph(service, repo_url, snapshot_id, report["breaks"])
        mark_planned(report["breaks"], step_nodes)
    return report


def summary(report):
    """Counts in one line, and the checks that did not run."""
    breaks = report["breaks"]
    planned = sum(1 for b in breaks if b.get("planned"))
    text = (
        f"{len(breaks)} breaking contract change(s) found by "
        + (", ".join(c["tool"] for c in report["checks"]) or "no checker")
        + (
            f"; {planned} covered by a step, {len(breaks) - planned} not"
            if breaks
            else ""
        )
        + "."
    )
    for c in report["checks"]:
        if c["status"] != "checked":
            text += f" {c['tool']} {c['status']}: {c.get('reason', '')}"
    return text
