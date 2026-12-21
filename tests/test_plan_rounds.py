"""How a plan's round words what it refused."""

import unittest

from deepthought.planning.reply import rounds


class RefusalTests(unittest.TestCase):
    def test_a_target_named_by_more_than_one_place_offers_them(self):
        lines = rounds.refusals(
            {
                "not_added": [
                    {
                        "target": "Article",
                        "says": "Nothing is named exactly Article.",
                        "did_you_mean": [
                            "a.ts:6 (Article, class)",
                            "b.js:15 (Article, value)",
                        ],
                    }
                ],
                "not_found": ["nowhere.go:3 Foo: not a place the plan reaches"],
            }
        )
        self.assertEqual(
            lines[0],
            "REFUSED  Article: Nothing is named exactly Article. Did you mean: "
            "a.ts:6 (Article, class), b.js:15 (Article, value)"
            " (send the part before the brackets, e.g. a.ts:6)",
        )
        self.assertEqual(
            lines[1], "REFUSED  nowhere.go:3 Foo: not a place the plan reaches"
        )


class AnsweredTests(unittest.TestCase):
    def test_a_line_is_answered_when_every_name_it_is_about_is_decided(self):
        answered = {"Bookmark": "covered by e2", "Options": "not_same"}
        self.assertEqual(
            rounds._answers("Bookmark, Options: stored in bookmark", answered),
            "covered by e2",
        )
        self.assertIsNone(
            rounds._answers("Bookmark, Account: stored in bookmark", answered)
        )

    def test_a_decision_on_the_route_answers_the_line_naming_it(self):
        answered = {"POST /api/articles/{slug}/comments": "change"}
        self.assertEqual(
            rounds._answers(
                "Comment: POST /api/articles/{slug}/comments takes it", answered
            ),
            "change",
        )

    def test_recorded_lines_say_what_a_call_wrote(self):
        self.assertEqual(
            rounds.recorded({"recorded": ["Bookmark: covered by e2"]}),
            ["RECORDED  Bookmark: covered by e2"],
        )
        self.assertEqual(rounds.recorded({}), [])


class OneInputQuestionTests(unittest.TestCase):
    def test_callers_leaving_out_a_new_input_are_one_question_at_the_step(self):
        from deepthought.planning import loop
        from deepthought.query import answer_format as fmt

        def row(file, line, name):
            return {
                "place": fmt.Place(file, line, name, ""),
                "kind": "stated",
                "auto": None,
                "asked": "input",
                "input_of": ("e3", "expires_in"),
            }

        reached = {
            "a.py:3": row("a.py", 3, "login"),
            "b.py:9": row("b.py", 9, "register"),
        }
        blocking = [
            ("s1: exact: step e3 ... pass no expires_in", ["a.py:3"]),
            ("s2: exact: step e3 ... pass no expires_in", ["b.py:9"]),
            ("other question", ["c.py:1"]),
        ]
        lines = loop._one_input_question(blocking, reached, {})
        self.assertEqual(len(lines), 2)
        text, anchors = lines[0]
        self.assertTrue(text.startswith("e3 depends on expires_in; 2 place(s)"))
        self.assertIn("login, register", text)
        self.assertIn("s1, s2", text)
        self.assertEqual(anchors, ["a.py:3", "b.py:9"])
        self.assertEqual(lines[1][0], "other question")
        # Decided callers are no longer asked.
        lines = loop._one_input_question(blocking[:1], reached, {"a.py:3": {}})
        self.assertEqual(lines, blocking[:1])


class AlikeTests(unittest.TestCase):
    def test_one_method_on_several_types_is_one_row(self):
        users = [
            {"id": "a", "name": "MySQL.Save", "file": "mysql.go", "line": 3},
            {"id": "b", "name": "PG.Save", "file": "pg.go", "line": 4},
            {"id": "c", "name": "Other.Load", "file": "o.go", "line": 5},
        ]
        rows = rounds._alike(users, {"a": ["POST /x"], "b": ["PUT /x"]})
        self.assertEqual(rows[0]["name"], "Save x2 (MySQL, PG)")
        self.assertEqual(rows[0]["serves"], ["POST /x", "PUT /x"])
        self.assertEqual(rows[1]["name"], "Other.Load")



class DefaultTests(unittest.TestCase):
    def test_a_default_or_optional_mark_says_what_callers_get(self):
        from deepthought.planning.loop import _defaulted, _param_text

        self.assertTrue(_defaulted("publish_at: Optional[datetime] = None", "publish_at"))
        self.assertTrue(_defaulted("parentId?: number", "parentId"))
        self.assertTrue(_defaulted("strict=False", "strict"))
        self.assertFalse(_defaulted("replies: Comment[]", "replies"))
        self.assertFalse(_defaulted("x: Dict[str, int]", "x"))
        self.assertFalse(_defaulted("id int", "id"))
        sig = "def f(self, *, a: int, b: Optional[str] = None) -> None"
        self.assertEqual("b: Optional[str] = None", _param_text(sig, "b").strip())


