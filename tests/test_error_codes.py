"""Typed error codes raised and reacted to (service_contracts.error_codes)."""

import importlib.util
import unittest

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_typescript"
)

SOURCE = b"""
import { ConnectError, Code } from "@connectrpc/connect";
export function f(id: string, err: any) {
  throw new ApplicationError(ErrorCodes.NOT_FOUND, Messages.MISSING);
  throw new ConnectError("no", Code.PermissionDenied);
  throw new Error(err.message);
  throw new ApplicationError(code, Messages.MISSING);
  if (ErrorCodes.CONFLICT !== err?.code) {}
  if (err.status === Status.GONE) {}
  switch (err.code) {
    case ErrorCodes.USER_BLOCKED:
      break;
  }
  switch (kind) {
    case Kinds.OTHER:
      break;
  }
}
"""


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
class ErrorCodeSitesTests(unittest.TestCase):
    def test_sites(self):
        from deepthought.analysis.tools.service_contracts import error_codes
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        tree = make_parser("typescript", ".ts").parse(SOURCE)
        found = error_codes.sites(tree, SOURCE, "a.ts")
        self.assertEqual(
            [(s.line, s.role, s.code) for s in found],
            [
                (4, "raise", "ErrorCodes.NOT_FOUND"),
                (4, "raise", "Messages.MISSING"),
                (5, "raise", "Code.PermissionDenied"),
                (6, "raise", "err.message"),
                (7, "raise", "Messages.MISSING"),
                (8, "catch", "ErrorCodes.CONFLICT"),
                (11, "catch", "ErrorCodes.USER_BLOCKED"),
            ],
        )
        # The column is the member's name, where the index records it.
        line = SOURCE.split(b"\n")[3]
        self.assertEqual(line[found[0].column :].split(b",")[0], b"NOT_FOUND")

    def test_resolved_code_names_the_declaration(self):
        from deepthought.analysis.tools.service_contracts import error_codes

        class Index:
            def symbols(self, file, line, column):
                return (
                    "scip-typescript npm @acme/protocol 1.0.0 "
                    "lib/`errors.ts`/ErrorCodes.NOT_FOUND.",
                )

        site = error_codes.ErrorCodeSite("a.ts", 1, 0, "raise", "EC.NOT_FOUND")
        self.assertEqual(
            error_codes.resolved_code(site, Index()), "ErrorCodes.NOT_FOUND"
        )
        self.assertIsNone(error_codes.resolved_code(site, None))


if __name__ == "__main__":
    unittest.main()
