import shutil
import tempfile
import unittest
from pathlib import Path

from deepthought.analysis.tools.refactor.generate import generations, reads
from deepthought.analysis.tools.refactor.model import EditRequest
from deepthought.analysis.tools.refactor.run import run

FILES = {
    "proto/buf.gen.yaml": "version: v2\ninputs:\n  - directory: defs\nplugins: []\n",
    "proto/defs/shop.proto": 'syntax = "proto3";\n',
    "db/sqlc.yaml": (
        "version: '2'\nsql:\n  - engine: postgresql\n    schema: schema.sql\n"
        "    queries: [queries/]\n    gen: {go: {package: db, out: gen}}\n"
    ),
    "db/schema.sql": "create table t (id int);\n",
    "db/queries/q.sql": "-- name: Get :one\nselect 1;\n",
    "web/codegen.yml": (
        "schema: ../api/schema.graphql\ndocuments: 'src/**/*.graphql'\n"
        "generates:\n  src/gen.ts:\n    plugins: [typescript]\n"
    ),
    "web/node_modules/.bin/graphql-codegen": "#!/bin/sh\n",
    "api/schema.graphql": "type Query { a: Int }\n",
    "clients/openapitools.json": (
        '{"generator-cli": {"generators": {"ts": {"inputSpec": "../spec/api.yaml",'
        ' "generatorName": "typescript-fetch", "output": "gen"}}}}'
    ),
    "spec/api.yaml": "openapi: 3.0.0\n",
    "go.mod": "module example.com/gen\n\ngo 1.22\n",
    "svc/contract.txt": "v2\n",
    "svc/gen.go": "package svc\n\n//go:generate cp contract.txt contract_gen.txt\n",
}


class GenerateTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        for name, text in FILES.items():
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_text(text)

    def matching(self, file):
        return sorted(g.tool for g in generations(self.root) if reads(g, file))

    def test_each_contract_finds_the_generators_that_read_it(self):
        self.assertEqual(self.matching("proto/defs/shop.proto"), ["buf"])
        self.assertEqual(self.matching("db/schema.sql"), ["sqlc"])
        self.assertEqual(self.matching("db/queries/q.sql"), ["sqlc"])
        self.assertEqual(self.matching("api/schema.graphql"), ["graphql-codegen"])
        self.assertEqual(self.matching("web/src/pages/q.graphql"), ["graphql-codegen"])
        self.assertEqual(self.matching("spec/api.yaml"), ["openapi-generator"])
        self.assertEqual(self.matching("svc/contract.txt"), ["go generate (cp)"])
        self.assertEqual(self.matching("README.md"), [])

    @unittest.skipIf(shutil.which("go") is None, "needs go")
    def test_regenerate_runs_the_configured_command(self):
        result = run(self.root, [EditRequest("regenerate", "svc/contract.txt")])
        self.assertTrue(result.outcomes[0][1].done, result.outcomes)
        self.assertEqual((self.root / "svc/contract_gen.txt").read_text(), "v2\n")
        self.assertIn("svc/contract_gen.txt", result.files)

    def test_a_contract_nothing_generates_from_is_left_with_the_reason(self):
        result = run(self.root, [EditRequest("regenerate", "README.md")])
        self.assertFalse(result.outcomes[0][1].done)
        self.assertIn("no code generator", result.outcomes[0][1].reason)


if __name__ == "__main__":
    unittest.main()
