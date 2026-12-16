"""Ingest supplied SCIP facts, preserving native symbols and document paths.

SCIP references are not interpreted as calls or construction. Executable
indexing, cross-tool resolution and graph composition are separate operations.
"""

from hashlib import sha256
from importlib.metadata import version
import os
import re
from pathlib import Path
import stat

from dataclasses import fields as _dataclass_fields, replace

from deepthought.common.canonical_json import Records, json_sha256
from deepthought.core.models import (
    AnalysisResult,
    Definition,
    Diagnostic,
    FileCoverage,
    Reference,
    is_relative_file,
)
from deepthought.analysis.tools.tree_sitter.syntax import identifier
from deepthought._version import __version__


def ingest_scip(
    path: str | Path,
    *,
    repository_id: str,
    max_index_bytes: int = 50_000_000,
    path_prefix: str = "",
    default_position_encoding: str | None = None,
) -> AnalysisResult:
    """Read a local artifact; never invoke an indexer or read indexed source files."""
    if not repository_id.strip() or max_index_bytes < 1:
        raise ValueError("Nonempty repository_id and positive max_index_bytes required")
    if default_position_encoding not in {None, "utf-8", "utf-16", "utf-32"}:
        raise ValueError("Explicit position encoding must be utf-8, utf-16 or utf-32")
    if not isinstance(path_prefix, str) or (
        path_prefix and not is_relative_file(path_prefix)
    ):
        raise ValueError("path_prefix must be canonical and relative")
    definitions, coverage, diagnostics, versions = [], [], [], {}
    references = []
    try:
        from google.protobuf.message import DecodeError
        from .proto import scip_pb2 as wire
    except ImportError as exc:
        # An index that cannot be read is not an index without facts.
        raise RuntimeError(
            "SCIP ingestion requires protobuf, a core dependency; reinstall "
            "deepthought-analysis-engine"
        ) from exc
    try:
        fd = os.open(Path(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as source:
            if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                raise ValueError("Index must be a regular file")
            content = source.read(max_index_bytes + 1)
        if len(content) > max_index_bytes:
            raise ValueError("Index exceeds max_index_bytes")
        index = wire.Index()
        index.ParseFromString(content)
        del content
        if not index.metadata.tool_info.name:
            raise ValueError("Index is missing producing-tool metadata")
        versions["protobuf"] = version("protobuf")
        versions[index.metadata.tool_info.name] = index.metadata.tool_info.version
        if default_position_encoding is not None:
            versions["unspecified_position_encoding_fallback"] = (
                default_position_encoding
            )
        seen_files = set()
        # One string per symbol: an index repeats each symbol at every
        # occurrence, and the references keep it.
        natives = {}
        for doc in sorted(index.documents, key=lambda item: item.relative_path):
            file = doc.relative_path
            if not is_relative_file(file):
                diagnostics.append(
                    Diagnostic(
                        "invalid_document_path",
                        "SCIP document path must be canonical and relative",
                    )
                )
                continue
            if path_prefix:
                file = f"{path_prefix}/{file}"
            if file in seen_files:
                diagnostics.append(
                    Diagnostic(
                        "duplicate_document", "SCIP repeats a document path", file
                    )
                )
                continue
            seen_files.add(file)
            # Occurrence keys hold the file: they repeat only within one.
            seen_definitions = set()
            infos = {item.symbol: item for item in doc.symbols}
            encoding = {1: "utf-8", 2: "utf-16", 3: "utf-32"}.get(
                doc.position_encoding,
                default_position_encoding
                if doc.position_encoding == 0 and default_position_encoding
                else "unspecified",
            )
            before = len(diagnostics)
            if encoding == "unspecified":
                diagnostics.append(
                    Diagnostic(
                        "position_encoding_unspecified",
                        "Indexer did not declare source coordinate encoding",
                        file,
                    )
                )
            ordinals = {}
            for occurrence in sorted(
                doc.occurrences,
                key=lambda item: (
                    tuple(item.range),
                    item.symbol,
                    item.symbol_roles,
                ),
            ):
                if not occurrence.symbol and not occurrence.symbol_roles:
                    continue
                is_definition = bool(occurrence.symbol_roles & wire.Definition)
                location = list(occurrence.range)
                if len(location) == 3:
                    location.insert(2, location[0])
                if (
                    len(location) != 4
                    or min(location) < 0
                    or tuple(location[:2]) > tuple(location[2:])
                    or not occurrence.symbol.strip()
                    or occurrence.symbol_roles < 0
                ):
                    diagnostics.append(
                        Diagnostic(
                            "invalid_definition_range"
                            if is_definition
                            else "invalid_reference_range",
                            "Invalid SCIP occurrence",
                            file,
                        )
                    )
                    continue
                native = natives.setdefault(occurrence.symbol, occurrence.symbol)
                if not is_definition:
                    occurrence_key = (
                        file,
                        native,
                        "Reference",
                        tuple(location),
                        occurrence.symbol_roles,
                    )
                    if occurrence_key in seen_definitions:
                        continue
                    seen_definitions.add(occurrence_key)
                    ordinal = ordinals.get((native, "Reference"), 0)
                    ordinals[(native, "Reference")] = ordinal + 1
                    references.append(
                        Reference(
                            identifier(
                                repository_id, file, native, "Reference", ordinal
                            ),
                            file,
                            native,
                            location[0] + 1,
                            location[1],
                            location[2] + 1,
                            location[3],
                            occurrence.symbol_roles,
                            encoding,
                        )
                    )
                    continue
                info = infos.get(native)
                try:
                    kind = (
                        wire.SymbolInformation.Kind.Name(info.kind)
                        if info is not None
                        else "UnspecifiedKind"
                    )
                except ValueError:
                    kind = "UnspecifiedKind"
                    diagnostics.append(
                        Diagnostic(
                            "unsupported_symbol_kind",
                            "Indexer used an unknown symbol kind",
                            file,
                        )
                    )
                if kind == "UnspecifiedKind":
                    kind = "Symbol"
                symbol = (
                    info.display_name
                    if info is not None and info.display_name
                    else native
                )
                occurrence_key = (file, native, kind, tuple(location))
                if occurrence_key in seen_definitions:
                    continue
                seen_definitions.add(occurrence_key)
                ordinal = ordinals.get((native, kind), 0)
                ordinals[(native, kind)] = ordinal + 1
                identity = identifier(repository_id, file, native, kind, ordinal)
                definitions.append(
                    Definition(
                        identity,
                        file,
                        symbol,
                        kind,
                        location[0] + 1,
                        location[1],
                        location[2] + 1,
                        location[3],
                        native,
                        encoding,
                        value_type=_python_value_type(
                            index.metadata.tool_info.name, native, info
                        ),
                        implements=_implements(index.metadata.tool_info.name, info),
                    )
                )
            digest = sha256(doc.SerializeToString(deterministic=True)).hexdigest()
            coverage.append(
                FileCoverage(
                    file,
                    doc.language or "unspecified",
                    "partial" if len(diagnostics) != before else "analyzed",
                    digest,
                )
            )
        definitions = _implemented_by(index, definitions)
    except (OSError, ValueError, DecodeError) as exc:
        diagnostics.append(Diagnostic("invalid_index", str(exc)))
    status = (
        "succeeded"
        if not diagnostics
        else ("partial" if definitions or references else "failed")
    )
    definitions.sort(key=lambda item: (item.file, item.line, item.column, item.id))
    references.sort(key=lambda item: (item.file, item.line, item.column, item.id))
    manifest = {
        "repository_id": repository_id,
        "status": status,
        "diagnostics": [vars(item) for item in diagnostics],
        "definitions": Records(definitions, _fields),
        "references": Records(references, _fields),
        "coverage": [vars(c) for c in coverage],
        "versions": sorted(versions.items()),
        "analyzer_version": __version__,
    }
    # Streamed: the digest of json.dumps(manifest, sort_keys=True) without
    # its text, which runs to gigabytes for a large monorepo's index.
    snapshot = json_sha256(manifest)
    return AnalysisResult(
        repository_id,
        snapshot,
        status,
        tuple(definitions),
        tuple(coverage),
        tuple(diagnostics),
        "scip",
        tuple(sorted(versions.items())),
        coordinate_encoding="per-occurrence",
        references=tuple(references),
        capabilities=("definitions", "references"),
    )


# scip-python documents a local variable with the type pyright infers for
# it, as one fenced block holding the type's qualified name.
_PYTHON_VALUE_TYPE = re.compile(r"```python\n([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+)\n```")


_FIELD_NAMES = {}


def _fields(record):
    """The record's fields as vars() gives them for a dataclass without
    slots, in declaration order."""
    names = _FIELD_NAMES.get(type(record))
    if names is None:
        names = _FIELD_NAMES[type(record)] = tuple(
            f.name for f in _dataclass_fields(record)
        )
    return {name: getattr(record, name) for name in names}


def _implemented_by(index, definitions):
    """``definitions`` with ``implemented_by`` set from the index's external
    symbols that record an ``is_implementation`` relationship to them."""
    by = {}
    for info in index.external_symbols:
        for relationship in info.relationships:
            if relationship.is_implementation and relationship.symbol:
                by.setdefault(relationship.symbol, set()).add(info.symbol)
    if not by:
        return definitions
    return [
        replace(d, implemented_by=tuple(sorted(by[d.native_id])))
        if d.native_id in by
        else d
        for d in definitions
    ]


def _implements(tool, info):
    """For scip-go, scip-typescript and scip-python, the symbols ``info``
    records an ``is_implementation`` relationship to, sorted; else None
    (other indexers' ingestion output keeps its identity). scip-typescript
    and scip-python record one from a class to each class it extends (and,
    for TypeScript, interface it implements), and from a method to the base
    or interface method it overrides or implements."""
    if tool not in ("scip-go", "scip-typescript", "scip-python") or info is None:
        return None
    found = sorted(
        {r.symbol for r in info.relationships if r.is_implementation and r.symbol}
    )
    return tuple(found) or None


def _python_value_type(tool, native, info):
    """The qualified type scip-python documents for a local variable, or
    None (another indexer or symbol, an unknown or union type)."""
    if tool != "scip-python" or not native.startswith("local ") or info is None:
        return None
    if len(info.documentation) != 1:
        return None
    match = _PYTHON_VALUE_TYPE.fullmatch(info.documentation[0].strip())
    return match.group(1) if match else None
