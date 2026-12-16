"""Values that may be one of several strings: a conditional's branches and
the literals the TypeScript checker narrows a name to (a switch case or an
equality test on it). A messaging site given one takes each; anywhere else
the value stays unknown."""

import importlib.util
from pathlib import Path
import tempfile
import unittest

from deepthought.analysis.adapters.languages.typescript import facts as ts_facts
from deepthought.analysis.tools.service_contracts.values.folding import (
    ALTERNATIVES,
    PLACEHOLDER,
    Folder,
    alternatives_fold,
    compiler_values,
    lists_fold,
)
from typescript_ready import needs_typescript

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_typescript"
)

SWITCH = b"""type Created = { name: "items.create"; id: string };
type Updated = { name: "items.update"; id: string };
type Removed = { name: "items.delete"; id: string };
type Event = Created | Updated | Removed;
declare function send(name: string): void;

export function relay(event: Event) {
  switch (event.name) {
    case "items.create":
    case "items.update":
      send(event.name);
      break;
    case "items.delete":
      send(event.name);
      break;
  }
}

export function kind(value: string) {
  if (value === "a.one" || value === "a.two") {
    send(value);
  }
}

// A declared union is every value the code allows, not one it chose.
export function declared(name: "b.one" | "b.two") {
  send(name);
}

// Nor is a type parameter's constraint: each caller passes its own.
export function generic<T extends "c.one" | "c.two">(name: T) {
  send(name);
}
"""


def _argument(tree, content, line):
    """The first argument of the call on (1-based) ``line``."""
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        if node.type == "call_expression" and node.start_point[0] + 1 == line:
            arguments = node.child_by_field_name("arguments")
            return arguments.named_children[0]
        stack.extend(node.children)
    raise AssertionError(f"no call on line {line}")


@unittest.skipUnless(READY, "tree-sitter-typescript is not installed")
class ConditionalTests(unittest.TestCase):
    SOURCE = b"""const a = ready ? "jobs.start" : "jobs.wait";
const b = ready ? "jobs.start" : "jobs.start";
const c = ready ? "jobs.start" : other;
const d = "x." + (ready ? "one" : "two");
"""

    def setUp(self):
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        self.tree = make_parser("typescript", ".ts").parse(self.SOURCE)

    def value(self, line):
        node = self.tree.root_node.named_children[line - 1]
        declarator = node.named_children[0]
        return Folder("typescript", self.tree.root_node, self.SOURCE).evaluate(
            declarator.child_by_field_name("value")
        )

    def test_branches_are_alternatives_only_where_values_are_used_one_at_a_time(self):
        self.assertEqual(self.value(1), PLACEHOLDER)
        with alternatives_fold():
            self.assertEqual(self.value(1), "jobs.start" + ALTERNATIVES + "jobs.wait")
        with lists_fold():
            self.assertEqual(self.value(1), "jobs.start" + ALTERNATIVES + "jobs.wait")

    def test_equal_branches_are_one_value_and_unknown_ones_none(self):
        with alternatives_fold():
            self.assertEqual(self.value(2), "jobs.start")
            self.assertEqual(self.value(3), PLACEHOLDER)

    def test_text_around_alternatives_gives_each_text(self):
        self.assertEqual(self.value(4), "x." + PLACEHOLDER)
        with alternatives_fold():
            self.assertEqual(self.value(4), "x.one" + ALTERNATIVES + "x.two")

    def test_too_many_combined_alternatives_are_unknown(self):
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        source = (
            b"const e = "
            + b" + ".join(b'(r ? "a%d" : "b%d")' % (i, i) for i in range(5))
            + b";\n"
        )
        tree = make_parser("typescript", ".ts").parse(source)
        value = tree.root_node.named_children[0].named_children[0]
        with alternatives_fold():
            found = Folder("typescript", tree.root_node, source).evaluate(
                value.child_by_field_name("value")
            )
        # 32 texts: past the limit, unknown text.
        self.assertNotIn(ALTERNATIVES, found)
        self.assertIn(PLACEHOLDER, found)


@unittest.skipUnless(READY, "tree-sitter-typescript is not installed")
class DecidedConditionTests(unittest.TestCase):
    """A condition testing a known string picks its branch."""

    def values(self, language, suffix, source):
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        tree = make_parser(language, suffix).parse(source)
        folder = Folder(language, tree.root_node, source)
        found = {}
        stack = [tree.root_node]
        while stack:
            node = stack.pop()
            if node.type in ("variable_declarator", "assignment"):
                name = node.child_by_field_name(
                    "left" if language == "python" else "name"
                )
                value = node.child_by_field_name(
                    "right" if language == "python" else "value"
                )
                found[name.text.decode()] = folder.evaluate(value)
            stack.extend(node.named_children)
        return found

    def test_script_string_tests_and_comparisons(self):
        found = self.values(
            "typescript",
            ".ts",
            b"""const path = "/api/x";
const lead = path.startsWith("/") ? path : `/${path}`;
const tail = !path.endsWith("/") ? path + "/" : path;
const same = path === "/api/x" ? "a" : "b";
const has = path.includes("api") ? "a" : "b";
const env = process.env.X;
const open = env.startsWith("/") ? env : "/" + env;
const base = env + "/x";
const ends = base.endsWith("/x") ? "a" : "b";
""",
        )
        self.assertEqual(found["lead"], "/api/x")
        self.assertEqual(found["tail"], "/api/x/")
        self.assertEqual(found["same"], "a")
        self.assertEqual(found["has"], "a")
        # Unknown text the test reads leaves it open.
        self.assertEqual(found["open"], PLACEHOLDER)
        # Known text where the test reads settles it.
        self.assertEqual(found["ends"], "a")

    def test_python_string_tests(self):
        found = self.values(
            "python",
            ".py",
            b"""path = "api/x"
lead = path if path.startswith("/") else "/" + path
has = "a" if "api" in path else "b"
tail = "a" if not path.endswith("x") else "b"
""",
        )
        self.assertEqual(found["lead"], "/api/x")
        self.assertEqual(found["has"], "a")
        self.assertEqual(found["tail"], "b")


@unittest.skipUnless(READY, "tree-sitter-typescript is not installed")
class NarrowedTests(unittest.TestCase):
    @needs_typescript
    def test_the_checker_narrows_a_name_to_the_literals_tested(self):
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "relay.ts").write_bytes(SWITCH)
            facts = ts_facts.collect(root, ["relay.ts"])
        tree = make_parser("typescript", ".ts").parse(SWITCH)
        with compiler_values({SWITCH: facts.values.get("relay.ts", {})}):

            def value(line):
                return Folder("typescript", tree.root_node, SWITCH).evaluate(
                    _argument(tree, SWITCH, line)
                )

            with alternatives_fold():
                # Two cases share a body: either name.
                self.assertEqual(
                    value(11), "items.create" + ALTERNATIVES + "items.update"
                )
                # One case: its name, as before.
                self.assertEqual(value(14), "items.delete")
                # An equality test on a string.
                self.assertEqual(value(21), "a.one" + ALTERNATIVES + "a.two")
                self.assertEqual(value(27), PLACEHOLDER)
                self.assertEqual(value(32), PLACEHOLDER)
            # Elsewhere a narrowed name stays unknown.
            self.assertEqual(value(11), PLACEHOLDER)
            self.assertEqual(value(14), "items.delete")


if __name__ == "__main__":
    unittest.main()
