"""Flows and their signatures (``deepthought.query.shape``)."""

import asyncio
import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

from deepthought.query.shape.cards import card_text, cards_text
from deepthought.query.shape.flows import build_cards, select, signature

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
            options.pop("truncated", set()),
            options.pop("left", {}),
            options.pop("before", None),
        )

    def test_a_route_runs_its_middleware_before_the_handler(self):
        auth = _fact("CALLS", "verify", line=3, decides="answer:stops")
        (card,) = self.cards(
            {"check": [auth]},
            reach={"guard": {"guard": [], "check": [3]}},
            before={("h", "c"): ["guard"]},
            truncated={"guard"},
            left={"guard": 2},
        )
        self.assertEqual(card["runs"], 4)
        self.assertEqual([c["what"] for c in card["checks"]], ["verify"])
        # The middleware's walk counts toward the flow's own.
        self.assertFalse(card["complete"])
        self.assertEqual(card["left_process"], 2)

    def test_middleware_of_another_contract_is_not_run(self):
        (card,) = self.cards(
            {"check": [_fact("CALLS", "verify", decides="answer:stops")]},
            reach={"guard": {"guard": [], "check": [3]}},
            before={("h", "other"): ["guard"]},
        )
        self.assertEqual(card["runs"], 2)
        self.assertEqual(card["checks"], [])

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

    def test_the_written_call_stands_for_its_resolved_implementations(self):
        written = _fact("CALLS", "Store.Load", decides="failure:stops", line=5)
        resolved = _fact(
            "CALLS", "sqlStore.Load", decides="failure:stops", line=5, dispatch="vta"
        )
        for rows in ([resolved, written], [written, resolved]):
            (card,) = self.cards({"h": rows})
            self.assertEqual([e["what"] for e in card["checks"]], ["Store.Load"])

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


class ValueCheckTests(unittest.TestCase):
    def test_values_one_condition_tests_are_checks_on_one_line(self):
        card = build_cards(
            [ENTRY],
            {},
            {"h": {"h": []}},
            {
                "h": [
                    _fact(
                        "READS_FIELD", "Item.owner_id", decides="answer:stops", line=5
                    ),
                    _fact("READS_FIELD", "User.id", decides="answer:stops", line=5),
                    _fact("READS_VALUE", "settings.DEBUG", decides="answer", line=8),
                ]
            },
            {},
            {},
            set(),
        )[0]
        self.assertEqual(
            [(e["what"], e["link"]) for e in card["checks"]],
            [
                ("Item.owner_id", "READS_FIELD"),
                ("User.id", "READS_FIELD"),
                ("settings.DEBUG", "READS_VALUE"),
            ],
        )
        self.assertIn("checks Item.owner_id answer:stops", signature(card))
        text = card_text(card)
        self.assertIn(
            "values Item.owner_id, User.id are tested, then the flow stops", text
        )
        self.assertIn("value settings.DEBUG is tested, then the flow branches", text)


class LibraryCheckTests(unittest.TestCase):
    def test_a_branch_on_a_library_call_is_a_check_with_its_stop(self):
        stop = 'raise HTTPException(status_code=404, detail="Item not found")'
        card = build_cards(
            [ENTRY],
            {},
            {"h": {"h": []}},
            {
                "h": [
                    _fact(
                        "HAS_UNRESOLVED_CALL",
                        "session.get",
                        reason="scip_external",
                        decides="answer:stops",
                        stops_with=stop,
                        line=4,
                    ),
                    _fact("HAS_UNRESOLVED_CALL", "json.dumps", reason="scip_external"),
                ]
            },
            {},
            {},
            set(),
        )[0]
        self.assertEqual([e["what"] for e in card["checks"]], ["session.get"])
        self.assertEqual(card["blind"], [])
        self.assertIn(f"checks session.get answer:stops {stop}", signature(card))
        self.assertIn(f"then the flow stops: {stop}", card_text(card))


