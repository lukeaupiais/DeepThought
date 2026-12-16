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

With the variable unset, the writer finds such a container itself: a local
Community server whose bolt port a running Docker container publishes is
loaded through ``docker_command`` (this module run as a program), but only
for a large graph (``AUTO_RECORDS``), where an import beats transactions
despite the restart. Setting the variable to ``off`` turns bulk loading off.

An import set is written only when every value has an exact CSV form. A
property name the CSV header cannot carry, or array text that uses every
candidate delimiter, raises ``Unrepresentable`` and the caller writes through
transactions instead.
"""

import ipaddress
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

ENVIRONMENT = "DEEPTHOUGHT_NEO4J_BULK_IMPORT"
_OFF = {"0", "off", "false", "no"}
# An import restarts the server (about 15 s); transactions write about 10,000
# records a second, so a found container is used from this many records on.
AUTO_RECORDS = 200_000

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
        """Write the files; returns their names and the longest line's
        length in bytes (0 when every line is under 2 MiB)."""
        names = []
        longest = 0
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
                    line = ",".join(fields) + "\n"
                    # Lines under 2 MiB fit the default buffer twice over; a
                    # character is at most 4 bytes, so only lines that may be
                    # longer are measured.
                    if 4 * len(line) > max(longest, 1 << 21):
                        longest = max(longest, len(line.encode("utf-8")))
                    handle.write(line)
            names.append(name)
        return names, longest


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
    node_files, node_line = nodes.write(delimiter)
    relationship_files, relationship_line = relationships.write(delimiter)
    arguments = [f"--nodes={name}" for name in node_files]
    arguments += [f"--relationships={name}" for name in relationship_files]
    arguments += [
        # neo4j-admin refuses a line longer than its read buffer (4 MiB by
        # default), as source text in one property can be.
        f"--read-buffer-size={_buffer_size(max(node_line, relationship_line))}",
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


def _buffer_size(longest):
    """A read buffer, in MiB, holding the longest line twice over."""
    return "%dm" % max(4, -(-2 * longest // (1 << 20)))


def write_empty_set(directory):
    """An import set of no records: importing it empties the database (a
    failed import leaves its store unusable). Returns the argument file."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "nodes-0.csv").write_text(":ID\n", encoding="utf-8")
    path = directory / "import.args"
    path.write_text(
        "--nodes=nodes-0.csv\n--overwrite-destination=true\n--id-type=integer\n",
        encoding="utf-8",
    )
    for child in directory.iterdir():
        child.chmod(0o644)
    directory.chmod(0o777)
    return path


def configured_command(environ=None):
    """The operator's import command from ``DEEPTHOUGHT_NEO4J_BULK_IMPORT``,
    or ``None`` when it is unset or ``off`` (see ``automatic``)."""
    value = (os.environ if environ is None else environ).get(ENVIRONMENT, "")
    if value.strip().lower() in _OFF:
        return None
    return shlex.split(value) or None


def automatic(environ=None):
    """Whether the writer may look for a Neo4j container itself: the
    variable is unset (empty)."""
    return not (os.environ if environ is None else environ).get(ENVIRONMENT, "").strip()


def _local(host):
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def docker_container(host, port, timeout=10):
    """The id of the one running Docker container publishing ``port`` on this
    machine, or ``None`` (not local, no Docker, none or several)."""
    if not _local(str(host)) or shutil.which("docker") is None:
        return None
    try:
        listed = subprocess.run(
            ["docker", "ps", "--no-trunc", "--format", "{{.ID}}\t{{.Ports}}"],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if listed.returncode:
        return None
    found = set()
    for line in listed.stdout.splitlines():
        container, _, ports = line.partition("\t")
        for mapping in ports.split(","):
            published, arrow, _ = mapping.strip().partition("->")
            if arrow and published.rpartition(":")[2] == str(port):
                found.add(container)
    return found.pop() if len(found) == 1 else None


def docker_command(container):
    """The import command for a Neo4j container (see ``_docker_import``)."""
    return [sys.executable, "-m", __name__, "docker", container]


def _docker_import(container, directory, database):
    """Kill the container, import with its image and volumes, start it.

    The writer imports only into a database it found empty, so the server is
    killed rather than shut down: there is nothing to flush, and Neo4j
    recovers its system database on start."""

    def docker(*arguments, **options):
        return subprocess.run(["docker", *arguments], check=False, **options)

    image = docker(
        "inspect", "-f", "{{.Config.Image}}", container, capture_output=True, text=True
    )
    if image.returncode:
        sys.stderr.write(image.stderr)
        return image.returncode
    killed = docker("kill", container, stdout=subprocess.DEVNULL)
    if killed.returncode:
        return killed.returncode
    try:
        return docker(
            "run",
            "--rm",
            "--volumes-from",
            container,
            "-v",
            f"{Path(directory).resolve()}:/import",
            "-w",
            "/import",
            image.stdout.strip(),
            "neo4j-admin",
            "database",
            "import",
            "full",
            "@/import/import.args",
            database,
        ).returncode
    finally:
        docker("start", container, stdout=subprocess.DEVNULL)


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


if __name__ == "__main__":
    if len(sys.argv) != 5 or sys.argv[1] != "docker":
        sys.exit(f"usage: {sys.argv[0]} docker <container> <directory> <database>")
    sys.exit(_docker_import(*sys.argv[2:]))
