import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from deepthought.common import memory
from deepthought.common.memory import heavy_program, heavy_programs_running

SOURCE = str(Path(__file__).resolve().parents[1] / "src")


class HeavyProgramTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory, True)
        patcher = mock.patch.dict(
            os.environ, {memory.HEAVY_PROGRAMS_VARIABLE: directory}
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.directory = Path(directory)

    def test_a_heavy_program_counts_while_it_runs(self):
        self.assertEqual(heavy_programs_running(), 0)
        with heavy_program():
            with heavy_program():
                self.assertEqual(heavy_programs_running(), 2)
            self.assertEqual(heavy_programs_running(), 1)
        self.assertEqual(heavy_programs_running(), 0)

    def test_a_process_this_one_starts_sees_its_heavy_programs(self):
        # The Go call graph runs in a process of its own beside the
        # indexers this process runs.
        with heavy_program():
            seen = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    "from deepthought.common.memory import heavy_programs_running;"
                    "print(heavy_programs_running())",
                ],
                env={**os.environ, "PYTHONPATH": SOURCE},
                capture_output=True,
                text=True,
                check=True,
            ).stdout
        self.assertEqual(seen.strip(), "1")

    @unittest.skipUnless(Path("/proc/self").exists(), "Linux only")
    def test_the_program_of_a_process_that_ended_does_not_count(self):
        ended = subprocess.Popen([sys.executable, "-c", "pass"])
        ended.wait()
        (self.directory / f"{ended.pid}-0").touch()
        self.assertEqual(heavy_programs_running(), 0)

    def _started_in_thread(self, **options):
        import threading

        started = threading.Event()

        def run():
            with heavy_program(**options):
                started.set()

        thread = threading.Thread(target=run)
        thread.start()
        self.addCleanup(thread.join, 5)
        return started

    def test_a_program_that_does_not_fit_waits_until_the_others_end(self):
        GB = 2**30
        with mock.patch.object(memory, "available_memory", return_value=6 * GB):
            with heavy_program(4 * GB):
                # 4 + 4 GB do not fit in 6: the second waits.
                started = self._started_in_thread(need=4 * GB)
                self.assertFalse(started.wait(0.5))
            self.assertTrue(started.wait(5))

    def test_a_program_that_fits_starts_beside_the_others(self):
        GB = 2**30
        with mock.patch.object(memory, "available_memory", return_value=9 * GB):
            with heavy_program(4 * GB):
                started = self._started_in_thread(need=4 * GB)
                self.assertTrue(started.wait(5))

    def test_a_program_sized_to_the_free_memory_runs_alone(self):
        with heavy_program() as declare:
            started = self._started_in_thread(alone=True)
            self.assertFalse(started.wait(0.5))
            declare(2**30)
        self.assertTrue(started.wait(5))

    def test_none_starts_beside_a_program_running_alone(self):
        # A program sized to the free memory counted on all of it: one whose
        # need is not known waits too.
        with heavy_program(alone=True) as declare:
            declare(2**30)
            started = self._started_in_thread()
            self.assertFalse(started.wait(0.5))
        self.assertTrue(started.wait(5))

    def test_without_a_directory_none_runs(self):
        with mock.patch.dict(os.environ, {memory.HEAVY_PROGRAMS_VARIABLE: ""}):
            self.assertEqual(heavy_programs_running(), 0)


if __name__ == "__main__":
    unittest.main()
