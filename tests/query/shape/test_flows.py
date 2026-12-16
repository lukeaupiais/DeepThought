"""Flows and their signatures (``deepthought.query.shape``)."""

import asyncio
import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

from deepthought.query.shape.cards import cards_text
from deepthought.query.shape.flows import (
    Processes,
    _instances,
    _reach,
    build_cards,
    select,
    signature,
)

from test_call_facts import _run
from test_incremental import run_module

READY = all(
    importlib.util.find_spec(name)
    for name in ("neo4j", "tree_sitter", "tree_sitter_python")
) and os.environ.get("DEEPTHOUGHT_NEO4J_URI")


def _fact(how, target, kinds=(), line=1, **extra):
    row = {
        "how": how,
        "target": target,
        "kinds": list(kinds),
        "file": "app/service.py",
        "line": line,
        "within": "handle",
        "evidence": "resolved",
        "decides": None,
        "handling": None,
        "reason": None,
    }
    row.update(extra)
    return row


ENTRY = {
    "id": "h",
    "contract_id": "c",
    "name": "handle",
    "file": "app/service.py",
    "line": 10,
    "how": "HANDLES",
    "at": 9,
    "evidence": "pattern_matched",
    "contract": "GET /items/{id}",
    "kinds": ["HttpRoute"],
}


class BuildCardsTests(unittest.TestCase):
    def cards(self, facts, roots=None, **options):
        reach = {"h": {"h": 0, "load": 1}}
        reach.update(options.pop("reach", {}))
        return build_cards(
            [ENTRY],
            roots or {},
            reach,
            facts,
            options.pop("carries", {}),
            options.pop("users", {}),
            set(),
            options.pop("left", {}),
        )

    def test_a_flow_collects_what_its_declarations_do(self):
        (card,) = self.cards(
            {
                "load": [
                    _fact("READS", "items", ["DbTable"]),
                    _fact("READS_COLUMN", "items.price", ["DbColumn"]),
                    _fact("HAS_UNRESOLVED_CALL", "QueryRow", reason="scip_external"),
                    _fact("HAS_UNRESOLVED_CALL", "fn", reason="receiver_type_unknown"),
                ],
                "h": [
                    _fact(
                        "CALLS",
                        "load",
                        decides="failure:stops",
                        handling="returns nothing (silent)",
                    ),
                    _fact("PUBLISHES", "price-changed", ["MessageDestination"]),
                ],
            },
            carries={
                ("h", "c"): [
                    {
                        "direction": "response",
                        "target": "Item",
                        "file": "app/service.py",
                        "line": 9,
                        "evidence": "resolved",
                    }
                ]
            },
        )
        self.assertEqual(card["start"]["how"], "handles")
        self.assertEqual([e["what"] for e in card["reads"]], ["items", "items.price"])
        self.assertEqual(card["checks"][0]["decides"], "failure:stops")
        self.assertEqual([e["what"] for e in card["sends"]], ["price-changed"])
        self.assertEqual([e["what"] for e in card["answers"]], ["Item"])
        # A call into a library is not blind; one nothing resolved is.
        self.assertEqual([e["what"] for e in card["blind"]], ["fn"])
        self.assertEqual(card["runs"], 2)

    def test_the_same_check_through_an_interface_counts_once(self):
        both = [
            _fact("CALLS", "Store.Load", decides="failure:stops", line=32),
            _fact("CALLS", "sqlStore.Load", decides="failure:stops", line=32),
        ]
        (card,) = self.cards({"h": both})
        self.assertEqual(len(card["checks"]), 1)

    def test_flows_join_through_contracts_and_data(self):
        roots = {"r": ("reprice", "jobs/reprice.py", 3)}
        cards = self.cards(
            {
                "load": [_fact("READS_COLUMN", "items.price", ["DbColumn"])],
                "r": [
                    _fact("WRITES_COLUMN", "items.price", ["DbColumn"]),
                    _fact("REQUESTS", "GET /items/{id}", ["HttpRoute"]),
                ],
            },
            roots=roots,
            reach={"r": {"r": 0}},
        )
        reprice = next(c for c in cards if c["flow"] == "reprice")
        self.assertEqual(reprice["start"]["how"], "no known caller")
        self.assertEqual(reprice["id"], "jobs/reprice.py:reprice")
        self.assertEqual(reprice["continues_in"], ["GET /items/{id}"])
        self.assertEqual(reprice["shares_data_with"], ["GET /items/{id}"])

    def test_signature_leaves_places_out(self):
        (one,) = self.cards({"load": [_fact("READS", "items", ["DbTable"], line=5)]})
        (two,) = self.cards({"load": [_fact("READS", "items", ["DbTable"], line=50)]})
        self.assertEqual(signature(one), signature(two))
        self.assertEqual(signature(one), {"reads DbTable items"})

    def test_select_keeps_matching_flows_and_counts_all(self):
        result = {
            "flows": self.cards(
                {},
                roots={"r": ("reprice", "jobs/reprice.py", 3)},
                reach={"r": {"r": 0}},
            )
        }
        kept = select(result, "reprice")
        self.assertEqual([c["flow"] for c in kept["flows"]], ["reprice"])
        self.assertEqual(kept["flows_in_total"], 2)
        self.assertIs(select(result, None), result)


