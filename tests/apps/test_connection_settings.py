"""Where the database settings come from."""

import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from deepthought.apps.graph_cli import connection_settings


class ConnectionSettingsTests(unittest.TestCase):
    def read(self, text, **environ):
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder) / "deepthought" / "env"
            file.parent.mkdir()
            file.write_text(text)
            with patch.dict(
                os.environ, {"XDG_CONFIG_HOME": folder, **environ}, clear=True
            ):
                return connection_settings()

    FILE = "# db\nexport DEEPTHOUGHT_NEO4J_URI=bolt://h:1\nDEEPTHOUGHT_NEO4J_PASSWORD='a=b'\n"

    def test_the_file_stands_in_for_an_empty_environment(self):
        got = self.read(self.FILE, DEEPTHOUGHT_NEO4J_URI="")
        self.assertEqual((got["uri"], got["password"]), ("bolt://h:1", "a=b"))

    def test_the_environment_wins(self):
        got = self.read(self.FILE, DEEPTHOUGHT_NEO4J_URI="bolt://e:2")
        self.assertEqual(got["uri"], "bolt://e:2")

    def test_neither_is_refused(self):
        with self.assertRaises(ValueError):
            self.read("")
