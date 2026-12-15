"""Offline bulk loading of a fresh database (storage.graph.bulk_import).

The unit tests read the import set back the way neo4j-admin does. The
round trip runs only with Docker and ``DEEPTHOUGHT_TEST_NEO4J_IMAGE`` (a Neo4j
image, which CI already has for its service): it starts a private container,
publishes through the bulk path and checks the stored graph against the
prepared payload, record by record, as the evaluation readback does.
"""

import asyncio
import importlib.util
import json
import os
import shutil
import socket
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from deepthought.analysis_tools.contracts import (
    NodeData,
    RelationshipData,
    StandardizedOutput,
    ToolExecutionMetadata,
)
from deepthought.storage.graph import bulk_import
from deepthought.storage.graph.bulk_import import (
    Unrepresentable,
    automatic,
    configured_command,
    docker_command,
    docker_container,
    write_import_set,
)
from deepthought.storage.graph.writer import BatchConfig, GraphWriter, _prepare

from evidence_fixtures import FIXTURE_EVIDENCE

REPO = "https://example.invalid/bulk"


def edge_cases(snapshot="bulk-v1"):
    """Values whose CSV form needs care: quotes, separators, line breaks,
    empty text, control characters, mixed property types and nulls."""
    texts = [
        "",
        'say "hi", then go',
        "line one\nline two",
        "windows\r\nline",
        "tab\there",
        "back\\slash",
        "unicode ✓ 日本 🚀",
        "  padded  ",
    ]
    nodes = [
        NodeData(
            ["File"], {"qualified_name": "a.py", "path": "a.py", "repo_url": REPO}
        ),
        NodeData(
            ["Function", "Symbol"],
            {
                "qualified_name": "a.run",
                "repo_url": REPO,
                "name": "run",
                "line": 3,
                "ratio": 0.1,
                "tiny": 1e-300,
                "negative_zero": -0.0,
                "flag": True,
                "flags": [True, False],
                "lines": [1, 2, 3],
                "weights": [0.5, 2.0],
                "texts": texts,
                "with_unit_separator": ["a\x1fb", "c"],
                "empty_strings": ["", "x", ""],
                "big": 2**80,
                "nested": {"a": [1, None]},
                "nullable": None,
            },
        ),
    ]
    for number, text in enumerate(texts):
        nodes.append(
            NodeData(
                ["Symbol"],
                {
                    "qualified_name": f"a.text{number}",
                    "repo_url": REPO,
                    "name": text,
                    "line": "L1",
                },
            )
        )
    relationships = [
        RelationshipData(
            "DEFINES",
            ["File"],
            {"qualified_name": "a.py"},
            ["Symbol"],
            {"qualified_name": "a.run"},
            {"line": 3, "note": texts[1], **FIXTURE_EVIDENCE},
        ),
        RelationshipData(
            "CALLS",
            ["Symbol"],
            {"qualified_name": "a.run"},
            ["Symbol"],
            {"qualified_name": "a.text2"},
            {"line": "seven", "args": ["", "x"], **FIXTURE_EVIDENCE},
        ),
    ]
    return StandardizedOutput(
        nodes,
        relationships,
        ToolExecutionMetadata(
            "fixture",
            "1",
            0,
            custom_metrics={"snapshot_id": snapshot, "analysis_status": "succeeded"},
        ),
    )


def read_set(directory):
    """Parse an import set as neo4j-admin reads it (RFC 4180 quoting, an empty
    unquoted field is absent, typed columns, arrays split on the delimiter)."""
    arguments = (directory / "import.args").read_text().split("\n")
    options = dict(a.split("=", 1) for a in arguments if "=" in a)
    delimiter = chr(int(options["--array-delimiter"][2:], 16))
    records = {"nodes": [], "relationships": []}
    for argument in arguments:
        if not argument.startswith(("--nodes=", "--relationships=")):
            continue
        kind, name = argument[2:].split("=", 1)
        with (directory / name).open(encoding="utf-8", newline="") as handle:
            text = handle.read()
        header, *rows = _rows(text)
        for row in rows:
            record = {}
            for (column, _), (value, quoted) in zip(header, row):
                if not quoted and value == "":
                    continue
                if column == ":LABEL":
                    record[column] = value.split(delimiter)
                elif column.startswith(":"):
                    record[column] = value
                else:
                    key, _, kind_name = column.partition(":")
                    record[key] = _value(value, kind_name, delimiter)
            records[kind].append(record)
    return records, options


