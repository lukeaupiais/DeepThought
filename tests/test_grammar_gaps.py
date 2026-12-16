"""Syntax errors the tree-sitter grammar reports in source the language's
own parser accepts (``deepthought.analysis.engine.grammar_gaps``)."""

import tempfile
import unittest
from pathlib import Path

from deepthought.analysis.engine.orchestrator import analyze_repository
from deepthought.analysis.engine.grammar_gaps import GRAMMAR_GAP, with_grammar_gaps

FILES = {
    # Go 1.26's new(expr): tree-sitter-go 0.25 cannot parse it.
    "go.mod": "module example.com/p\n\ngo 1.26\n",
    "deadline.go": (
        'package p\n\nimport "time"\n\n'
        "func Deadline(d time.Duration) *time.Time {\n"
        "\treturn new(time.Now().Add(d))\n}\n"
    ),
    # A call to a function named using after await.
    "sandbox.test.mjs": (
        "async function using(name, body) { return body(name); }\n"
        "export async function run() {\n"
        "  await using('open', async (sb) => sb);\n}\n"
    ),
}


class GrammarGapTests(unittest.TestCase):
    def analyze(self, files):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        for name, text in files.items():
            (root / name).write_text(text)
        result = analyze_repository(root, repository_id="r")
        return result, with_grammar_gaps(result, root)

    def test_syntax_the_compiler_accepts_is_a_grammar_gap(self):
        before, (after, gaps) = self.analyze(FILES)
        self.assertEqual(before.status, "partial")
        self.assertEqual(
            {d.file for d in before.diagnostics},
            {"deadline.go", "sandbox.test.mjs"},
        )
        self.assertEqual(after.status, "succeeded")
        self.assertEqual(after.diagnostics, ())
        self.assertEqual(
            sorted((g.code, g.file) for g in gaps),
            [(GRAMMAR_GAP, "deadline.go"), (GRAMMAR_GAP, "sandbox.test.mjs")],
        )
        # The declarations around the unparsed part are still there.
        self.assertTrue(any(d.symbol == "Deadline" for d in after.definitions))

    def test_declarations_after_an_unreadable_line_are_kept(self):
        # The grammar cannot read new(expr) (Go 1.26); here its error swallows
        # the rest of the file (how far depends on the bytes skipped); the line is read as blank and the
        # declarations after it are kept, with the line named.
        swallowed = {
            "go.mod": "module example.com/p\n\ngo 1.26\n",
            "config.go": (
                "package p\n"
                "\n"
                "import (\n"
                '\t"net/http"\n'
                '\t"slices"\n'
                "\n"
                '\t"example.com/model"\n'
                ")\n"
                "\n"
                "func reportingConfigForSettings(moderationSettingsForTeam model.ModerationSettingsForTeam, asReviewer bool) *model.ModerationReportingConfiguration {\n"
                "\tconfig := &model.ModerationReportingConfiguration{\n"
                "\t\tReasons:                 moderationSettingsForTeam.AdditionalSettings.Reasons,\n"
                "\t\tReporterCommentRequired: moderationSettingsForTeam.AdditionalSettings.ReporterCommentRequired,\n"
                "\t\tReviewerCommentRequired: moderationSettingsForTeam.AdditionalSettings.ReviewerCommentRequired,\n"
                "\t}\n"
                "\n"
                "\tif asReviewer {\n"
                "\t\tconfig.NotifyReporterOnRemoval = new(slices.Contains(moderationSettingsForTeam.NotificationSettings.EventTargetMapping[model.EventContentRemoved], model.TargetReporter))\n"
                "\n"
                "\t\tconfig.NotifyReporterOnDismissal = new(slices.Contains(moderationSettingsForTeam.NotificationSettings.EventTargetMapping[model.EventContentDismissed], model.TargetReporter))\n"
                "\t}\n"
                "\n"
                "\treturn config\n"
                "}\n"
                "\n"
                "func getModerationFields(c *Context, w http.ResponseWriter, r *http.Request) {\n"
                "\tif c.Err != nil {\n"
                "\t\treturn\n"
                "\t}\n"
                "\n"
                "\tgroupId, err := c.App.ModerationGroupId()\n"
                "\tif err != nil {\n"
                '\t\tc.Err = model.NewAppError("getModerationGroupId", "app.moderation.get_group.error", nil, "", http.StatusInternalServerError).Wrap(err)\n'
                "\t\treturn\n"
                "\t}\n"
                "\n"
                "\tw.Write([]byte(groupId))\n"
                "}\n"
                "\n"
                "type Later struct{}\n"
            ),
        }
        before, (after, gaps) = self.analyze(swallowed)
        symbols = {d.symbol for d in after.definitions}
        self.assertTrue(
            {"reportingConfigForSettings", "getModerationFields", "Later"} <= symbols,
            symbols,
        )
        message = next(d.message for d in before.diagnostics if d.file == "config.go")
        self.assertIn("lines 18 the grammar cannot read were read as blank", message)
        self.assertEqual(after.status, "succeeded")
        self.assertIn("lines 18", gaps[0].message)

    def test_broken_source_stays_a_syntax_error(self):
        broken = {
            **FILES,
            "broken.go": "package p\n\nfunc Broken( {\n}\n",
            "broken.mjs": "export function broken( {\n",
            # Flow's annotations are not JavaScript, though TypeScript's
            # parser reads them.
            "flow.js": "// @flow\nmodule.exports = (x: ?number): number => 1;\n",
        }
        _, (after, gaps) = self.analyze(broken)
        self.assertEqual(after.status, "partial")
        self.assertEqual(
            {(d.code, d.file) for d in after.diagnostics},
            {
                ("syntax_error", "broken.go"),
                ("syntax_error", "broken.mjs"),
                ("syntax_error", "flow.js"),
            },
        )
        self.assertEqual({g.file for g in gaps}, {"deadline.go", "sandbox.test.mjs"})

    def test_a_template_engines_source_is_left_out(self):
        from deepthought.analysis.engine.grammar_gaps import TEMPLATE_SOURCE, settled

        files = {
            # A code generator's template, named for what it renders.
            "client.py": "import typing\n\nfrom {{ module_name }}.actor import Actor\n",
            "index.ts": "{% for s in services %}\nexport { {{ s.name }} } from './x'\n"
            "{% endfor %}\n",
            # Broken source whose only braces are in a string stays broken.
            "broken.py": 'print(f"{{x}}")\ndef broken(:\n',
            "ok.py": "def ok():\n    return 1\n",
        }
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        for name, text in files.items():
            (root / name).write_text(text)
        result = analyze_repository(root, repository_id="r")
        after, noted = settled(result, root)
        self.assertEqual(
            sorted((d.code, d.file) for d in noted if d.code == TEMPLATE_SOURCE),
            [(TEMPLATE_SOURCE, "client.py"), (TEMPLATE_SOURCE, "index.ts")],
        )
        self.assertEqual({d.file for d in after.diagnostics}, {"broken.py"})
        self.assertNotIn("client.py", {c.file for c in after.coverage})

    def test_a_components_script_is_checked_as_the_engine_reads_it(self):
        # tree-sitter-typescript 0.23 cannot parse a tuple type argument of
        # an import type; the compiler parses the component's script blocks
        # (its markup blanked), not the component file.
        script = (
            "  type P = { children?: import('svelte').Snippet<[{ n: number }]> };\n"
            "  let { children }: P = $props();\n"
        )
        files = {
            "Row.svelte": f'<script lang="ts">\n{script}</script>\n<p>{{1}}</p>\n',
            "Row.vue": f'<script setup lang="ts">\n{script}</script>\n'
            "<template><p>{{ 1 }}</p></template>\n",
            "Broken.vue": '<script setup lang="ts">\nlet x = ;\n</script>\n'
            "<template><p /></template>\n",
        }
        before, (after, gaps) = self.analyze(files)
        self.assertEqual(
            {d.file for d in before.diagnostics if d.code == "syntax_error"},
            {"Row.svelte", "Row.vue", "Broken.vue"},
        )
        self.assertEqual({g.file for g in gaps}, {"Row.svelte", "Row.vue"})
        self.assertEqual({d.file for d in after.diagnostics}, {"Broken.vue"})


