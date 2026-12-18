"""The shape comparison of plan steps: a header given by a step against the
header the graph holds, the same in every focus language."""

import unittest

from deepthought.planning import shape as plan_shape
from deepthought.planning.shape import compare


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

    def test_go_result_names_and_any_keep_the_shape(self):
        # What callers receive and pass is the same: result names and the
        # any alias of interface{} are not a shape change.
        self.check(
            [
                (
                    "func Process(r Req) (model.Book, bool, error)",
                    "func Process(r Req) (book model.Book, fatal bool, err error)",
                    "same",
                ),
                ("func F() error", "func F() (err error)", "same"),
                ("func F() (a, b int)", "func F() (int, int)", "same"),
                (
                    "func F() (chan int, error)",
                    "func F() (c chan int, err error)",
                    "same",
                ),
                ("func F(m interface{}) int", "func F(m any) int", "same"),
                ("func F() (int, error)", "func F() (n string, err error)", "changed"),
            ]
        )

    def test_a_javascript_function_value_keeps_its_name_past_async(self):
        self.check(
            [
                ("const connect = () =>", "const connect = async () =>", "same"),
                ("const f = function (a) {", "const f = async function (a) {", "same"),
                ("const f = (a) =>", "const f = (a, b) =>", "changed"),
                ("const f = (a) =>", "const g = (a) =>", "renamed"),
            ]
        )

    def test_defaults_and_written_result_types_keep_the_shape(self):
        self.check(
            [
                (
                    "def h(key: str = Security(Header())) -> str:",
                    "def h(key: str = Security(Header(name=KEY))) -> str",
                    "compatible",
                ),
                ("function f(a = 1) {", "function f(a = 2) {", "compatible"),
                (
                    "def get(kind: Type[Base]) -> Callable:",
                    "def get(kind: Type[Base]) -> Callable[[Conn], Base]",
                    "compatible",
                ),
                (
                    "function f(a: () => void) {",
                    "function f(a: () => number) {",
                    "changed",
                ),
                ("def f(a=1):", "def f(b=1):", "changed"),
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

    def test_a_renamed_parameter_keeps_the_shape_where_callers_pass_by_position(self):
        self.assertEqual(
            compare(
                "func f(s Svc, a, b string, ok bool) int",
                "func f(s Svc, a, b string, seen bool) int",
            )[0],
            "compatible",
        )
        self.assertEqual(
            compare("function f(a: number)", "function f(n: number)")[0], "compatible"
        )
        # Python callers may pass a parameter by its name.
        self.assertEqual(compare("def f(a, b)", "def f(a, c)")[0], "changed")
        self.assertEqual(
            compare("function f(a: number)", "function f(a: string)")[0], "changed"
        )

    def test_writing_down_an_inferred_result_keeps_the_shape(self):
        self.assertEqual(
            compare("function f(x)", "function f(x): Promise<number>")[0], "compatible"
        )
        self.assertEqual(compare("def f(x)", "def f(x) -> int")[0], "compatible")
        # A Go header without a result returns nothing.
        self.assertEqual(compare("func f(x int)", "func f(x int) error")[0], "changed")

    def test_no_parameter_list_is_unknown(self):
        self.assertEqual(compare("const LIMIT", "const LIMIT")[0], "unknown")


if __name__ == "__main__":
    unittest.main()


class HeaderMembersTest(unittest.TestCase):
    def test_members_a_type_header_lists(self):
        cases = {
            "type F = { id: string; label?: string; nested?: { a: number } };": [
                "id",
                "label",
                "nested",
            ],
            "interface X { readonly a: number; get b(): string; c(x: number): void; [k: string]: any }": [
                "a",
                "b",
                "c",
            ],
            'type F struct {\n\tID string\n\tA, B int `json:"a"`\n\tio.Reader\n}': [
                "ID",
                "A",
                "B",
            ],
            "export class F {\n  @Prop({ type: () => File })\n  photo?: File;\n\n"
            "  @Transform(({ value }) => value.trim())\n  email?: string;\n}": [
                "photo",
                "email",
            ],
            "class F:\n    id: str\n    target: str = ''\n    def label(self) -> str: ...": [
                "id",
                "target",
                "label",
            ],
        }
        for header, names in cases.items():
            with self.subTest(header=header):
                self.assertEqual(plan_shape.header_members(header), names)

    def test_added_members_are_those_the_type_does_not_hold(self):
        header = "type F = { id: string; value: string; target?: string; ...rest };"
        self.assertEqual(
            plan_shape.added_members(header, ["F.id", "F.value"]), ["target"]
        )
        self.assertEqual(plan_shape.added_members("type F = string", ["F.id"]), [])