def _rows(text):
    rows, row, field, quoted, i = [], [], [], False, 0
    in_quotes = False
    while i < len(text):
        c = text[i]
        if in_quotes:
            if c == '"' and text[i + 1 : i + 2] == '"':
                field.append('"')
                i += 1
            elif c == '"':
                in_quotes = False
            else:
                field.append(c)
        elif c == '"':
            in_quotes = quoted = True
        elif c == ",":
            row.append(("".join(field), quoted))
            field, quoted = [], False
        elif c == "\n":
            row.append(("".join(field), quoted))
            rows.append(row)
            row, field, quoted = [], [], False
        else:
            field.append(c)
        i += 1
    return rows


def _value(text, kind, delimiter):
    parse = {
        "string": str,
        "long": int,
        "double": float,
        "boolean": lambda x: x == "true",
    }[kind.removesuffix("[]")]
    if kind.endswith("[]"):
        return [parse(x) for x in text.split(delimiter)]
    return parse(text)


class ImportSetTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.directory, True)

    def test_every_value_reads_back_exactly(self):
        payload, _ = _prepare(edge_cases(), REPO, "bulk-v1")
        marker = {"repo_url": REPO, "snapshot_id": "bulk-v1", "status": "complete"}
        write_import_set(payload, marker, self.directory)
        records, options = read_set(self.directory)
        # A string array holds the unit separator, so another delimiter is used.
        self.assertNotEqual(options["--array-delimiter"], "U+001F")
        self.assertEqual(options["--multiline-fields"], "true")
        nodes = {r.get("qualified_name"): r for r in records["nodes"]}
        for node in payload["nodes"]:
            stored = dict(nodes[node["properties"]["qualified_name"]])
            self.assertEqual(sorted(stored.pop(":LABEL")), node["labels"])
            stored.pop(":ID")
            self.assertEqual(stored, node["properties"])
        snapshot = nodes.pop(None)
        self.assertEqual(snapshot[":LABEL"], ["AnalysisSnapshot"])
        self.assertEqual(snapshot["status"], "complete")
        ids = {r[":ID"]: r.get("qualified_name") for r in records["nodes"]}
        stored = sorted(
            (
                ids[r.pop(":START_ID")],
                ids[r.pop(":END_ID")],
                r.pop(":TYPE"),
                json.dumps(r, sort_keys=True),
            )
            for r in records["relationships"]
        )
        expected = sorted(
            (
                rel["source"],
                rel["target"],
                rel["type"],
                json.dumps(
                    {**rel["properties"], "_dt_edge_id": rel["edge_id"]}, sort_keys=True
                ),
            )
            for rel in payload["relationships"]
        )
        self.assertEqual(stored, expected)

    def test_a_property_keeps_one_type_per_file(self):
        payload, _ = _prepare(edge_cases(), REPO, "bulk-v1")
        write_import_set(payload, {"repo_url": REPO}, self.directory)
        headers = [
            path.read_text(encoding="utf-8").split("\n", 1)[0]
            for path in sorted(self.directory.glob("nodes-*.csv"))
        ]
        # "line" is a number on one node and text on others.
        self.assertTrue(any("line:long" in h for h in headers))
        self.assertTrue(any("line:string" in h for h in headers))
        self.assertFalse(any("line:long" in h and "line:string" in h for h in headers))

    def test_a_name_the_header_cannot_carry_is_unrepresentable(self):
        payload, _ = _prepare(edge_cases(), REPO, "bulk-v1")
        payload["nodes"][0]["properties"]["odd:name"] = "x"
        with self.assertRaises(Unrepresentable):
            write_import_set(payload, {"repo_url": REPO}, self.directory)

    def test_array_text_using_every_delimiter_is_unrepresentable(self):
        payload, _ = _prepare(edge_cases(), REPO, "bulk-v1")
        payload["nodes"][0]["properties"]["all"] = [
            "".join(chr(c) for c in range(1, 32))
        ]
        with self.assertRaises(Unrepresentable):
            write_import_set(payload, {"repo_url": REPO}, self.directory)

    def test_the_read_buffer_holds_the_longest_line(self):
        def buffer(payload):
            path = write_import_set(payload, {"repo_url": REPO}, self.directory)
            return [
                line
                for line in path.read_text().splitlines()
                if line.startswith("--read-buffer-size=")
            ]

        payload, _ = _prepare(edge_cases(), REPO, "bulk-v1")
        self.assertEqual(buffer(payload), ["--read-buffer-size=4m"])
        payload["relationships"][0]["properties"]["text"] = "é" * (3 << 20)
        # 6 MiB of UTF-8 on one line: a 13 MiB buffer.
        self.assertEqual(buffer(payload), ["--read-buffer-size=13m"])

    def test_the_command_comes_from_the_environment(self):
        self.assertIsNone(configured_command({}))
        self.assertTrue(automatic({}))
        off = {"DEEPTHOUGHT_NEO4J_BULK_IMPORT": "off"}
        self.assertIsNone(configured_command(off))
        self.assertFalse(automatic(off))
        self.assertEqual(
            configured_command(
                {"DEEPTHOUGHT_NEO4J_BULK_IMPORT": "tools/x.sh 'my store'"}
            ),
            ["tools/x.sh", "my store"],
        )


