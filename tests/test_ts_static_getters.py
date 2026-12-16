"""A static method without parameters that only returns a constant folds at
its calls, as a function without parameters does: an event class's
``static getName() { return 'x'; }`` names the event wherever
``Event.getName()`` is written."""

import tempfile
import unittest
from pathlib import Path

from deepthought.analysis.adapters.languages.typescript import facts as ts_facts
from typescript_ready import needs_typescript

EVENT = """export class PortfolioChanged {
  public static getName() {
    return 'portfolio.changed';
  }
  public name() {
    return 'instance';
  }
}
"""
USE = """import { PortfolioChanged } from './event';
export const a = PortfolioChanged.getName();
export const b = new PortfolioChanged().name();
"""


@needs_typescript
class StaticGetterTests(unittest.TestCase):
    def test_a_static_constant_method_folds_at_its_calls(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "event.ts").write_text(EVENT)
            (root / "use.ts").write_text(USE)
            facts = ts_facts.collect(root, ["event.ts", "use.ts"])
        values = facts.values.get("use.ts", {})
        content = USE.encode()
        found = {content[s:e].decode(): v for (s, e), v in values.items()}
        self.assertEqual(found.get("PortfolioChanged.getName()"), "portfolio.changed")
        # An instance method may be overridden: not folded.
        self.assertNotIn("new PortfolioChanged().name()", found)


if __name__ == "__main__":
    unittest.main()
