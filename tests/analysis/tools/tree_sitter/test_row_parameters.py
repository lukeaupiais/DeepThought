"""Which of a function's parameters the call on a row is given values
from (``syntax.row_parameters``), read from the function's text the same
way in every language."""

import unittest

from deepthought.analysis.tools.tree_sitter.syntax import row_parameters


class RowParametersTests(unittest.TestCase):
    def test_python(self):
        text = (
            "def notes_of(conn, owner):\n"
            "    return conn.execute(\n"
            '        "SELECT body FROM notes WHERE account_id = ?", (owner,)\n'
            "    ).fetchall()\n"
            "\n"
            "def recent(conn, limit):\n"
            '    return conn.execute("SELECT body FROM notes").fetchall()\n'
        )
        # The connection the call is made on is no value it is given.
        self.assertEqual(row_parameters("a.py", text, 1), {1})
        self.assertEqual(row_parameters("a.py", text, 2), {1})
        recent = "\n".join(text.splitlines()[5:])
        self.assertEqual(row_parameters("a.py", recent, 1), set())

    def test_typescript_through_a_local(self):
        text = (
            "async queryByTopicId(topicId: string) {\n"
            "    const id = topicId.trim();\n"
            "    return this.db.query.threads.findMany({\n"
            "      where: and(eq(threads.topicId, id), eq(threads.userId, this.userId)),\n"
            "    });\n"
            "  }"
        )
        self.assertEqual(row_parameters("a.ts", text, 3), {0})
        listing = (
            "async listAll(limit: number) {\n"
            "    return this.db.select().from(threads).where(eq(threads.userId, this.userId));\n"
            "  }"
        )
        self.assertEqual(row_parameters("a.ts", listing, 1), set())

    def test_javascript_object_key(self):
        text = (
            "export const comments = async (articleId) => {\n"
            "  return prisma.comment.findMany({\n"
            "    where: { articleId },\n"
            "  });\n"
            "};"
        )
        self.assertEqual(row_parameters("a.js", text, 2), {0})

    def test_go_reads_the_call_not_the_error_test(self):
        text = (
            "func (c *Core) DeleteBounces(ids []int, all bool, campID int) error {\n"
            "\tif _, err := c.q.DeleteBounces.Exec(pq.Array(ids), all, campID); err != nil {\n"
            "\t\treturn err\n"
            "\t}\n"
            "\tif err := out.LoadStats(c.q.GetCampaignStats); err != nil {\n"
            "\t\treturn err\n"
            "\t}\n"
            "\treturn nil\n"
            "}"
        )
        self.assertEqual(row_parameters("a.go", text, 1), {0, 1, 2})
        self.assertEqual(row_parameters("a.go", text, 4), set())

    def test_unread_text(self):
        self.assertIsNone(row_parameters("a.txt", "x", 0))
        self.assertIsNone(row_parameters("a.py", "def f(a):\n    return a\n", 9))


if __name__ == "__main__":
    unittest.main()
