"""An agent's step, read from the shape of what its app reports."""

import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from deepthought.apps.viewer.pane.activity import describe, reached, written

PATCH = """*** Begin Patch
*** Update File: web/page.ts
@@
 kept
-old_name
+new_name
*** Add File: db/2.sql
+ALTER TABLE items
*** End Patch"""


class ActivityTests(unittest.TestCase):
    def setUp(self):
        held = tempfile.TemporaryDirectory()
        self.addCleanup(held.cleanup)
        self.here = Path(held.name).resolve() / "app"
        for name in ("api/main.go", "web/page.ts", "jobs/run.py"):
            path = self.here / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("x\n")
        self.git("init", "-q")

    def git(self, *arguments, cwd=None):
        who = ["-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run(["git", *who, *arguments], cwd=cwd or self.here, check=True)

    def step(self, value, cwd=None):
        return describe(value, str(cwd or self.here), self.here)

    def test_commands_say_what_they_do(self):
        for command, title, kind, files, folders in (
            ("rg -n price api", "Searches price", "search", [], ["api"]),
            ("cat api/main.go | head -5", "Reads main.go", "read", ["api/main.go"], []),
            (
                "cd web && sed -n 1,9p page.ts",
                "Reads page.ts",
                "read",
                ["web/page.ts"],
                [],
            ),
            ("sed -i s/a/b/ jobs/run.py", "Edits run.py", "edit", ["jobs/run.py"], []),
            ("bash -lc 'ls web'", "Looks in web", "search", [], ["web"]),
            (
                "A=1 python jobs/run.py --x",
                "Runs python jobs/run.py",
                "run",
                ["jobs/run.py"],
                [],
            ),
            ("cat 'api/main.go", "Runs a command", "read", [], []),
        ):
            with self.subTest(command):
                step = self.step({"command": command})
                self.assertEqual((step["title"], step["kind"]), (title, kind))
                self.assertEqual((step["files"], step["folders"]), (files, folders))

    def test_a_patch_is_an_edit_wherever_it_is_given(self):
        for value in (
            {"command": PATCH},
            {"input": PATCH},
            {"command": f"apply_patch <<'EOF'\n{PATCH}\nEOF"},
        ):
            step = self.step(value)
            self.assertEqual(
                (step["title"], step["kind"]), ("Edits page.ts +1", "edit")
            )
            self.assertEqual(step["files"], ["web/page.ts", "db/2.sql"])
            self.assertIn("items", step["names"])
            self.assertNotIn("kept", step["names"])

    def test_tools_are_read_by_the_shape_of_their_input(self):
        file = str(self.here / "api/main.go")
        for value, title, kind in (
            ({"file_path": file}, "Reads main.go", "read"),
            (
                {"file_path": file, "old_string": "a", "new_string": "b"},
                "Edits main.go",
                "edit",
            ),
            ({"pattern": "a.*b", "path": str(self.here)}, "Searches a.*b", "search"),
            (
                {
                    "todos": [
                        {"content": "One", "status": "completed"},
                        {"content": "Two", "status": "in_progress"},
                    ]
                },
                "Two",
                "plan",
            ),
            (
                {"description": "Look for callers", "prompt": "..."},
                "Look for callers",
                "other",
            ),
        ):
            with self.subTest(title):
                step = self.step(value)
                self.assertEqual(
                    (step["title"].lower(), step["kind"]), (title.lower(), kind)
                )

    def test_a_step_with_nothing_to_say_is_none(self):
        self.assertIsNone(self.step({"seconds": 3}))
        self.assertIsNone(self.step({}))

    def test_a_command_is_said_in_the_agents_words(self):
        script = "python - <<'EOF'\nopen('web/page.ts', 'w')\nEOF"
        self.assertEqual(self.step({"command": script})["title"], "Runs python")
        said = {"command": script, "description": "Show the new price"}
        self.assertEqual(self.step(said)["title"], "Show the new price")
        for command, title in (
            ("cat > web/new.ts <<'EOF'\nx\nEOF", "Writes new.ts"),
            ("cat api/main.go 2>/dev/null", "Reads main.go"),
        ):
            self.assertEqual(self.step({"command": command})["title"], title)

    def test_what_a_command_wrote(self):
        self.git("add", "-A")
        self.git("commit", "-qm", "one")
        (self.here / ".gitignore").write_text("*.log\n")
        os.utime(self.here / ".gitignore", (1000, 1000))
        (self.here / "web/page.ts").write_text("y\n")
        (self.here / "web/new.ts").write_text("y\n")
        (self.here / "web/out.log").write_text("y\n")
        (self.here / "jobs/run.pyc").write_bytes(b"\0\1")
        self.assertEqual(
            sorted(written(str(self.here), self.here, 2000)),
            ["web/new.ts", "web/page.ts"],
        )
        self.assertEqual(written("/", self.here.parent, 0), [])

    def test_only_places_of_the_workspace_count(self):
        outside = self.here.parent / "secret.txt"
        outside.write_text("x")
        self.assertEqual(self.step({"file_path": str(outside)})["files"], [])
        self.assertEqual(self.step({"command": "cat ../secret.txt"})["files"], [])

    def test_what_a_search_came_back_with(self):
        reply = {"stdout": "api/main.go:3: x\n./web/page.ts\nnot/there.go:1\nweb\n"}
        found = reached("search", reply, str(self.here), self.here)
        self.assertEqual(found, ["api/main.go", "web/page.ts"])
        self.assertEqual(reached("read", reply, str(self.here), self.here), [])

    def test_a_worktree_of_the_project_has_the_same_names(self):
        self.git("add", "-A")
        self.git("commit", "-qm", "one")
        for folder in (self.here.parent / "copy", self.here / ".trees" / "copy"):
            self.git("worktree", "add", "-q", "--detach", str(folder))
            step = self.step({"file_path": "api/main.go"}, cwd=folder)
            self.assertEqual(step["files"], ["api/main.go"])
        other = self.here.parent / "other"
        other.mkdir()
        self.git("init", "-q", cwd=other)
        (other / "a.go").write_text("x")
        self.assertEqual(self.step({"file_path": "a.go"}, cwd=other)["files"], [])