class ProcessesTests(unittest.TestCase):
    def test_code_runs_in_its_component_and_what_it_requires(self):
        processes = Processes(
            {"a/x.go": "a", "b/y.go": "b", "lib/z.go": "lib"},
            {"a": {"a", "lib"}, "b": {"b", "lib"}, "lib": {"lib"}},
        )
        self.assertTrue(processes.runs_in("a", "lib/z.go"))
        self.assertFalse(processes.runs_in("a", "b/y.go"))
        # A library's code runs in the application that requires it.
        self.assertTrue(processes.runs_in("lib", "a/x.go"))
        # Undeclared files bound nothing.
        self.assertTrue(processes.runs_in("a", "scripts/run.go"))
        self.assertTrue(processes.runs_in(None, "b/y.go"))


class CardsTextTests(unittest.TestCase):
    def test_text_folds_columns_and_passed_back_failures(self):
        card = build_cards(
            [ENTRY],
            {},
            {"h": {"h": 0}},
            {
                "h": [
                    _fact("READS", "items", ["DbTable"]),
                    _fact("READS_COLUMN", "items.price", ["DbColumn"]),
                    _fact(
                        "CALLS",
                        "load",
                        decides="failure:stops",
                        handling="returns the error",
                        line=4,
                    ),
                    _fact("CALLS", "allowed", decides="answer:stops", line=3),
                ]
            },
            {},
            {},
            set(),
            {"h": 2},
        )
        text = cards_text({"flows": card})
        self.assertIn("table items (columns price)", text)
        self.assertIn("allowed answers, then the flow stops", text)
        self.assertIn("1 more failures only handed back to the caller", text)
        self.assertIn("2 calls into code built for another process not followed", text)
        self.assertIn(
            "load fails or gives nothing", cards_text({"flows": card}, full=True)
        )


SOURCES = {
    "app.py": (
        "import sqlite3\n\nfrom flask import Flask\n\napp = Flask(__name__)\n\n\n"
        "def db():\n    return sqlite3.connect('shop.db')\n\n\n"
        "def load(conn, key):\n"
        "    return conn.execute('SELECT name, price FROM items WHERE id = ?', (key,)).fetchone()\n\n\n"
        "@app.route('/items/<key>')\n"
        "def show(key):\n    item = load(db(), key)\n    if item is None:\n"
        "        return None\n    return item\n\n\n"
        "def reprice(conn):\n    conn.execute('UPDATE items SET price = 0')\n"
    ),
    "schema.sql": "CREATE TABLE items (id TEXT PRIMARY KEY, name TEXT, price INTEGER);\n",
}


@unittest.skipUnless(
    READY, "Explicit isolated Neo4j settings and neo4j, python extras required"
)
class FlowsOnAStoredGraphTests(unittest.TestCase):
    def test_flows_of_an_indexed_workspace(self):
        repo = "https://github.com/deepthought-flows/" + uuid4().hex
        self.addCleanup(
            lambda: asyncio.run(
                _run("MATCH (n {repo_url:$repo}) DETACH DELETE n", repo)
            )
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, text in SOURCES.items():
                (root / name).write_text(text)
            indexed = run_module(
                "deepthought.apps.graph_cli",
                "index",
                str(root),
                "--repository-id",
                repo,
                "--language",
                "python",
            )
            self.assertEqual(indexed.returncode, 0, indexed.stderr)
            snapshot = json.loads(indexed.stdout)["snapshot_id"]
        found = run_module(
            "deepthought.apps.graph_cli",
            "flows",
            "--repository-id",
            repo,
            "--snapshot",
            snapshot,
            "--format",
            "json",
        )
        self.assertEqual(found.returncode, 0, found.stderr)
        flows = {c["flow"]: c for c in json.loads(found.stdout)["flows"]}
        self.assertEqual(set(flows), {"GET /items/{var}", "reprice"})
        show = flows["GET /items/{var}"]
        self.assertEqual(show["start"]["by"], "show")
        self.assertIn("items.price", {e["what"] for e in show["reads"]})
        self.assertEqual([e["what"] for e in show["checks"]], ["load"])
        reprice = flows["reprice"]
        self.assertEqual(reprice["start"]["how"], "no known caller")
        self.assertIn("items.price", {e["what"] for e in reprice["writes"]})
        self.assertEqual(reprice["shares_data_with"], ["GET /items/{var}"])


class InstantiationTests(unittest.TestCase):
    def test_a_walk_through_generic_code_keeps_its_instantiation(self):
        # route -> decorator[Cancel] -> decorator.base.Handle, which one
        # declaration of the decorator calls for every instantiation.
        callees = {
            "route": [("decorator", ("|Cancel",))],
            "decorator": [
                ("cancel", ("Cancel|",)),
                ("book", ("Book|",)),
                ("log", ()),
            ],
        }
        info = {
            n: (n, f"app/{n}.go", 1)
            for n in ("route", "decorator", "cancel", "book", "log")
        }
        reach, _, _ = _reach(["route"], callees, info, Processes({}, {}), 12, 100)
        self.assertEqual(set(reach["route"]), {"route", "decorator", "cancel", "log"})
        # Entered with an unknown instantiation, every one is possible.
        reach, _, _ = _reach(["decorator"], callees, info, Processes({}, {}), 12, 100)
        self.assertEqual(
            set(reach["decorator"]), {"decorator", "cancel", "book", "log"}
        )

    def test_instances(self):
        self.assertEqual(_instances((), "A"), {None})
        self.assertEqual(_instances(("A|", "B|"), "A"), {None})
        self.assertIsNone(_instances(("B|",), "A"))
        self.assertEqual(_instances(("|A", "|B"), None), {"A", "B"})
