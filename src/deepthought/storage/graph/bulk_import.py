"""Offline bulk load of a prepared snapshot into an empty Neo4j database.

A fresh store needs no transactions: ``neo4j-admin database import full``
builds the store files straight from CSV, many times faster than parameterized
UNWIND writes. This module turns the writer's prepared payload (``_prepare``)
into such an import set, with the snapshot's ``complete`` marker included, so
the loaded database holds exactly what the transactional path publishes: the
same labels, the same encoded properties and ``_dt_edge_id`` on every
relationship.

Neo4j must be stopped while it imports, and only the operator's setup knows how
to do that (a service, a container, a local install). The import is therefore
an external command (``DEEPTHOUGHT_NEO4J_BULK_IMPORT``), run with the import
set's directory and the database name appended. It stops the server, runs
``neo4j-admin database import full @<directory>/import.args <database>`` with
that directory as its working directory, and starts the server again.
``tools/neo4j_bulk_import.sh`` does this for a Neo4j container.

An import set is written only when every value has an exact CSV form. A
property name the CSV header cannot carry, or array text that uses every
candidate delimiter, raises ``Unrepresentable`` and the caller writes through
transactions instead.
"""

import os
import re
import shlex
import subprocess
from pathlib import Path

ENVIRONMENT = "DEEPTHOUGHT_NEO4J_BULK_IMPORT"

# The CSV header names each property and its type with ':' separators, so only
# names without them are safe; identifiers always are.
_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
# Array elements (and a node's labels) are split on one character that no
# array element contains.
_DELIMITERS = "\x1f\x1e\x1d\x1c\x07\x06\x05\x04\x03\x02\x01"
_TYPES = {str: "string", bool: "boolean", int: "long", float: "double"}
# Property names already checked against _KEY.
_CHECKED = set()


class Unrepresentable(ValueError):
    """A value without an exact CSV form for neo4j-admin."""


def _text(value):
    if type(value) is bool:
        return "true" if value else "false"
    if type(value) is float:
        # repr round-trips exactly through Java's Double.parseDouble.
        return repr(value)
    return str(value)


def _quoted(text):
    return '"' + text.replace('"', '""') + '"'


class _Files:
    """Rows grouped so each file has one header: a property keeps one type
    within a file, and a row whose property types clash with every open
    group's starts a new one. Every value is quoted, so an empty string stays
    a string; an absent property is an empty unquoted field."""

    def __init__(self, directory, prefix, fixed):
        self.directory, self.prefix, self.fixed = directory, prefix, fixed
        self.groups = []  # ({property: type}, [(fixed values, properties)])
        self.chosen = {}  # property types -> the group that took them

    def add(self, fixed_values, properties):
        types = {}
        for key, value in properties.items():
            if key not in _CHECKED:
                if not _KEY.match(key):
                    raise Unrepresentable("property name " + repr(key))
                _CHECKED.add(key)
            types[key] = (
                _TYPES[type(value[0])] + "[]"
                if type(value) is list
                else _TYPES[type(value)]
            )
        signature = tuple(types.items())
        group = self.chosen.get(signature)
        if group is None:
            for group in self.groups:
                known = group[0]
                if all(known.get(key, kind) == kind for key, kind in signature):
                    known.update(types)
                    break
            else:
                group = (types, [])
                self.groups.append(group)
            self.chosen[signature] = group
        group[1].append((fixed_values, properties))

    def write(self, delimiter):
        names = []
        for number, (types, rows) in enumerate(self.groups):
            keys = sorted(types)
            name = f"{self.prefix}-{number}.csv"
            with (self.directory / name).open(
                "w", encoding="utf-8", newline=""
            ) as handle:
                header = [*self.fixed, *(f"{key}:{types[key]}" for key in keys)]
                handle.write(",".join(header) + "\n")
                fixed = len(self.fixed)
                position = {key: fixed + n for n, key in enumerate(keys)}
                blank = [""] * (fixed + len(keys))
                for fixed_values, properties in rows:
                    # Only the row's own properties are visited: a wide
                    # file's rows are mostly absent fields.
                    fields = blank.copy()
                    fields[:fixed] = map(_quoted, fixed_values)
                    for key, value in properties.items():
                        fields[position[key]] = _quoted(
                            delimiter.join(map(_text, value))
                            if type(value) is list
                            else value
                            if type(value) is str
                            else _text(value)
                        )
                    handle.write(",".join(fields) + "\n")
            names.append(name)
        return names


