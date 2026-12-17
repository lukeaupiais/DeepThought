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

    def test_without_a_directory_none_runs(self):
        with mock.patch.dict(os.environ, {memory.HEAVY_PROGRAMS_VARIABLE: ""}):
            self.assertEqual(heavy_programs_running(), 0)


if __name__ == "__main__":
    unittest.main()
