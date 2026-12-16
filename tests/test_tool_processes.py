"""Analysis tools run in processes of their own, forked from the run."""

import os
import signal
import unittest
from unittest import mock

from deepthought.common import tool_processes
from deepthought.common.tool_processes import (
    ToolProcessError,
    affordable_children,
    fork_analysis,
)


class SettingTests(unittest.TestCase):
    def test_processes_follow_the_environment_and_cpus(self):
        variable = tool_processes.TOOL_PROCESSES_VARIABLE
        self.assertEqual(tool_processes.tool_processes({variable: "1"}), 1)
        self.assertEqual(tool_processes.tool_processes({}, cpus=4), 4)
        with self.assertRaisesRegex(ValueError, "positive whole number"):
            tool_processes.tool_processes({variable: "0"})

    def test_a_child_starts_only_while_memory_holds_a_copy_of_this_one(self):
        gb = 1 << 30
        # Room for this process to grow by its size, and a copy per child.
        self.assertEqual(affordable_children(3, available=13 * gb, resident=3 * gb), 3)
        self.assertEqual(affordable_children(3, available=10 * gb, resident=3 * gb), 2)
        # twenty on a 15.7 GB machine beside Neo4j: 4.5 GB resident, 7.5 GB
        # available; a child there was killed for memory, so none starts.
        self.assertEqual(
            affordable_children(3, available=7.5 * gb, resident=4.5 * gb), 0
        )
        # Nothing to go by: none, the tools run here.
        with mock.patch(
            "deepthought.common.memory.available_memory", return_value=None
        ):
            self.assertEqual(affordable_children(3, resident=gb), 0)

    def test_the_kernel_stops_a_child_before_this_process(self):
        async def analyze():
            with open("/proc/self/oom_score_adj") as adjust:
                return int(adjust.read())

        self.assertEqual(fork_analysis(analyze).result(), 1000)


class ForkTests(unittest.TestCase):
    def test_a_child_hands_back_its_output(self):
        shared = {"index": list(range(1000))}

        async def analyze():
            # The child reads what this process held when it forked.
            return sum(shared["index"])

        self.assertEqual(fork_analysis(analyze).result(), sum(range(1000)))

    def test_a_child_error_is_raised_under_its_own_name(self):
        async def analyze():
            raise AttributeError("'NoneType' object has no attribute 'split'")

        with self.assertRaises(ToolProcessError) as raised:
            fork_analysis(analyze).result()
        self.assertEqual(raised.exception.kind, "AttributeError")
        self.assertEqual(
            str(raised.exception), "'NoneType' object has no attribute 'split'"
        )

    def test_a_child_stopped_by_a_signal_has_no_output(self):
        async def analyze():
            os.kill(os.getpid(), signal.SIGKILL)

        child = fork_analysis(analyze)
        self.assertIsNone(child.result())
        self.assertFalse(os.path.exists(child.path))


if __name__ == "__main__":
    unittest.main()
