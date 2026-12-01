"""Analysis tools run in processes of their own, forked from the run."""

import os
import signal
import unittest

from deepthought import tool_processes
from deepthought.tool_processes import (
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
        self.assertEqual(affordable_children(3, available=10 * gb, resident=3 * gb), 3)
        self.assertEqual(affordable_children(3, available=7 * gb, resident=3 * gb), 2)
        self.assertEqual(affordable_children(3, available=2 * gb, resident=3 * gb), 0)
        # Nothing to go by: as many as asked.
        self.assertEqual(affordable_children(3, available=None, resident=gb), 3)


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
