"""Architecture rules checked on snapshots, between snapshots and on plans."""

import os
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

import test_plan_check
from test_plan_check import READY

from deepthought.planning import arch_rules, loop as plan_loop
from deepthought.analysis.tools.tree_sitter.tool import TreeSitterTool
from deepthought.analysis.tools.data_contracts.tool import DataContractTool
from deepthought.analysis.engine.write_coordinator import WriteCoordinator

RULES = """
rules:
  - id: web-no-tables
    description: web code never reaches a table, not even through helpers
    from: {path: "web/**"}
    to: {label: DbTable}
    hops: 1
  - id: web-imports-only-repo
    from: {path: "web/**"}
    to: {path: "store/models.py"}
    via: IMPORTS
"""

FILES = {
    "store/models.py": "from sqlalchemy.orm import declarative_base\n"
    "Base = declarative_base()\n"
    "class Task(Base):\n"
    "    __tablename__ = 'task'\n",
    "store/repo.py": "from store.models import Task\n\n"
    "def find(session):\n"
    "    return session.query(Task).all()\n",
    "web/views.py": "from store.repo import find\n\n"
    "def list_tasks(session):\n"
    "    return find(session)\n",
}


class RuleTests(unittest.TestCase):
    def test_globs_read_the_same_everywhere(self):
        import re

        for pattern, path, expected in (
            ("web/**", "web/a/b.py", True),
            ("web/**", "webapp/a.py", False),
            ("**/handlers/*.go", "svc/handlers/x.go", True),
            ("**/handlers/*.go", "handlers/x.go", True),
            ("**/handlers/*.go", "svc/handlers/deep/x.go", False),
            ("*.py", "a/b.py", False),
            ("a?c.py", "abc.py", True),
        ):
            with self.subTest(pattern=pattern, path=path):
                self.assertEqual(
                    bool(re.fullmatch(arch_rules.glob_regex(pattern), path)), expected
                )

    def test_rules_are_checked_when_set(self):
        rules = arch_rules.parse_rules(RULES)
        self.assertEqual(
            [r["id"] for r in rules], ["web-no-tables", "web-imports-only-repo"]
        )
        self.assertEqual(rules[1]["via"], ["IMPORTS"])
        for text, message in (
            ("rules: []", "nonempty"),
            ("rules: [{from: {path: a}}]", "to is a selector"),
            ("rules: [{from: {path: a}, to: {colour: b}}]", "unknown keys"),
            ("rules: [{from: {path: a}, to: {label: 'x y'}}]", "not a label"),
            ("rules: [{from: {path: a}, to: {path: b}, hops: 9}]", "hops"),
            (
                "rules: [{id: a, from: {path: a}, to: {path: b}}, "
                "{id: a, from: {path: a}, to: {path: b}}]",
                "unique",
            ),
        ):
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, message):
                arch_rules.parse_rules(text)

    def test_a_selector_needs_every_key_and_any_value(self):
        node = {
            "labels": ["Function"],
            "name": "save",
            "file": "billing/store.py",
            "components": ["billing"],
        }
        self.assertTrue(
            arch_rules.matches({"path": ["billing/**"], "label": ["Function"]}, node)
        )
        self.assertFalse(
            arch_rules.matches({"path": ["billing/**"], "label": ["DbTable"]}, node)
        )
        self.assertTrue(arch_rules.matches({"component": ["ledger", "billing"]}, node))
        self.assertTrue(arch_rules.matches({"name": ["sa*"]}, node))


