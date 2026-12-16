import unittest
from unittest.mock import patch

from deepthought.analysis.adapters.languages.typescript import modules as ts_modules


class CompilerSharingTests(unittest.TestCase):
    def test_a_repeated_question_is_asked_once_while_shared(self):
        asked = []

        def answer(root, files, environ, timeout):
            asked.append(tuple(files))
            return ["import"], ["export"], ["injection"]

        with patch.object(ts_modules, "_compiler_modules", answer):
            ts_modules.compiler_modules("/r", ["b.ts", "a.ts"])
            ts_modules.compiler_modules("/r", ["a.ts", "b.ts"])
            self.assertEqual(len(asked), 2)
            with ts_modules.sharing():
                first = ts_modules.compiler_modules("/r", ["b.ts", "a.ts"])
                first[0].append("changed by a caller")
                second = ts_modules.compiler_modules("/r", ["a.ts", "b.ts"])
                ts_modules.compiler_modules("/r", ["a.ts"])
                with ts_modules.sharing():
                    ts_modules.compiler_modules("/r", ["a.ts"])
            self.assertEqual(len(asked), 4)
            self.assertEqual(second, (["import"], ["export"], ["injection"]))
            ts_modules.compiler_modules("/r", ["a.ts"])
            self.assertEqual(len(asked), 5)


if __name__ == "__main__":
    unittest.main()