class ContainerLookupTests(unittest.TestCase):
    LISTED = (
        "aaa\t0.0.0.0:7702->7687/tcp, [::]:7702->7687/tcp\n"
        "bbb\t127.0.0.1:7704->7687/tcp, 7474/tcp\n"
        "ccc\t\n"
    )

    def lookup(self, host, port, listed=LISTED):
        done = subprocess.CompletedProcess([], 0, stdout=listed, stderr="")
        with (
            patch.object(bulk_import.shutil, "which", return_value="/usr/bin/docker"),
            patch.object(bulk_import.subprocess, "run", return_value=done),
        ):
            return docker_container(host, port)

    def test_the_container_publishing_the_bolt_port_is_found(self):
        self.assertEqual(self.lookup("127.0.0.1", 7702), "aaa")
        self.assertEqual(self.lookup("localhost", 7704), "bbb")
        self.assertEqual(self.lookup("::1", 7704), "bbb")

    def test_remote_unpublished_or_ambiguous_servers_are_not_guessed(self):
        self.assertIsNone(self.lookup("10.0.0.5", 7702))
        self.assertIsNone(self.lookup("127.0.0.1", 7687))
        self.assertIsNone(
            self.lookup("127.0.0.1", 7702, "aaa\t:7702->7687/tcp\nbbb\t:7702->7687/tcp")
        )

    def test_the_import_command_runs_this_module(self):
        command = docker_command("aaa")
        self.assertEqual(command[1:], ["-m", bulk_import.__name__, "docker", "aaa"])


IMAGE = os.environ.get("DEEPTHOUGHT_TEST_NEO4J_IMAGE")


