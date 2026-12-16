"""Breaking contract changes found by buf and oasdiff, matched with plans."""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

import test_plan_check
from test_plan_check import READY

from deepthought.planning import contract_checks, loop as plan_loop
from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool
from deepthought.analysis.tools.tree_sitter.tool import TreeSitterTool
from deepthought.analysis.engine.write_coordinator import WriteCoordinator


def _tools():
    """Whether buf and oasdiff can be had here (an offline host cannot
    build them unless they are prebuilt)."""
    try:
        for spec in (contract_checks.BUF, contract_checks.OASDIFF):
            contract_checks.locate(spec)
    except contract_checks.ContractToolMissing:
        return False
    return True


TOOLS = _tools()

PROTO = (
    'syntax = "proto3";\n'
    "package shop.v1;\n"
    'import "shop/v1/types.proto";\n'
    "service Shop {\n"
    "  rpc GetItem(GetItemRequest) returns (Item);\n"
    "  rpc ListItems(GetItemRequest) returns (Item);\n"
    "}\n"
    "message GetItemRequest {\n"
    "  string id = 1;\n"
    "  int32 count = 2;\n"
    "}\n"
)
TYPES = (
    'syntax = "proto3";\n'
    "package shop.v1;\n"
    "message Item { string id = 1; string name = 2; }\n"
)
SPEC = (
    "openapi: 3.0.0\n"
    "info: {title: pets, version: '1'}\n"
    "servers: [{url: /api}]\n"
    "paths:\n"
    "  /pets/{petId}:\n"
    "    get:\n"
    "      parameters: [{name: petId, in: path, required: true, "
    "schema: {type: string}}]\n"
    "      responses: {'200': {description: ok}}\n"
    "  /pets:\n"
    "    post:\n"
    "      responses: {'201': {description: made}}\n"
)
SERVER = (
    "from fastapi import FastAPI\n\n"
    "app = FastAPI()\n\n"
    '@app.get("/api/pets/{pet_id}")\n'
    "def pet(pet_id):\n"
    "    return pet_id\n\n"
    '@app.post("/api/pets")\n'
    "def make():\n"
    "    return 1\n"
)
FILES = {
    "proto/shop/v1/shop.proto": PROTO,
    "proto/shop/v1/types.proto": TYPES,
    "api/openapi.yaml": SPEC,
    "pets/main.py": SERVER,
}


def git(root, *args):
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=root,
        check=True,
        capture_output=True,
    )


def workspace(files):
    root = Path(tempfile.mkdtemp(prefix="contracts-"))
    for path, content in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(content)
    git(root, "init", "-q")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "base")
    return root


def proposal(root, changes):
    """The diff of ``changes`` against the workspace, leaving it as it was."""
    for path, content in changes.items():
        (root / path).write_text(content)
    diff = subprocess.run(
        ["git", "diff"], cwd=root, check=True, capture_output=True, text=True
    ).stdout
    git(root, "checkout", "--", ".")
    return diff


BREAKING = {
    "proto/shop/v1/shop.proto": PROTO.replace(
        "  rpc ListItems(GetItemRequest) returns (Item);\n", ""
    ).replace("  int32 count = 2;\n", ""),
    "api/openapi.yaml": SPEC.split("  /pets:\n")[0],
}


@unittest.skipUnless(TOOLS, "Go builds buf and oasdiff")
class CheckerTests(unittest.TestCase):
    def setUp(self):
        self.root = workspace(FILES)
        self.addCleanup(shutil.rmtree, self.root, True)

    def test_breaks_are_placed_on_what_they_are_about(self):
        diff = proposal(self.root, BREAKING)
        report = contract_checks.check_contracts(self.root, diff)
        self.assertTrue(report["complete"], report["checks"])
        found = {
            (b["rule"], contract_checks.element_text(e))
            for b in report["breaks"]
            for e in b["elements"]
        }
        self.assertEqual(
            found,
            {
                ("RPC_NO_DELETE", "rpc shop.v1.Shop/ListItems"),
                ("FIELD_NO_DELETE", "field shop.v1.GetItemRequest.count"),
                ("api-path-removed-without-deprecation", "POST /pets"),
            },
        )
        # The workspace is untouched.
        self.assertEqual((self.root / "api/openapi.yaml").read_text(), SPEC)

    def test_the_workspace_own_edits_are_a_proposal_too(self):
        for path, content in BREAKING.items():
            (self.root / path).write_text(content)
        report = contract_checks.check_contracts(self.root)
        self.assertEqual(len(report["breaks"]), 3, report)

    def test_compatible_changes_and_other_files_break_nothing(self):
        added = PROTO.replace(
            "  int32 count = 2;\n", "  int32 count = 2;\n  string note = 3;\n"
        )
        diff = proposal(
            self.root,
            {"proto/shop/v1/shop.proto": added, "pets/main.py": SERVER + "\n"},
        )
        report = contract_checks.check_contracts(self.root, diff)
        self.assertEqual(report["breaks"], [])
        self.assertTrue(report["complete"])
        diff = proposal(self.root, {"pets/main.py": SERVER + "\n"})
        self.assertEqual(
            contract_checks.check_contracts(self.root, diff),
            {"checks": [], "breaks": [], "complete": True},
        )

    def test_a_checker_that_cannot_run_is_reported(self):
        diff = proposal(self.root, BREAKING)
        report = contract_checks.check_contracts(
            self.root,
            diff,
            environ={**os.environ, "DEEPTHOUGHT_BUF": "/nonexistent/buf"},
        )
        self.assertFalse(report["complete"])
        self.assertEqual(
            [c["status"] for c in report["checks"]], ["unavailable", "checked"]
        )


