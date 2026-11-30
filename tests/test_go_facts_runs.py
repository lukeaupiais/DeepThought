"""How go_facts.collect runs modules: side by side, and once per source state."""

from pathlib import Path
import tempfile
import time
import unittest
from unittest import mock

from deepthought import go_facts
from go_stubs import needs_go

SOURCE = 'package {name}\n\nfunc Hello() string {{ return "{name}" }}\n'


class WorkerTests(unittest.TestCase):
    def test_workers_follow_the_environment_cpus_and_jobs(self):
        variable = go_facts.FACTS_WORKERS_VARIABLE
        self.assertEqual(go_facts.facts_workers(9, environ={variable: "3"}), 3)
        self.assertEqual(go_facts.facts_workers(9, environ={}, cpus=4), 4)
        self.assertEqual(go_facts.facts_workers(2, environ={}, cpus=4), 2)
        self.assertEqual(go_facts.facts_workers(0, environ={}, cpus=4), 1)
        with self.assertRaisesRegex(ValueError, "positive whole number"):
            go_facts.facts_workers(9, environ={variable: "0"})

    def test_a_source_edit_changes_the_run_key(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "go.mod").write_text("module example.test/a\n\ngo 1.22\n")
            (root / "a.go").write_text(SOURCE.format(name="a"))
            before = go_facts._run_key(root, "", False)
            self.assertEqual(before, go_facts._run_key(root, "", False))
            time.sleep(0.01)
            (root / "a.go").write_text(SOURCE.format(name="a") + "\n")
            self.assertNotEqual(before, go_facts._run_key(root, "", False))


@needs_go
class CollectTests(unittest.TestCase):
    def test_modules_are_checked_once_per_source_state(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            files = []
            for name in ("a", "b", "c"):
                (root / name).mkdir()
                (root / name / "go.mod").write_text(
                    f"module example.test/{name}\n\ngo 1.22\n"
                )
                (root / name / f"{name}.go").write_text(SOURCE.format(name=name))
                files.append(f"{name}/{name}.go")
            checked = mock.Mock(wraps=go_facts._check_module)
            with mock.patch.object(go_facts, "_check_module", checked):
                first = go_facts.collect(root, files, ["a", "b", "c"])
                self.assertEqual(checked.call_count, 3)
                self.assertEqual(sorted(first.checked), sorted(files))
                self.assertEqual(
                    first.modules, {"a": "checked", "b": "checked", "c": "checked"}
                )
                # A later call (another tool, another file set) reuses them.
                again = go_facts.collect(root, files[:1], ["a", "b", "c"])
                self.assertEqual(checked.call_count, 3)
                self.assertEqual(sorted(again.checked), files[:1])
                # An edited module is checked again; the others are not.
                time.sleep(0.01)
                (root / "b" / "b.go").write_text(SOURCE.format(name="b") + "\n")
                go_facts.collect(root, files, ["a", "b", "c"])
                self.assertEqual(checked.call_count, 4)


if __name__ == "__main__":
    unittest.main()
