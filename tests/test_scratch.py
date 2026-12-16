"""Scratch directories marked with their owner (deepthought.common.scratch)."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

from deepthought.common import scratch


class AbandonedScratchTests(unittest.TestCase):
    def test_removes_directories_whose_owner_ended(self):
        with tempfile.TemporaryDirectory() as base:
            base = Path(base)
            ended = subprocess.run(
                [sys.executable, "-c", "import os; print(os.getpid())"],
                capture_output=True,
                text=True,
                check=True,
            )
            dead = base / "deepthought-scip-dead"
            dead.mkdir()
            (dead / scratch.OWNER).write_text(
                json.dumps({"pid": int(ended.stdout), "started": "1"})
            )
            live = base / "deepthought-scip-live"
            live.mkdir()
            (live / scratch.OWNER).write_text(
                json.dumps(
                    {"pid": os.getpid(), "started": scratch._started(os.getpid())}
                )
            )
            old = base / "deepthought-gomod-old"
            old.mkdir()
            recent = base / "deepthought-gomod-recent"
            recent.mkdir()
            other = base / "someone-else"
            other.mkdir()
            day = time.time() - scratch.UNMARKED_AGE_SECONDS - 60
            os.utime(old, (day, day))
            removed = scratch.remove_abandoned(base)
            self.assertEqual(sorted(removed), sorted([str(dead), str(old)]))
            self.assertTrue(live.is_dir() and recent.is_dir() and other.is_dir())

    def test_temporary_directory_is_marked_and_removed(self):
        with scratch.temporary_directory("deepthought-test-") as directory:
            owner = json.loads((Path(directory) / scratch.OWNER).read_text())
            self.assertEqual(owner["pid"], os.getpid())
            self.assertEqual(scratch.remove_abandoned(Path(directory).parent, 0), [])
            self.assertTrue(Path(directory).is_dir())
        self.assertFalse(Path(directory).exists())


if __name__ == "__main__":
    unittest.main()