@unittest.skipUnless(
    TOOLS and READY and os.environ.get("DEEPTHOUGHT_NEO4J_URI"),
    "Provision isolated Neo4j, Go and the python extra",
)
class PlanContractTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = test_plan_check.PlanCheckTests.asyncSetUp
    remove = test_plan_check.PlanCheckTests.remove

    async def test_a_plan_says_which_breaks_its_steps_cover(self):
        root = workspace(FILES)
        self.addCleanup(shutil.rmtree, root, True)
        repo = "plan-" + uuid4().hex
        self.repos.append(repo)
        output = await TreeSitterTool(str(root)).analyze(repo)
        snapshot = output.metadata.custom_metrics["snapshot_id"]
        contracts = await ServiceContractTool(root).analyze(repo)
        written = await WriteCoordinator(
            self.manager.driver, database=self.manager.database
        ).write_outputs([output, contracts], repo, snapshot_id=snapshot)
        self.assertTrue(written.success, written.errors)
        self.service.workspace = root

        opened = await plan_loop.edit_plan(
            self.service,
            intent="Drop ListItems",
            repo_url=repo,
            snapshot_id=snapshot,
        )
        plan = opened["plan"]
        self.addAsyncCleanup(self._drop, plan)
        answer = await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[{"op": "remove", "target": "shop.v1.Shop/ListItems"}],
        )
        self.assertNotIn("not_added", answer, answer)
        diff = proposal(root, BREAKING)
        checked = await plan_loop.check_plan(self.service, plan, diff=diff)
        lines = checked["contract_breaks"]
        self.assertEqual(len(lines), 3, checked)
        listed = next(line for line in lines if "ListItems" in line)
        self.assertIn("covered by step", listed)
        count = next(line for line in lines if "count" in line)
        self.assertIn("no step covers it", count)
        pets = next(line for line in lines if "POST /pets" in line)
        self.assertIn("no step covers it", pets)
        self.assertIn(
            "2 breaking contract change(s) have no step", checked["contract_next"]
        )
        # Removing one rpc does not cover a field another rpc still carries;
        # changing an rpc that carries the message does.
        self.assertIn(
            "a step on shop.v1.Shop/GetItem or shop.v1.Shop/ListItems would", count
        )
        await plan_loop.edit_plan(
            self.service,
            plan=plan,
            steps=[{"op": "change_signature", "target": "shop.v1.Shop/GetItem"}],
        )
        checked = await plan_loop.check_plan(self.service, plan, diff=diff)
        count = next(line for line in checked["contract_breaks"] if "count" in line)
        self.assertIn("covered by step e2", count)
        # The export lists every break with whether a step covers it.
        exported = await plan_loop.export_plan(self.service, plan, diff=diff)
        rows = exported["contract_breaks"]
        self.assertEqual(len(rows), 3, rows)
        for row in rows:
            self.assertLessEqual(
                {"file", "line", "name", "kind", "covered"}, set(row), row
            )
        self.assertEqual(
            {r["kind"]: r["covered"] for r in rows}["FIELD_NO_DELETE"], True, rows
        )
        self.assertEqual(
            (await plan_loop.export_plan(self.service, plan))["contract_breaks"], []
        )

        # Each break is placed on its graph node.
        placed = await contract_checks.check_proposal(
            self.service, repo, snapshot, root, diff, {}
        )
        self.assertEqual(
            {b["rule"]: b["step_targets"] for b in placed["breaks"]},
            {
                "RPC_NO_DELETE": ["shop.v1.Shop/ListItems"],
                "FIELD_NO_DELETE": ["shop.v1.Shop/GetItem", "shop.v1.Shop/ListItems"],
                "api-path-removed-without-deprecation": ["POST /api/pets"],
            },
        )
        names = {
            b["elements"][0].get("name") or b["elements"][0]["path"]: [
                n["name"] for n in b["nodes"]
            ]
            for b in placed["breaks"]
        }
        self.assertEqual(
            names,
            {
                "shop.v1.Shop/ListItems": ["shop.v1.Shop/ListItems"],
                "shop.v1.GetItemRequest.count": ["shop.v1.GetItemRequest.count"],
                "/pets": ["POST /api/pets"],
            },
        )

        # The plan gate checks the same proposal.
        gate = await self.service.gate_plan(
            {"edits": [{"op": "remove", "target": "shop.v1.Shop/ListItems"}]},
            diff,
            repo,
            snapshot_id=snapshot,
            workspace=str(root),
        )
        self.assertEqual(gate["verdict"], "diverges", gate)
        self.assertIn("2 breaking contract change(s) no edit plans", gate["summary"])
        self.assertEqual(len(gate["contracts"]["breaks"]), 3)

    async def _drop(self, plan):
        async with self.manager.driver.session(database=self.manager.database) as s:
            await s.run("MATCH (n) WHERE n.plan_id = $plan DETACH DELETE n", plan=plan)
