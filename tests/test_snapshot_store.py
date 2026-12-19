"""Snapshot memories kept on disk between processes (``query.snapshot_store``)."""

import asyncio
import os
import pickle
import tempfile
import unittest
from unittest import mock

from deepthought.query import blast_radius as br
from deepthought.query import snapshot_store as store


class _Service:
    pass


class SnapshotStoreTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        patcher = mock.patch.dict(
            os.environ, {"DEEPTHOUGHT_SNAPSHOT_STORE": self.folder}
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.memory = {}
        memories = mock.patch.dict(
            store._MEMORIES,
            {
                "test": (
                    lambda service, repo, snap, marker: dict(
                        self.memory.get(service, {})
                    ),
                    lambda service, repo, snap, marker, held: self.memory.setdefault(
                        service, {}
                    ).update(held),
                )
            },
            clear=True,
        )
        memories.start()
        self.addCleanup(memories.stop)
        self.marker = ("m1", "h1")

        async def identity(service, repo, snap):
            return f"{repo}-{snap}-{self.marker[0]}.pickle", self.marker

        patched = mock.patch.object(store, "_identity", identity)
        patched.start()
        self.addCleanup(patched.stop)

    def _session(self, fill=None):
        async def run():
            service = _Service()
            await store.warm(service, "repo", "s1")
            got = dict(self.memory.get(service, {}))
            if fill:
                self.memory.setdefault(service, {}).update(fill)
                await store.flush(service)
            return got

        return asyncio.run(run())

    def test_a_new_process_reads_what_the_last_one_kept(self):
        self.assertEqual(self._session({"node": ["row"]}), {})
        self.assertEqual(self._session(), {"node": ["row"]})

    def test_a_snapshot_written_again_reads_nothing_old(self):
        self._session({"node": ["row"]})
        self.marker = ("m2", "h2")
        self.assertEqual(self._session(), {})

    def test_off_keeps_nothing(self):
        with mock.patch.dict(os.environ, {"DEEPTHOUGHT_SNAPSHOT_STORE": "off"}):
            self._session({"node": ["row"]})
            self.assertEqual(os.listdir(self.folder), [])

    def test_a_broken_file_costs_time_not_an_answer(self):
        self._session({"node": ["row"]})
        (name,) = os.listdir(self.folder)
        with open(os.path.join(self.folder, name), "wb") as f:
            f.write(b"not a pickle")
        self.assertEqual(self._session(), {})

    def test_only_the_newest_files_are_kept(self):
        for i in range(store.KEPT_FILES + 2):
            self.marker = (f"m{i}", "h")
            self._session({"node": [i]})
        self.assertEqual(len(os.listdir(self.folder)), store.KEPT_FILES)


class SentinelTest(unittest.TestCase):
    def test_a_missing_line_reads_back_as_missing(self):
        self.assertIs(pickle.loads(pickle.dumps(br._NO_LINE)), br._NO_LINE)


class SnapshotFactsTest(unittest.TestCase):
    def test_facts_read_once_come_back_as_read(self):
        marker = ("m", "h")
        key = ("repo-" + os.urandom(4).hex(), "s1")

        async def run():
            loop = asyncio.get_running_loop()
            done = loop.create_future()
            done.set_result(frozenset({"a"}))
            running = loop.create_future()
            br._SNAPSHOT_CACHE[(*key, *marker, "types")] = done
            br._SNAPSHOT_CACHE[(*key, *marker, "walk")] = running
            held = br._export_cached(None, *key, marker)
            for name in ("types", "walk"):
                br._SNAPSHOT_CACHE.pop((*key, *marker, name))
            br._restore_cached(None, *key, marker, held)
            restored = br._SNAPSHOT_CACHE.pop((*key, *marker, "types"))
            return held, await restored

        held, restored = asyncio.run(run())
        self.assertEqual(held, {"types": frozenset({"a"})})
        self.assertEqual(restored, frozenset({"a"}))
