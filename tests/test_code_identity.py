"""The same code across snapshots, whatever its position or name."""

import unittest

from deepthought.core.code_identity import fingerprint, own_name


class FingerprintTests(unittest.TestCase):
    def test_own_name_is_the_last_part(self):
        self.assertEqual(own_name("pkg.Store.save"), "save")
        self.assertEqual(own_name("repo::src/a.ts::Store#save()"), "save")
        self.assertEqual(own_name("helper"), "helper")
        self.assertEqual(own_name(""), "")

    def test_moved_or_renamed_code_keeps_its_fingerprint(self):
        cases = [
            (  # Python, nested one level deeper and renamed
                "def load(path):\n    if path:\n        return load(path[1:])\n",
                "    def read(path):\n        if path:\n            return read(path[1:])\n",
                "load",
                "read",
            ),
            (  # Go, tabs and blank lines
                "func Open(p string) error {\n\treturn check(p)\n}\n",
                "func open(p string) error {\n\n\treturn check(p)   \n}\n",
                "Open",
                "open",
            ),
            (  # TypeScript method moved to another class
                "save(key: string) {\n    return this.db.put(key);\n  }",
                "store(key: string) {\n      return this.db.put(key);\n    }",
                "Store.save",
                "Cache.store",
            ),
        ]
        for before, after, old, new in cases:
            with self.subTest(old):
                self.assertEqual(fingerprint(before, old), fingerprint(after, new))

    def test_any_other_change_changes_it(self):
        base = "def f(x):\n    if x:\n        g()\n    h()\n"
        self.assertNotEqual(
            fingerprint(base, "f"),
            fingerprint(base.replace("    h()", "        h()"), "f"),
        )
        self.assertNotEqual(
            fingerprint(base, "f"), fingerprint(base.replace("g()", "k()"), "f")
        )
        # Only whole words are blanked: a call to f_other is still text.
        self.assertNotEqual(
            fingerprint("def f():\n    f_other()\n", "f"),
            fingerprint("def f():\n    g_other()\n", "f"),
        )
        self.assertIsNone(fingerprint("   ", "f"))


if __name__ == "__main__":
    unittest.main()