class PassedBackTests(unittest.TestCase):
    def test_a_failure_handed_back_as_held_is_counted_not_listed(self):
        def check(stop):
            return _fact("CALLS", "load", decides="failure:stops", stops_with=stop)

        card = build_cards(
            [ENTRY],
            {},
            {"h": {"h": []}},
            {
                "h": [
                    dict(check("return nil, err"), line=3),
                    dict(check("throw e;"), line=4),
                    dict(check('return nil, errors.New("closed")'), line=5),
                    dict(check("return"), line=6),
                ]
            },
            {},
            {},
            set(),
        )[0]
        text = card_text(card)
        self.assertIn("2 more failures only handed back", text)
        self.assertIn('errors.New("closed")', text)
        self.assertIn("stops: return  (", text)


class PayloadKeyTests(unittest.TestCase):
    def test_a_sends_keys_are_part_of_its_shape(self):
        def card(keys):
            return build_cards(
                [ENTRY],
                {},
                {"h": {"h": []}},
                {
                    "h": [
                        _fact(
                            "PUBLISHES",
                            "price-changed",
                            ["MessageDestination"],
                            payload_keys=keys,
                        )
                    ]
                },
                {},
                {},
                set(),
            )[0]

        before, after = card(["id"]), card(["id", "price"])
        self.assertNotEqual(signature(before), signature(after))
        self.assertIn("price-changed (keys id, price)", card_text(after))


class FunctionLiteralTests(unittest.TestCase):
    def test_a_call_running_a_literal_of_code_in_the_flow_is_not_blind(self):
        def blind(holders):
            card = build_cards(
                [ENTRY],
                {},
                {"h": {"h": [], "repo": []}},
                {
                    "repo": [
                        _fact(
                            "HAS_UNRESOLVED_CALL",
                            "updateFn",
                            ["UnresolvedCall"],
                            reason="scip_target_not_declaration",
                            literal_in=holders,
                        )
                    ]
                },
                {},
                {},
                set(),
            )[0]
            return [e["what"] for e in card["blind"]]

        # The literal is written in the handler the flow starts from (the
        # call graph also lists another caller's literal).
        self.assertEqual(blind(["h", "other"]), [])
        # Written in setup code the flow never runs: still a blind spot.
        self.assertEqual(blind(["setup"]), ["updateFn"])
        self.assertEqual(blind(None), ["updateFn"])


class LinkedAfterAllTests(unittest.TestCase):
    def test_a_site_a_call_graph_linked_is_not_blind(self):
        import asyncio

        from deepthought.query.shape.flows import _drop_linked

        async def read(query, **params):
            return [{"id": "d", "sites": ["s1"]}]

        facts = {
            "d": [
                _fact("HAS_UNRESOLVED_CALL", "(…).get", call_id="s1"),
                _fact("HAS_UNRESOLVED_CALL", "callback", call_id="s2"),
                _fact("WRITES", "items", call_id=None),
            ]
        }
        asyncio.run(_drop_linked(read, ["d"], facts))
        self.assertEqual([r["target"] for r in facts["d"]], ["callback", "items"])


class SetupLiteralTests(unittest.TestCase):
    def test_a_callback_set_up_elsewhere_shows_its_own_facts(self):
        def card(literal_facts):
            return build_cards(
                [ENTRY],
                {},
                {"h": {"h": []}},
                {
                    "h": [
                        _fact(
                            "HAS_UNRESOLVED_CALL",
                            "onError",
                            ["UnresolvedCall"],
                            reason="scip_target_not_declaration",
                            literal_in=["setup"],
                            literal_facts=literal_facts,
                        )
                    ]
                },
                {},
                {},
                set(),
            )[0]

        shown = card([_fact("WRITES", "audit_log", ["DbTable"], line=12)])
        self.assertEqual(shown["blind"], [])
        self.assertEqual([e["what"] for e in shown["writes"]], ["audit_log"])
        # Lines unknown: still a blind spot.
        self.assertEqual([e["what"] for e in card(None)["blind"]], ["onError"])


