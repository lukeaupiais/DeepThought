"""EdgeCoverage nodes of the contract families: one per (edge family,
protocol, language present). The contract readers are the engine's own
rules, so a family read in a language is not_linked for parser_rules,
never linked or no_sites."""

import asyncio
import importlib.util
from pathlib import Path
import tempfile
import unittest

from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool

READY = (
    importlib.util.find_spec("tree_sitter")
    and importlib.util.find_spec("tree_sitter_python")
    and importlib.util.find_spec("tree_sitter_rust")
)

FILES = {
    "api/app.py": (
        "from flask import Flask\n"
        "import requests\n"
        "app = Flask(__name__)\n"
        "@app.route('/orders')\n"
        "def orders():\n"
        "    return requests.get('http://stock/items').text\n"
        "@app.route('/items')\n"
        "def items():\n"
        "    return ''\n"
    ),
    "api/admin.py": (
        "from flask import Flask\n"
        "import os\n"
        "app = Flask(__name__)\n"
        "@app.route(os.environ['ADMIN_PATH'])\n"
        "def admin():\n"
        "    return ''\n"
    ),
    "tools/src/main.rs": 'fn main() { println!("hi"); }\n',
}


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
class ContractCoverageTests(unittest.TestCase):
    def test_one_statement_per_family_and_language(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, text in FILES.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            output = asyncio.run(ServiceContractTool(root).analyze("r"))
        found = {
            (
                n.properties["family"],
                n.properties["protocol"],
                n.properties["language"],
            ): n.properties
            for n in output.nodes
            if "EdgeCoverage" in n.labels
        }
        self.assertEqual({key[2] for key in found}, {"python", "rust"})
        self.assertEqual(len(found), 8 * 2)
        requests = found[("REQUESTS", "http", "python")]
        self.assertEqual(
            {
                k: requests[k]
                for k in (
                    "status",
                    "reason",
                    "files",
                    "files_linked",
                    "sites",
                    "linked",
                    "ambiguous",
                    "unresolved",
                )
            },
            {
                "status": "not_linked",
                "reason": "parser_rules",
                "files": 2,
                "files_linked": 0,
                "sites": 1,
                "linked": 1,
                "ambiguous": 0,
                "unresolved": 0,
            },
        )
        self.assertEqual(len(requests["resolver"]), 1)
        self.assertTrue(requests["resolver"][0].startswith("service-contracts@"))
        routes = found[("HANDLES", "http", "python")]
        self.assertEqual(
            (routes["status"], routes["reason"], routes["sites"]),
            ("not_linked", "parser_rules", 2),
        )
        self.assertNotIn("linked", routes)
        # A route whose path is not a literal is seen but not read.
        self.assertEqual((routes["unread"], routes["files_unread"]), (1, 1))
        self.assertEqual((requests["unread"], requests["files_unread"]), (0, 0))
        # A reader that ran and recognised nothing still cannot say there
        # are no sites.
        grpc = found[("REQUESTS", "grpc", "python")]
        self.assertEqual(
            (grpc["status"], grpc["reason"], grpc["sites"]),
            ("not_linked", "parser_rules", 0),
        )
        self.assertFalse(
            any(n["status"] in ("linked", "no_sites") for n in found.values())
        )
        rust = found[("REQUESTS", "http", "rust")]
        self.assertEqual(
            (rust["status"], rust["reason"], rust["resolver"], rust["files_linked"]),
            ("not_linked", "not_supported", [], 0),
        )

    def test_contract_site_rules_are_parser_rules(self):
        # Coverage reports every read family as parser_rules. A contract
        # site rule backed by a deterministic tool (evidence ``resolved``)
        # must come with linked or partial coverage for its files. Rules of
        # edges that are not sites (NON_SITE_RULES: what a site carries) are
        # not coverage's.
        import deepthought.analysis.tools.service_contracts.tool as contracts
        from deepthought.core.tools.evidence import _RULES

        self.assertTrue(contracts.CONTRACT_READERS)
        not_sites = contracts.non_site_rules()
        resolved = sorted(
            rule_id
            for rule_id, rule in _RULES.items()
            if rule_id.startswith("service-contracts.")
            and rule.evidence_type != "pattern_matched"
            and rule_id not in not_sites
        )
        self.assertEqual(resolved, ["service-contracts.repository-contains-graphql"])


if __name__ == "__main__":
    unittest.main()
