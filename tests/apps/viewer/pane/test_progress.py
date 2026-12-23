"""Which steps of a plan a working copy's diff carries out."""

import unittest

from deepthought.apps.viewer.pane.progress import written

DIFF = """\
diff --git a/app/store.x b/app/store.x
--- a/app/store.x
+++ b/app/store.x
@@ -10,4 +10,5 @@
 load
-  old
+  new
+  LateFee()
 end
 tail
diff --git a/db/schema.x b/db/schema.x
--- a/db/schema.x
+++ b/db/schema.x
@@ -1,3 +1,3 @@
 create orders
-  id
+  id, gift
 done
diff --git a/db/002.x b/db/002.x
new file mode 100644
--- /dev/null
+++ b/db/002.x
@@ -0,0 +1,1 @@
+alter invoices
"""


def step(key, role="changed", name=None, file=None):
    return key, {"key": key, "role": role, "name": name or key, "file": file}


class WrittenTests(unittest.TestCase):
    def test_code_is_written_once_a_line_in_it_changes(self):
        steps = [step("in", file="app/store.x"), step("out", file="app/store.x")]
        spans = {"in": (9, 12), "out": (30, 40)}
        self.assertEqual(written(steps, DIFF, spans, {}), {"in"})

    def test_a_table_is_written_where_it_is_declared_or_beside_it(self):
        files = {k: {"db/schema.x"} for k in ("orders", "invoices", "picks")}
        steps = [step(k) for k in files]
        self.assertEqual(written(steps, DIFF, {}, files), {"orders", "invoices"})

    def test_a_table_named_in_other_code_is_not_a_change_of_it(self):
        self.assertEqual(written([step("load")], DIFF, {}, {"load": {"db/x"}}), set())

    def test_something_new_is_written_once_an_added_line_names_it(self):
        steps = [step("LateFee", "added"), step("Late", "added"), step("load", "added")]
        self.assertEqual(written(steps, DIFF, {}, {}), {"LateFee"})

    def test_no_edits_carry_out_nothing(self):
        self.assertEqual(written([step("a", "added")], "", {}, {}), set())