class EmptyFieldTests(unittest.TestCase):
    """A call through a function field nothing fills runs nothing."""

    FIELDS = {
        # Never written, every write known.
        "never": {"complete": True, "writes": [], "copies": []},
        # Written only by copying ``never``, at the same place.
        "copy": {
            "complete": True,
            "writes": [{"file_path": "a.go", "line": 9, "sites": 1}],
            "copies": [{"file_path": "a.go", "line": 9, "sites": 1, "source": "never"}],
        },
        # Written with a value.
        "set": {
            "complete": True,
            "writes": [{"file_path": "a.go", "line": 3, "sites": 1}],
            "copies": [],
        },
        # Copied from ``set``.
        "copy_set": {
            "complete": True,
            "writes": [{"file_path": "a.go", "line": 5, "sites": 1}],
            "copies": [{"file_path": "a.go", "line": 5, "sites": 1, "source": "set"}],
        },
        # Writes not all known (written positionally, or its address taken).
        "unsure": {"complete": None, "writes": [], "copies": []},
        # A write the index places nowhere.
        "nowhere": {
            "complete": True,
            "writes": [{"file_path": "a.go", "line": None, "sites": 1}],
            "copies": [],
        },
    }

    async def read(self, query, **params):
        if "WRITES_FIELD" in query:
            return [{"id": i, **self.FIELDS[i]} for i in params["ids"]]
        return [
            {"id": "d", "line": 4, "name": "S.mws", "field": f}
            for f in ("never", "copy", "set", "copy_set", "unsure", "nowhere")
            if f in self.reads
        ]

    def test_empty_fields(self):
        from deepthought.query.shape.flows import _empty_fields

        empty = asyncio.run(_empty_fields(self.read, set(self.FIELDS)))
        self.assertEqual(empty, {"never", "copy"})

    def run_nothing(self, fields, **extra):
        from deepthought.query.shape.flows import _runs_nothing

        self.reads = fields
        row = _fact(
            "HAS_UNRESOLVED_CALL",
            "m",
            ["UnresolvedCall"],
            **{"callee_read_line": 4, "callee_read_name": "mws", **extra},
        )
        asyncio.run(_runs_nothing(self.read, {"d": [row]}))
        return bool(row.get("runs_nothing"))

    def test_runs_nothing(self):
        self.assertTrue(self.run_nothing({"never"}))
        self.assertTrue(self.run_nothing({"copy"}))
        self.assertFalse(self.run_nothing({"set"}))
        self.assertFalse(self.run_nothing({"unsure"}))
        # Two reads of the name on that line: which one is called is unknown.
        self.assertFalse(self.run_nothing({"never", "copy"}))
        self.assertFalse(self.run_nothing({"never"}, callee_read_line=5))


class NullWriteTests(EmptyFieldTests):
    FIELDS = {
        **EmptyFieldTests.FIELDS,
        # Assigned None, at both of its sites.
        "nulls": {
            "complete": True,
            "writes": [{"file_path": "a.py", "line": 4, "sites": 2, "empty_sites": 2}],
            "copies": [],
        },
        # Assigned None at one of two sites.
        "some": {
            "complete": True,
            "writes": [{"file_path": "a.py", "line": 4, "sites": 2, "empty_sites": 1}],
            "copies": [],
        },
    }

    def test_empty_fields(self):
        from deepthought.query.shape.flows import _empty_fields

        empty = asyncio.run(_empty_fields(self.read, set(self.FIELDS)))
        self.assertEqual(empty, {"never", "copy", "nulls"})


class _Result:
    def __init__(self, rows):
        self.rows = rows

    def __aiter__(self):
        async def records():
            for row in self.rows:
                yield type("Record", (), {"data": lambda self, r=row: dict(r)})()

        return records()


class _Tx:
    """Answers the complete marker of a snapshot and nothing else, counting
    the other reads."""

    def __init__(self, complete=True):
        self.complete = complete
        self.reads = 0

    async def run(self, query, parameters=None):
        if "AnalysisSnapshot" in query:
            return _Result([{"id": "m", "hash": "h"}] if self.complete else [])
        self.reads += 1
        return _Result([])


