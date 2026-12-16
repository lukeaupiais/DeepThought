"""Memory this process and the programs it starts may still use."""

import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest import mock

from deepthought.common import memory


class MemoryTest(unittest.TestCase):
    def test_resident_memory_is_read_here(self):
        resident = memory.resident_bytes(os.getpid())
        if resident is not None:
            self.assertGreater(resident, 0)
        self.assertIsNone(memory.resident_bytes(-1))

    def test_available_memory_is_read_here(self):
        available = memory.available_memory()
        if available is not None:
            self.assertGreater(available, 0)

    def test_memory_in_swap_is_not_available(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root)
        meminfo = root / "meminfo"
        meminfo.write_text(
            "MemTotal:       15000000 kB\n"
            "MemAvailable:    5000000 kB\n"
            "SwapTotal:       8000000 kB\n"
            "SwapFree:        5000000 kB\n"
        )
        with mock.patch.object(memory, "_cgroup_v1_room", return_value=None):
            free = memory.available_memory(meminfo)
            waiting = memory.available_memory(meminfo, swap=False)
        # 3 GB in swap is memory the programs take back as they run; left
        # out, the caller counts it only for processes that will run.
        if not Path("/sys/fs/cgroup/memory.max").exists():
            self.assertEqual(free, 2_000_000 * 1024)
            self.assertEqual(waiting, 5_000_000 * 1024)
        else:
            self.assertLessEqual(free, 2_000_000 * 1024)
            self.assertLessEqual(waiting, 5_000_000 * 1024)
        self.assertGreaterEqual(memory.swapped_bytes(os.getpid()), 0)

    def test_a_cgroup_v1_limit_bounds_the_memory_available(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root)
        (root / "cgroup").write_text("5:cpu:/\n4:memory:/box/shell\n0::/\n")
        limits = root / "memory" / "box" / "shell"
        limits.mkdir(parents=True)
        (limits / "memory.limit_in_bytes").write_text("14000\n")
        (limits / "memory.usage_in_bytes").write_text("12000\n")
        # Page cache, active or not, is room: the kernel reclaims it.
        (limits / "memory.stat").write_text(
            "total_cache 7000\ntotal_active_file 3000\ntotal_inactive_file 4000\n"
            "total_rss 4500\ntotal_shmem 0\ntotal_mapped_file 500\n"
        )
        room = memory._cgroup_v1_room(root / "cgroup", root / "memory")
        self.assertEqual(room, 9000)
        (limits / "memory.limit_in_bytes").write_text("9223372036854771712\n")
        self.assertIsNone(memory._cgroup_v1_room(root / "cgroup", root / "memory"))


if __name__ == "__main__":
    unittest.main()