if __name__ == "__main__":
    unittest.main()


class MemberAddTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from unittest import mock

        from deepthought.planning import loop

        self.loop = loop
        self.record = {"service": object(), "repo_url": "r", "snapshot_id": "s"}
        self.patches = [
            mock.patch.object(rounds, "named", mock.AsyncMock(return_value=["t1"])),
            mock.patch.object(rounds, "_read", mock.AsyncMock(return_value=[{"n": 1}])),
        ]
        for p in self.patches:
            p.start()

    async def asyncTearDown(self):
        for p in self.patches:
            p.stop()

    async def test_adding_a_member_of_a_type_is_a_step_on_the_type(self):
        step = await self.loop._member_add(
            self.record,
            {"op": "add", "kind": "field", "name": "Article.saved: bool = False", "note": "n"},
        )
        self.assertEqual(
            step,
            {"op": "change_signature", "target": "Article", "parts": ["saved: bool = False"], "note": "n"},
        )

    async def test_the_owner_can_be_picked_by_where_it_is(self):
        step = await self.loop._member_add(
            self.record, {"op": "add", "name": "src/a.ts:5.author: User"}
        )
        self.assertEqual(step["target"], "src/a.ts:5")
        self.assertEqual(step["parts"], ["author: User"])

    async def test_a_new_method_stays_an_add(self):
        edit = {"op": "add", "kind": "method", "name": "Service.run", "uses": []}
        self.assertEqual(await self.loop._member_add(self.record, edit), edit)


class UntouchedTest(unittest.IsolatedAsyncioTestCase):
    async def test_a_step_adding_a_member_is_on_its_owner(self):
        steps = {"e1": {"op": "add", "kind": "method", "name": "Tags.mute"}}
        about = {"Tags": ["t"], "Users": ["u"]}
        lines = await rounds.untouched(None, about, {}, steps)
        self.assertEqual(lines[-1], "GOAL NAMES NO STEP IS ON  1 of 2: Users")
        steps["e2"] = {"op": "add", "kind": "field", "name": "Users.muted: bool"}
        self.assertEqual(await rounds.untouched(None, about, {}, steps), [])


class ReturnsManyTest(unittest.TestCase):
    def test_a_header_says_whether_it_returns_one_or_many(self):
        cases = {
            "func (db *DB) List(ctx context.Context) ([]model.Item, error)": True,
            "func (db *DB) Get(ctx context.Context, id int) (model.Item, bool, error)": False,
            "async findAll(): Promise<Article[]>": True,
            "async findOne(slug): Promise<ArticleRO>": False,
            "def list_notes() -> list[Note]:": True,
            "def get_note(note_id: int) -> Note:": False,
            "def f(x)": None,
        }
        for header, many in cases.items():
            self.assertEqual(rounds._returns_many(header), many, header)

    def test_a_cut_header_is_read_from_the_source(self):
        source = "async def get(\n    self,\n    *,\n    slug: str,\n) -> List[Article]:\n    pass\n"
        header = rounds._header("async def get(\n    self,…", source)
        self.assertTrue(rounds._returns_many(header))


class BoundaryCommitsTest(unittest.TestCase):
    def test_two_decisions_on_one_name_both_stand(self):
        def made(i, reason):
            return {
                "commit_id": i,
                "change": {"kind": "decide_boundary", "names": ["Note"], "reason": reason},
            }

        plan = {"commits": [made("c1", "no migration"), made("c2", "contract is additive")]}
        self.assertEqual(
            [c["reason"] for c in rounds.boundary_commits(plan)],
            ["no migration", "contract is additive"],
        )
        # The latest answers the line by name.
        self.assertEqual(rounds.boundary_decisions(plan)["Note"]["reason"], "contract is additive")
        plan["reverted"] = ["c2"]
        self.assertEqual(len(rounds.boundary_commits(plan)), 1)
class OpenReasonTest(unittest.TestCase):
    def test_uses_of_one_record_share_a_line_and_callers_are_pass_along(self):
        from deepthought.planning import loop

        self.assertEqual(
            loop._open_reason("reads Note.title, Note.body"),
            ("reads Note", ["title", "body"]),
        )
        self.assertEqual(loop._open_reason("reads Note.id")[0], "reads Note")
        self.assertEqual(
            loop._open_reason("uses type Note, Note.id"), ("uses type Note", ["id"])
        )
        # Members of two records stay as said.
        self.assertEqual(loop._open_reason("reads Note.id, User.id")[1], ())
        self.assertTrue(loop._passes_along("calls save_note"))
        self.assertTrue(loop._passes_along("step e4 changes what it uses"))
        self.assertFalse(loop._passes_along("reads Note"))
        self.assertFalse(loop._passes_along("step e4 shares notes with it: writes the same data"))