def _scan(rows):
    """The first candidate delimiter no array element uses, and whether any
    text spans lines (neo4j-admin then needs its multi-line parser)."""
    used, multiline = set(), False
    for properties in rows:
        for value in properties.values():
            if type(value) is str:
                if not multiline and ("\n" in value or "\r" in value):
                    multiline = True
            elif isinstance(value, list) and type(value[0]) is str:
                for item in value:
                    if not multiline and ("\n" in item or "\r" in item):
                        multiline = True
                    if min(item, default=" ") < " ":
                        used.update(c for c in item if c < " ")
    for delimiter in _DELIMITERS:
        if delimiter not in used:
            return delimiter, multiline
    raise Unrepresentable("no array delimiter is free of the data")


def write_import_set(payload, marker, directory):
    """Write ``payload`` (``writer._prepare``'s) and the snapshot ``marker``
    node's properties as a neo4j-admin import set in ``directory``.

    Returns the argument file's path, or raises ``Unrepresentable``."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    delimiter, multiline = _scan(
        [
            *(row["properties"] for row in payload["nodes"]),
            *(row["properties"] for row in payload["relationships"]),
            marker,
        ]
    )
    nodes = _Files(directory, "nodes", (":ID", ":LABEL"))
    ids = {}
    for number, node in enumerate(payload["nodes"]):
        ids[node["properties"]["qualified_name"]] = number
        nodes.add((str(number), delimiter.join(node["labels"])), node["properties"])
    nodes.add((str(len(ids)), "AnalysisSnapshot"), marker)
    relationships = _Files(
        directory, "relationships", (":START_ID", ":END_ID", ":TYPE")
    )
    for rel in payload["relationships"]:
        relationships.add(
            (str(ids[rel["source"]]), str(ids[rel["target"]]), rel["type"]),
            {**rel["properties"], "_dt_edge_id": rel["edge_id"]},
        )
    # The file lists come first: they take several values each, so one
    # last would also take the database name that follows the argument file.
    arguments = [f"--nodes={name}" for name in nodes.write(delimiter)]
    arguments += [f"--relationships={name}" for name in relationships.write(delimiter)]
    arguments += [
        "--overwrite-destination=true",
        "--id-type=integer",
        "--array-delimiter=U+%04X" % ord(delimiter),
        "--ignore-empty-strings=false",
        "--trim-strings=false",
        "--legacy-style-quoting=false",
        "--normalize-types=false",
        "--skip-bad-relationships=false",
        "--skip-duplicate-nodes=false",
        "--bad-tolerance=0",
        "--strict=true",
        f"--multiline-fields={'true' if multiline else 'false'}",
    ]
    path = directory / "import.args"
    path.write_text("\n".join(arguments) + "\n", encoding="utf-8")
    for child in directory.iterdir():
        child.chmod(0o644)
    # The import may run as another user (a container's), which writes its
    # report here.
    directory.chmod(0o777)
    return path


def configured_command(environ=None):
    """The operator's import command from ``DEEPTHOUGHT_NEO4J_BULK_IMPORT``,
    or ``None`` when bulk loading is not set up."""
    value = (os.environ if environ is None else environ).get(ENVIRONMENT, "")
    return shlex.split(value) or None


def run_import(command, directory, database, timeout):
    """Run the operator's import command; raise with its output on failure."""
    completed = subprocess.run(
        [*command, str(directory), database],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if completed.returncode:
        tail = (completed.stdout + completed.stderr).strip()[-2000:]
        raise RuntimeError(
            f"Bulk import command failed ({completed.returncode}): {tail}"
        )
