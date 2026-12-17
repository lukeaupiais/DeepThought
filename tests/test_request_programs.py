"""Requests from a front end that shares a folder with its server: the two
are separate programs, and of the texts one call may send, the one a route
serves settles the others."""

from pathlib import Path
import tempfile
import unittest

from deepthought.analysis.tools.service_contracts.model import HttpRequest
from deepthought.analysis.tools.service_contracts.resolve import (
    RequestResolution,
    _settled_alternatives,
)
from deepthought.analysis.tools.service_contracts.tool import _programs


def _request(id, line, argument_from=("caller.ts:3",), alternatives=2):
    return HttpRequest(
        id=id,
        file="api.ts",
        line=line,
        column=4,
        caller_id=None,
        method="GET",
        url="/x",
        client="fetch",
        argument_from=argument_from,
        alternatives=alternatives,
    )


class SettledAlternativesTests(unittest.TestCase):
    def test_texts_of_a_call_that_links_are_not_unresolved_requests(self):
        requests = [
            _request("a", 10),
            _request("b", 10),
            _request("c", 10, ("caller.ts:9",)),
            # One text of its own at the same place.
            _request("d", 10, alternatives=1),
        ]
        resolutions = [
            RequestResolution("a", "linked", "route"),
            RequestResolution("b", "unresolved", reason="no_route"),
            RequestResolution("c", "unresolved", reason="no_route"),
            RequestResolution("d", "unresolved", reason="no_route"),
        ]
        settled = _settled_alternatives(requests, resolutions)
        self.assertEqual(
            [(r.status, r.reason) for r in settled],
            [
                ("linked", None),
                ("unresolved", "alternative_linked"),
                # Another call of the same helper: its own request.
                ("unresolved", "no_route"),
                ("unresolved", "no_route"),
            ],
        )


class ProgramsTests(unittest.TestCase):
    def test_a_front_end_and_a_server_in_one_folder_are_two_programs(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            (root / "package.json").write_text("{}")
            (root / "requirements.txt").write_text("django\n")
            (root / "web").mkdir()
            (root / "web" / "package.json").write_text("{}")
            program = _programs(root)
            self.assertNotEqual(program("static/app.ts"), program("server/urls.py"))
            self.assertEqual(program("static/a.ts"), program("static/b.tsx"))
            # A folder building one language family: its project.
            self.assertEqual(program("web/src/app.ts"), "web")
            # A file of no family the folder builds keeps the project.
            self.assertEqual(program("config/nginx.conf"), ".")


if __name__ == "__main__":
    unittest.main()
