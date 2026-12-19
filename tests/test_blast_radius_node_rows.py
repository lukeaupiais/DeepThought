"""Rows a snapshot read keeps per node: each node is read once."""

import asyncio
import unittest

from deepthought.query import blast_radius


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def __aiter__(self):
        self._it = iter(self._rows)
        return self

    async def __anext__(self):
        try:
            row = next(self._it)
        except StopIteration:
            raise StopAsyncIteration from None
        return _Record(row)


class _Record:
    def __init__(self, row):
        self._row = row

    def data(self):
        return dict(self._row)


class _Tx:
    """Answers ``UNWIND $ids`` reads from a fixed graph of callers."""

    def __init__(self, callers):
        self.callers = callers
        self.asked = []

    async def run(self, query, parameters):
        ids = parameters["ids"]
        self.asked.append(list(ids))
        node = "__node" in query
        rows = []
        for i in ids:
            for c in self.callers.get(i, ()):
                row = {"target": i, "caller": c}
                if node:
                    row["__node"] = i
                rows.append(row)
        if not node:
            rows.sort(key=lambda r: (r["target"], r["caller"]))
        return _Result(rows)


PER_NODE = (
    "UNWIND $ids AS id MATCH (t) WHERE elementId(t) = id "
    "MATCH (d)-[:CALLS]->(t) WITH t, d "
    "RETURN elementId(t) AS target, elementId(d) AS caller "
    "ORDER BY target, caller"
)


class NodeRowsTest(unittest.TestCase):
    def test_reads_that_answer_node_by_node_are_kept(self):
        form = blast_radius._node_form(PER_NODE)
        self.assertIsNotNone(form)
        # The node goes through every clause and comes back with the row.
        self.assertIn("WITH id, ", form["query"])
        self.assertIn("id AS __node", form["query"])
        self.assertEqual(form["order"], [("target", None), ("caller", None)])
        # Grouped by the node: still one node's rows.
        self.assertIsNotNone(
            blast_radius._node_form(
                "UNWIND $ids AS id MATCH (n) WHERE elementId(n) = id "
                "MATCH (n)-[:CONSUMES]->(c) "
                "RETURN elementId(n) AS id, collect(c.name) AS names"
            )
        )

    def test_reads_combining_nodes_are_not(self):
        for query in (
            # One count over every node.
            "UNWIND $ids AS id MATCH (n) WHERE elementId(n) = id "
            "MATCH (n)-->(c) RETURN count(c) AS k",
            # A limit over every node's rows.
            "UNWIND $ids AS id MATCH (n) WHERE elementId(n) = id "
            "MATCH (n)-->(c) RETURN c LIMIT 5",
            # Distinct rows across nodes once the node is dropped.
            "UNWIND $ids AS id MATCH (n) WHERE elementId(n) = id "
            "MATCH (n)-->(c) WITH DISTINCT c RETURN c.name AS name",
        ):
            self.assertIsNone(blast_radius._node_form(query), query)

    def test_each_node_is_read_once_and_rows_are_the_same(self):
        tx = _Tx({"a": ["x", "y"], "b": ["y"], "c": []})
        plain = asyncio.run(blast_radius._rows(tx, PER_NODE, ids=["b", "a"]))

        async def kept():
            token = blast_radius._SNAPSHOT_ROWS.set({})
            try:
                first = await blast_radius._rows(tx, PER_NODE, ids=["b", "a"])
                again = await blast_radius._rows(tx, PER_NODE, ids=["a", "c", "b"])
                return first, again
            finally:
                blast_radius._SNAPSHOT_ROWS.reset(token)

        tx.asked.clear()
        first, again = asyncio.run(kept())
        self.assertEqual(first, plain)
        self.assertEqual(
            again,
            [
                {"target": "a", "caller": "x"},
                {"target": "a", "caller": "y"},
                {"target": "b", "caller": "y"},
            ],
        )
        # The second read asks the database only for the node it lacks.
        self.assertEqual([sorted(x) for x in tx.asked], [["a", "b"], ["c"]])


if __name__ == "__main__":
    unittest.main()


class SnapshotCachedTest(unittest.TestCase):
    def test_reads_once_per_written_snapshot(self):
        marker = {"id": "m1", "hash": "h1"}

        class Tx:
            async def run(self, query, parameters=None, **kw):
                return _Result([dict(marker)])

        reads = []

        async def read():
            reads.append(1)
            await asyncio.sleep(0)
            return len(reads)

        async def main():
            tx = Tx()
            # Questions asked at once share one read.
            first = await asyncio.gather(
                *(
                    blast_radius.snapshot_cached(tx, "r-cache", "s", "facts", read)
                    for _ in range(3)
                )
            )
            again = await blast_radius.snapshot_cached(
                tx, "r-cache", "s", "facts", read
            )
            # Written again: a new marker, read afresh.
            marker["id"] = "m2"
            fresh = await blast_radius.snapshot_cached(
                tx, "r-cache", "s", "facts", read
            )
            return first, again, fresh

        first, again, fresh = asyncio.run(main())
        self.assertEqual(first, [1, 1, 1])
        self.assertEqual(again, 1)
        self.assertEqual(fresh, 2)

    def test_a_failed_read_is_not_kept(self):
        class Tx:
            async def run(self, query, parameters=None, **kw):
                return _Result([{"id": "m", "hash": "h"}])

        calls = []

        async def read():
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("closed")
            return "ok"

        async def main():
            with self.assertRaises(RuntimeError):
                await blast_radius.snapshot_cached(Tx(), "r-fail", "s", "f", read)
            return await blast_radius.snapshot_cached(Tx(), "r-fail", "s", "f", read)

        self.assertEqual(asyncio.run(main()), "ok")


class FrozenRowsTest(unittest.TestCase):
    def test_a_kept_row_handed_out_read_only_refuses_changes(self):
        row = blast_radius._frozen({"id": "a", "node": {"name": "x"}, "lines": [1]})
        with self.assertRaises(TypeError):
            row["id"] = "b"
        with self.assertRaises(TypeError):
            row["node"].pop("name")
        with self.assertRaises(TypeError):
            row["lines"].append(2)
        self.assertEqual({**row, "id": "b"}["id"], "b")