@unittest.skipUnless(
    IMAGE and shutil.which("docker") and importlib.util.find_spec("neo4j"),
    "Docker, DEEPTHOUGHT_TEST_NEO4J_IMAGE and the neo4j extra required",
)
class BulkRoundTripTests(unittest.TestCase):
    """A real neo4j-admin import into a private container."""

    @classmethod
    def setUpClass(cls):
        cls.container = "deepthought-bulk-" + uuid4().hex[:12]
        # A fixed port: the import restarts the container, which would give
        # an ephemeral port mapping a new number.
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        started = subprocess.run(
            [
                "docker",
                "run",
                "-d",
                "--name",
                cls.container,
                "-p",
                f"127.0.0.1:{port}:7687",
                "-e",
                "NEO4J_AUTH=none",
                "-e",
                "NEO4J_server_memory_heap_max__size=512m",
                "-e",
                "NEO4J_server_memory_pagecache_size=128m",
                IMAGE,
            ],
            capture_output=True,
            text=True,
        )
        if started.returncode:
            raise unittest.SkipTest("Could not start Neo4j: " + started.stderr)
        cls.uri = f"bolt://127.0.0.1:{port}"
        cls.container_id = started.stdout.strip()

    @classmethod
    def tearDownClass(cls):
        subprocess.run(["docker", "rm", "-f", cls.container], capture_output=True)

    def test_published_graph_equals_the_prepared_payload(self):
        asyncio.run(self._round_trip(edge_cases(), bulk=True, again=True))

    def test_a_line_longer_than_the_default_read_buffer_is_loaded(self):
        # Source text in one property can exceed neo4j-admin's 4 MiB buffer.
        output = edge_cases()
        output.relationships[0].properties["text"] = "x = 1;\n" * 700_000
        asyncio.run(self._round_trip(output, bulk=True))

    def test_a_failed_import_falls_back_to_transactions_on_an_empty_store(self):
        written = bulk_import.write_import_set

        def broken(payload, marker, directory):
            path = written(payload, marker, directory)
            # A relationship to a node the import does not hold: neo4j-admin
            # fails after loading the nodes, leaving an unusable store.
            with open(Path(directory) / "relationships-0.csv", "a") as handle:
                handle.write('"0","999999","CALLS"\n')
            return path

        with patch.object(bulk_import, "write_import_set", broken):
            asyncio.run(self._round_trip(edge_cases(), bulk=False))

    async def _round_trip(self, output, *, bulk, again=False):
        from neo4j import AsyncGraphDatabase

        from deepthought.evaluation import _digest
        from deepthought.storage.graph.schema import setup_schema

        driver = AsyncGraphDatabase.driver(self.uri, auth=None)
        try:
            for _ in range(120):
                try:
                    await driver.verify_connectivity()
                    break
                except Exception:  # noqa: BLE001 -- still starting
                    await asyncio.sleep(1)
            async with driver.session() as session:
                await (await session.run("MATCH (n) DETACH DELETE n")).consume()
            await setup_schema(driver)
            # No command given: the writer finds the container serving the
            # database (any graph size here).
            environ = {
                k: v for k, v in os.environ.items() if k != bulk_import.ENVIRONMENT
            }
            with (
                patch.dict(os.environ, environ, clear=True),
                patch.object(bulk_import, "AUTO_RECORDS", 0),
            ):
                writer = GraphWriter(
                    driver, BatchConfig(bulk_import_timeout_seconds=600)
                )
                seen = {}
                stats = await writer.write(
                    output,
                    repo_url=REPO,
                    on_prepared=lambda payload, fingerprint: seen.update(
                        payload=payload, fingerprint=fingerprint
                    ),
                )
            self.assertEqual(writer._found[-1], self.container_id)
            self.assertEqual(stats.errors, [])
            self.assertEqual(stats.bulk_loaded, bulk)
            payload = seen["payload"]
            async with driver.session() as session:
                rows = await session.run(
                    "MATCH (n:GraphNode) RETURN labels(n) AS labels, properties(n) AS properties"
                )
                nodes = sorted(
                    [
                        _digest(
                            {
                                "labels": sorted(r["labels"]),
                                "properties": r["properties"],
                            }
                        )
                        async for r in rows
                    ]
                )
                rows = await session.run(
                    "MATCH (a:GraphNode)-[r]->(b) RETURN a.qualified_name AS source,"
                    "b.qualified_name AS target,type(r) AS type,properties(r) AS properties"
                )
                edges = sorted([_digest(dict(r)) async for r in rows])
                marker = await (
                    await session.run(
                        "MATCH (s:AnalysisSnapshot) RETURN properties(s) AS p"
                    )
                ).single()
                indexes = await (
                    await session.run(
                        "SHOW CONSTRAINTS YIELD name RETURN collect(name) AS names"
                    )
                ).single()
            self.assertEqual(nodes, sorted(_digest(row) for row in payload["nodes"]))
            self.assertEqual(
                edges,
                sorted(
                    _digest(
                        {
                            "source": row["source"],
                            "target": row["target"],
                            "type": row["type"],
                            "properties": {
                                **row["properties"],
                                "_dt_edge_id": row["edge_id"],
                            },
                        }
                    )
                    for row in payload["relationships"]
                ),
            )
            self.assertEqual(marker["p"]["status"], "complete")
            self.assertEqual(marker["p"]["content_hash"], seen["fingerprint"])
            self.assertIn("deepthought_node_identity", indexes["names"])
            if again:
                # The database is no longer empty: the next snapshot is
                # written through transactions beside the first.
                second = await writer.write(edge_cases("bulk-v2"), repo_url=REPO)
                self.assertEqual(second.errors, [])
                self.assertFalse(second.bulk_loaded)
        finally:
            await driver.close()


if __name__ == "__main__":
    unittest.main()