if __name__ == "__main__":
    unittest.main()


class ContractToolGrammarGapTests(unittest.TestCase):
    """The contract tools parse the source themselves and apply the same
    rule; a partial run names each file that made it partial."""

    def run_tool(self, tool, files):
        import asyncio

        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        for name, text in files.items():
            (root / name).write_text(text)
        return asyncio.run(
            tool(root).analyze("r", languages={"go", "javascript", "typescript"})
        )

    def test_contract_tools_publish_over_grammar_gaps(self):
        from deepthought.analysis.tools.data_contracts.tool import DataContractTool
        from deepthought.analysis.tools.service_contracts.tool import (
            ServiceContractTool,
        )

        for tool in (ServiceContractTool, DataContractTool):
            with self.subTest(tool=tool.__name__):
                output = self.run_tool(tool, FILES)
                metrics = output.metadata.custom_metrics
                self.assertEqual(metrics["analysis_status"], "succeeded")
                warnings = output.metadata.warnings
                for name in ("deadline.go", "sandbox.test.mjs"):
                    self.assertTrue(
                        any(w.startswith(f"grammar_gap: {name}") for w in warnings),
                        warnings,
                    )

    def test_a_partial_run_names_the_broken_file(self):
        from deepthought.analysis.tools.data_contracts.tool import DataContractTool
        from deepthought.analysis.tools.service_contracts.tool import (
            ServiceContractTool,
        )

        broken = {**FILES, "broken.go": "package p\n\nfunc Broken( {\n}\n"}
        for tool in (ServiceContractTool, DataContractTool):
            with self.subTest(tool=tool.__name__):
                output = self.run_tool(tool, broken)
                self.assertEqual(
                    output.metadata.custom_metrics["analysis_status"], "partial"
                )
                self.assertTrue(
                    any(
                        w.startswith("syntax_error: broken.go")
                        for w in output.metadata.warnings
                    ),
                    output.metadata.warnings,
                )


