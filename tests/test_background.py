import contextvars
import threading
import unittest

from deepthought.common.background import Background

_SETTING = contextvars.ContextVar("setting", default="unset")


class BackgroundTests(unittest.TestCase):
    def test_result_is_what_the_call_returned(self):
        self.assertEqual(Background(sorted, [3, 1, 2]).result(), [1, 2, 3])

    def test_result_raises_what_the_call_raised(self):
        def fails():
            raise LookupError("missing")

        with self.assertRaisesRegex(LookupError, "missing"):
            Background(fails).result()

    def test_the_call_runs_while_the_caller_goes_on(self):
        started, release = threading.Event(), threading.Event()

        def waits():
            started.set()
            return release.wait(10)

        running = Background(waits)
        self.assertTrue(started.wait(10))
        release.set()
        self.assertTrue(running.result())

    def test_the_call_sees_the_callers_context_when_it_started(self):
        token = _SETTING.set("caller")
        try:
            running = Background(_SETTING.get)
        finally:
            _SETTING.reset(token)
        self.assertEqual(running.result(), "caller")


if __name__ == "__main__":
    unittest.main()