@unittest.skipUnless(
    READY and os.environ.get("DEEPTHOUGHT_NEO4J_URI"),
    "Provision isolated Neo4j and the python extra",
)
class RuleGraphTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = test_plan_check.PlanCheckTests.asyncSetUp

    async def remove(self):
        await test_plan_check.PlanCheckTests.remove(self)
        async with self.manager.driver.session(database=self.manager.database) as s:
            for repo in self.repos:
                await s.run(
                    "MATCH (n) WHERE n.rules_repo = $repo DETACH DELETE n", repo=repo
                )

    async def index(self, repo, files):
        with tempfile.TemporaryDirectory() as directory:
            for path, content in files.items():
                (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
                (Path(directory) / path).write_text(content)
            output = await TreeSitterTool(directory).analyze(repo)
            data = await DataContractTool(Path(directory)).analyze(repo)
        snapshot = output.metadata.custom_metrics["snapshot_id"]
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_outputs([output, data], repo, snapshot_id=snapshot)
        self.assertTrue(written.success, written.errors)
        return snapshot

    async def test_rules_find_violations_and_drift(self):
        repo = "rules-" + uuid4().hex
        self.repos.append(repo)
        first = await self.index(repo, FILES)
        await arch_rules.set_rules(self.service, repo, RULES)
        checked = await arch_rules.check_rules(self.service, repo, first)
        self.assertEqual(checked["summary"], "1 violation(s) of 2 rule(s).")
        line = checked["by_rule"][0]["violations"][0]
        self.assertIn(
            "web/views.py:3 list_tasks READS task (through find, store/repo.py", line
        )
        self.assertNotIn("drift", checked)

        # The code drifts: web reads the table itself and imports the model.
        drifted = dict(FILES)
        drifted["web/views.py"] = (
            "from store.repo import find\n"
            "from store.models import Task\n\n"
            "def list_tasks(session):\n"
            "    return find(session)\n\n"
            "def count(session):\n"
            "    return session.query(Task).count()\n"
        )
        second = await self.index(repo, drifted)
        checked = await arch_rules.check_rules(self.service, repo, second)
        self.assertEqual(
            checked["drift"], f"Against {first}: 2 new violation(s), 0 gone."
        )
        new = {
            r["rule"].split(":")[0]: r["violations"] for r in checked["new_violations"]
        }
        self.assertEqual(set(new), {"web-no-tables", "web-imports-only-repo"})
        self.assertTrue(any("count READS task" in v for v in new["web-no-tables"]), new)
        # Going back removes them again.
        checked = await arch_rules.check_rules(
            self.service, repo, first, baseline=second
        )
        self.assertEqual(
            checked["drift"], f"Against {second}: 0 new violation(s), 2 gone."
        )

    async def test_a_plan_is_checked_against_the_rules(self):
        repo = "rules-" + uuid4().hex
        self.repos.append(repo)
        snapshot = await self.index(repo, FILES)
        opened = await plan_loop.edit_plan(
            self.service, intent="Export tasks", repo_url=repo, snapshot_id=snapshot
        )
        plan = opened["plan"]
        self.addAsyncCleanup(self._drop, plan)
        # No rules yet: nothing to break.
        answer = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[
                {
                    "op": "add",
                    "uses": [],
                    "name": "export_tasks",
                    "target": "web/views.py",
                    "links": ["READS task"],
                }
            ],
        )
        self.assertNotIn("breaks_architecture_rules", answer)
        await arch_rules.set_rules(self.service, repo, RULES)
        checked = await plan_loop.check_plan(self.service, plan)
        self.assertEqual(len(checked["breaks_architecture_rules"]), 1, checked)
        self.assertIn(
            "web/views.py export_tasks READS task: breaks web-no-tables",
            checked["breaks_architecture_rules"][0],
        )
        # Code moved into web keeps its links from there.
        answer = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[{"op": "move", "target": "store/repo.py:3", "to": "web/views.py"}],
        )
        self.assertEqual(len(answer["breaks_architecture_rules"]), 1, answer)
        self.assertIn("find READS task", answer["breaks_architecture_rules"][0])
        exported = await plan_loop.export_plan(self.service, plan)
        rows = exported["breaks_architecture_rules"]
        self.assertEqual(
            sorted((r["file"], r["name"], r["rule"], r["covered"]) for r in rows),
            [
                ("web/views.py", "export_tasks", "web-no-tables", False),
                ("web/views.py", "find", "web-no-tables", False),
            ],
            rows,
        )
        # Reported once: the next check lists only what is new.
        checked = await plan_loop.check_plan(self.service, plan)
        self.assertEqual(len(checked.get("breaks_architecture_rules", [])), 1)
        checked = await plan_loop.check_plan(self.service, plan)
        self.assertNotIn("breaks_architecture_rules", checked)

    async def _drop(self, plan):
        async with self.manager.driver.session(database=self.manager.database) as s:
            await s.run("MATCH (n) WHERE n.plan_id = $plan DETACH DELETE n", plan=plan)