class RubyGrammarGapTests(unittest.TestCase):
    @unittest.skipUnless(__import__("shutil").which("ruby"), "needs ruby")
    def test_ruby_checks_its_own_syntax(self):
        # Ruby 3.1's anonymous block argument; hatchet's Ruby SDK uses it.
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        (root / "forward.rb").write_text(
            "def make(name, **opts, &)\n"
            "  Task.new(\n    name: name,\n    **opts,\n    &\n  )\nend\n"
        )
        (root / "broken.rb").write_text("def broken(\n  a\n")
        result = analyze_repository(root, repository_id="r", languages=("ruby",))
        after, gaps = with_grammar_gaps(result, root)
        self.assertEqual([g.file for g in gaps], ["forward.rb"])
        self.assertEqual(
            [(d.code, d.file) for d in after.diagnostics],
            [("syntax_error", "broken.rb")],
        )


class OutsideFocusTests(unittest.TestCase):
    def test_a_syntax_error_outside_the_focus_languages_is_a_warning(self):
        from deepthought.analysis.engine.grammar_gaps import OUTSIDE_FOCUS, settled

        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        (root / "broken.rb").write_text("def broken(\n  a\n")
        (root / "Broken.java").write_text("class Broken { void f( }\n")
        (root / "app.go").write_text("package app\n\nfunc Run() {}\n")
        result = analyze_repository(
            root, repository_id="r", languages=("go", "java", "ruby")
        )
        self.assertEqual(result.status, "partial")
        # No parser settles either file: Ruby's rejects it, Java has none.
        after, notes = settled(result, root)
        self.assertEqual(after.status, "succeeded")
        self.assertEqual(
            sorted((n.code, n.file) for n in notes),
            [(OUTSIDE_FOCUS, "Broken.java"), (OUTSIDE_FOCUS, "broken.rb")],
        )
        # A focus language's syntax error still holds the run back.
        (root / "broken.go").write_text("package app\n\nfunc Broken( {\n}\n")
        result = analyze_repository(
            root, repository_id="r", languages=("go", "java", "ruby")
        )
        after, _ = settled(result, root)
        self.assertEqual(after.status, "partial")
        self.assertEqual(
            [(d.code, d.file) for d in after.diagnostics],
            [("syntax_error", "broken.go")],
        )


class GeneratedOversizeTests(unittest.TestCase):
    def test_an_oversized_generated_file_is_left_out(self):
        import subprocess

        from deepthought.analysis.engine.grammar_gaps import GENERATED_OVERSIZE, settled

        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        (root / ".gitattributes").write_text("gen/** linguist-generated\n")
        (root / "gen").mkdir()
        big = "package gen\n\n" + "// padding\n" * 400
        (root / "gen" / "big.go").write_text(big)
        (root / "big.go").write_text(big)
        (root / "app.go").write_text("package app\n\nfunc Run() {}\n")
        # Gitpod's protoc output is 2.7 MB against the 2 MB default limit.
        result = analyze_repository(root, repository_id="r", max_file_bytes=1000)
        self.assertEqual(result.status, "partial")
        after, notes = settled(result, root)
        # The hand-written oversized file still makes the run partial.
        self.assertEqual(after.status, "partial")
        self.assertEqual(
            [(d.code, d.file) for d in after.diagnostics], [("file_limit", "big.go")]
        )
        self.assertEqual(
            [(n.code, n.file) for n in notes], [(GENERATED_OVERSIZE, "gen/big.go")]
        )
        self.assertNotIn("gen/big.go", {c.file for c in after.coverage})
        (root / "big.go").unlink()
        result = analyze_repository(root, repository_id="r", max_file_bytes=1000)
        after, notes = settled(result, root)
        self.assertEqual(after.status, "succeeded")
