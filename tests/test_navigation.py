import unittest

from deepthought.query import navigation


class OutlineTests(unittest.TestCase):
    def test_members_indent_under_their_holder_and_fields_join_its_line(self):
        rows = [
            {
                "line": 3,
                "end": 30,
                "kind": "Class",
                "name": "Store",
                "header": "class Store:",
                "used_from": 4,
            },
            {
                "line": 5,
                "end": 5,
                "kind": "Field",
                "name": "Store.rows",
                "header": None,
                "used_from": 2,
            },
            {
                "line": 7,
                "end": 12,
                "kind": "Method",
                "name": "Store.get",
                "header": "def get(self, key):",
                "used_from": 0,
            },
            {
                "line": 40,
                "end": 41,
                "kind": "Function",
                "name": "load",
                "header": None,
                "used_from": 1,
            },
        ]
        self.assertEqual(
            navigation.outline_text("svc/store.py", rows),
            "svc/store.py: 3 declaration(s)\n"
            "L3-30 class Store: (used from 4 place(s) in other files); "
            "fields: rows (used from 2)\n"
            "  L7-12 Method def get(self, key):\n"
            "L40-41 Function load (used from 1 place(s) in other files)",
        )

    def test_an_unknown_file_says_how_paths_are_written(self):
        self.assertIn(
            "relative to the repository root", navigation.outline_text("nope.go", [])
        )


class UsersTests(unittest.TestCase):
    def row(self, file, line, user, how="CALLS", code="x = get(k)"):
        return {
            "subject": "Store.get",
            "subject_file": "svc/store.py",
            "subject_line": 7,
            "what": "Store.get",
            "how": how,
            "file": file,
            "line": line,
            "user": user,
            "code": code,
        }

    def test_each_use_shows_its_line_code_before_tests(self):
        text = navigation.users_text(
            "svc/store.py:7",
            [
                self.row("tests/test_store.py", 9, "test_get"),
                self.row(
                    "svc/api.py", 20, "handle", code="  value   =  store.get(key)"
                ),
                self.row("svc/api.py", 20, "handle", how="USES_TYPE"),
            ],
        )
        self.assertEqual(
            text.splitlines(),
            [
                "Store.get (svc/store.py:7) is used at 2 place(s) in 2 file(s):",
                "svc/api.py:20 handle [calls get, uses_type get]: value = store.get(key)",
                "tests/test_store.py:9 test_get [calls get]: x = get(k)",
            ],
        )

    def test_a_long_list_says_how_many_and_how_to_narrow(self):
        rows = [self.row("svc/a.py", n, "f") for n in range(1, 150)]
        head = navigation.users_text("Store.get", rows, truncated=True).splitlines()
        self.assertIn("more than 149 place(s)", head[0])
        self.assertIn("the first 100 are shown", head[0])
        self.assertEqual(len(head), 101)

    def test_subjects_are_file_and_line_or_a_name(self):
        self.assertEqual(navigation._subject("a/b.ts:12"), ("a/b.ts", 12))
        self.assertEqual(navigation._subject("Store.get"), (None, "Store.get"))


if __name__ == "__main__":
    unittest.main()


class CodeTests(unittest.TestCase):
    def row(self, file="svc/store.py", line=7, name="Store.get"):
        return {
            "name": name,
            "kind": "Method",
            "file": file,
            "line": line,
            "end": line + 2,
            "code_start": line,
            "code": "def get(self, key):\n    found = self.rows[key]\n    return found",
        }

    def test_a_declaration_is_printed_with_its_line_numbers(self):
        self.assertEqual(
            navigation.code_text("svc/store.py:8", [self.row()]),
            "svc/store.py:7-9 Method Store.get\n"
            "7\tdef get(self, key):\n"
            "8\t    found = self.rows[key]\n"
            "9\t    return found",
        )

    def test_a_name_declared_in_many_places_lists_them(self):
        rows = [self.row(file=f"svc/s{i}.py") for i in range(5)]
        text = navigation.code_text("get", rows)
        self.assertTrue(text.startswith("get names 5 declarations"), text)
        self.assertIn("svc/s4.py:7 Method Store.get", text)
        self.assertNotIn("return found", text)

    def test_a_long_declaration_is_shown_around_the_line_asked(self):
        code = "\n".join(f"line {i}" for i in range(500))
        row = {**self.row(line=10), "end": 509, "code": code}
        text = navigation.code_text("svc/store.py:300", [row], 300)
        self.assertIn("500 lines; showing 200-399.", text)
        self.assertIn("code=svc/store.py:N", text)
        self.assertIn("300\tline 290", text)
        self.assertNotIn("199\t", text)
        self.assertNotIn("400\t", text)
        # By name, or at its first line: from the start.
        text = navigation.code_text("Store.get", [row])
        self.assertIn("showing 10-209.", text)
        self.assertIn("10\tline 0", text)
        # Near the end, the window ends with the declaration.
        text = navigation.code_text("svc/store.py:505", [row], 505)
        self.assertIn("showing 310-509.", text)

    def test_no_code_says_how_to_name_a_declaration(self):
        self.assertIn("file:line", navigation.code_text("nope", []))