class SnapshotFlowsOnceTests(unittest.TestCase):
    def test_a_complete_snapshot_is_walked_once(self):
        from deepthought.query.shape.flows import flow_cards, snapshot_reader

        async def twice(tx):
            repo = "https://example.com/" + uuid4().hex
            first = await flow_cards(snapshot_reader(tx, repo, "s1"))
            reads = tx.reads
            second = await flow_cards(snapshot_reader(tx, repo, "s1"))
            return first, second, reads

        tx = _Tx()
        first, second, reads = asyncio.run(twice(tx))
        self.assertIs(first, second)
        self.assertGreater(reads, 0)
        self.assertEqual(tx.reads, reads)

    def test_a_snapshot_not_complete_is_walked_every_time(self):
        from deepthought.query.shape.flows import flow_cards, snapshot_reader

        async def twice(tx):
            repo = "https://example.com/" + uuid4().hex
            await flow_cards(snapshot_reader(tx, repo, "s1"))
            reads = tx.reads
            await flow_cards(snapshot_reader(tx, repo, "s1"))
            return reads

        tx = _Tx(complete=False)
        reads = asyncio.run(twice(tx))
        self.assertEqual(tx.reads, 2 * reads)


class OverlayReaderTests(unittest.TestCase):
    """A checkout asks only about what its layer can change; the rest is
    the snapshot's."""

    def test_only_changed_nodes_keys_and_paths_are_asked_of_the_checkout(self):
        from deepthought.query.shape.walk import OverlayReader, per_node

        query = per_node("MATCH (d) WHERE elementId(d) IN $ids RETURN d", "ids", "id")
        keyed = per_node(
            "MATCH (m) WHERE m.qualified_name IN $names RETURN m",
            "names",
            "key",
            "key",
        )
        pathed = per_node(
            "MATCH (f:File) WHERE f.path IN $files RETURN f", "files", "path", "path"
        )
        asked = []

        async def base(q, **parameters):
            asked.append(("base", q, parameters))
            return [{"from": "base"}]

        class Plan(OverlayReader):
            async def _run(self, q, parameters):
                asked.append(("plan", q, parameters))
                return [{"from": "plan"}]

        read = Plan(None, {}, base, {"b"}, {"pkg.f"}, structure=False)
        rows = asyncio.run(read(query, ids=["a", "b", "c"], links=["CALLS"]))
        self.assertEqual(rows, [{"from": "base"}, {"from": "plan"}])
        self.assertEqual(
            asked,
            [
                ("base", query, {"ids": ["a", "c"], "links": ["CALLS"]}),
                ("plan", query, {"ids": ["b"], "links": ["CALLS"]}),
            ],
        )
        asked.clear()
        asyncio.run(read(keyed, names=["pkg.f", "pkg.g"]))
        self.assertEqual(
            [(side, p) for side, _, p in asked],
            [("base", {"names": ["pkg.g"]}), ("plan", {"names": ["pkg.f"]})],
        )
        asked.clear()
        asyncio.run(read(pathed, files=["a.py"]))
        self.assertEqual([side for side, _, _ in asked], ["base"])
        asked.clear()
        read.structure = True
        asyncio.run(read(pathed, files=["a.py"]))
        self.assertEqual([side for side, _, _ in asked], ["plan"])

    def test_snapshot_rows_are_read_once_per_node_and_copied(self):
        from deepthought.query.shape.flows import snapshot_reader
        from deepthought.query.shape.walk import per_node

        query = per_node("MATCH (d) WHERE elementId(d) IN $ids RETURN d", "ids", "id")

        class Tx(_Tx):
            def __init__(self):
                super().__init__()
                self.asked = []

            async def run(self, q, parameters=None):
                if "AnalysisSnapshot" in q:
                    return await super().run(q, parameters)
                self.asked.append(sorted(parameters["ids"]))
                return _Result([{"id": i, "n": i} for i in parameters["ids"]])

        async def go(tx):
            read = snapshot_reader(tx, "https://example.com/" + uuid4().hex, "s1")
            first = await read(query, ids=["a", "b"])
            first[0]["marked"] = True
            second = await read(query, ids=["b", "a", "c"])
            return second

        tx = Tx()
        second = asyncio.run(go(tx))
        self.assertEqual(tx.asked, [["a", "b"], ["c"]])
        self.assertEqual(
            second,
            [{"id": "b", "n": "b"}, {"id": "a", "n": "a"}, {"id": "c", "n": "c"}],
        )
