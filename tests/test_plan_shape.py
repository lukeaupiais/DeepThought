"""The shape comparison of plan steps: a header given by a step against the
header the graph holds, the same in every focus language."""

import unittest

from deepthought.plan_shape import compare


class ShapeCompareTests(unittest.TestCase):
    def check(self, cases):
        for old, new, expected in cases:
            with self.subTest(old=old, new=new):
                self.assertEqual(compare(old, new)[0], expected)

    def test_go(self):
        self.check(
            [
                ("func Load(id int) int", "func Load(id int) int", "same"),
                (
                    "func Load(id int) int",
                    "func Load(ctx context.Context, id int) int",
                    "changed",
                ),
                ("func Load(id int) int", "func Load(id int) (int, error)", "changed"),
                (
                    "func Load(id int) int",
                    "func Load(id int, opts ...Opt) int",
                    "compatible",
                ),
                (
                    "func (s *S) Run(ctx context.Context) error",
                    "func (s *S) Run(ctx context.Context) error",
                    "same",
                ),
                (
                    "func (s *S) Run(ctx context.Context) error",
                    "Run(ctx context.Context) error",
                    "same",
                ),
                (
                    "func (s *S) Run(ctx context.Context) error",
                    "func (s *S) Start(ctx context.Context) error",
                    "renamed",
                ),
            ]
        )

    def test_python(self):
        self.check(
            [
                ("def load(key):", "def load(key):", "same"),
                ("def load(key):", "def load(key, timeout=5):", "compatible"),
                ("def load(key):", "def load(key, *args, **kwargs):", "compatible"),
                ("def load(key):", "def load(key, timeout):", "changed"),
                (
                    "def load(key: str) -> str:",
                    "def load(key: str) -> bytes:",
                    "changed",
                ),
                ("def __init__(self, a):", "def __init__(self, a, b):", "changed"),
            ]
        )

    def test_typescript_and_javascript(self):
        self.check(
            [
                (
                    "function load(id: number): number",
                    "function load(id: number): number",
                    "same",
                ),
                (
                    "function load(id: number): number",
                    "function load(id: number, ctx?: Ctx): number",
                    "compatible",
                ),
                (
                    "function load(id: number): number",
                    "function load(id: number, n = 1): number",
                    "compatible",
                ),
                (
                    "function load(id: number): number",
                    "function load(ctx: Ctx, id: number): number",
                    "changed",
                ),
                (
                    "function load(id: number): number",
                    "function load(id: number): string",
                    "changed",
                ),
                ("async load(id) {", "async load(id, ...rest) {", "compatible"),
                ("const f = (a, b) =>", "const f = (a, b, c) =>", "changed"),
            ]
        )

    def test_no_parameter_list_is_unknown(self):
        self.assertEqual(compare("const LIMIT", "const LIMIT")[0], "unknown")


if __name__ == "__main__":
    unittest.main()
