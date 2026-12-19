"""Where the values a changed check is given start
(``planning.statements.origins``), read from the call links' argument
sources the same way in every language."""

import asyncio
import unittest

from deepthought.planning import statements as st


def _fn(
    ident,
    file,
    name,
    signature="",
    code="",
    start=1,
    serves=(),
    outer=None,
    spans=None,
):
    return {
        "spans": spans,
        "id": ident,
        "file": file,
        "name": name,
        "kind": "Function",
        "signature": signature,
        "code": code,
        "start": start,
        "serves": list(serves),
        "outer": outer,
    }


class _Graph:
    """Answers the two origin queries from functions and call links
    ``(caller, callee, line, value_from, link)``."""

    def __init__(self, functions, calls):
        self.functions = {f["id"]: f for f in functions}
        self.calls = calls

    async def run(self, query, params):
        if query == st._ORIGIN_CALLERS:
            rows = []
            for caller, callee, line, value_from, link in self.calls:
                if callee not in params["ids"]:
                    continue
                d, x = self.functions[caller], self.functions[callee]
                outer = self.functions.get(d["outer"]) if d["outer"] else None
                rows.append(
                    {
                        "callee": callee,
                        "via": x["name"],
                        "line": line,
                        "callee_file": x["file"],
                        "callee_kind": x["kind"],
                        "callee_line": x["start"],
                        "outer": outer["id"] if outer else None,
                        "outer_name": outer["name"] if outer else None,
                        "value_from": value_from,
                        "link": link,
                        "signature": d["signature"],
                        "code": d["code"],
                        "start": d["start"],
                        "top_level": d["spans"] is not None,
                        "file_serves": [
                            name
                            for first, last, name in d["spans"] or ()
                            if first <= line <= last
                        ],
                        "id": d["id"],
                        "file": d["file"],
                        "name": d["name"],
                        "kind": d["kind"],
                    }
                )
            return _Result(rows)
        if query == st._ANSWERS:
            return _Result([])
        if query == st._ORIGIN_ENTRY:
            return _Result(
                [
                    {
                        "id": i,
                        "qualified_name": self.functions[i]["name"],
                        "serves": self.functions[i]["serves"],
                        "called": any(c[1] == i for c in self.calls),
                    }
                    for i in params["ids"]
                ]
            )
        if query == st._ROUTE_MIDDLEWARE:
            return _Result([{"pairs": []}])
        if "AnalysisSnapshot" in query:
            # No complete snapshot: facts read each time.
            return _Result([])
        raise AssertionError(query)


class _Record(dict):
    def data(self):
        return dict(self)


class _Result:
    def __init__(self, rows):
        self.rows = [_Record(r) for r in rows]

    def __aiter__(self):
        return self._each()

    async def _each(self):
        for r in self.rows:
            yield r


def _trace(functions, calls, positions=None, guards=None):
    return asyncio.run(
        st.origins(
            _Graph(functions, calls), ["check"], positions, "r", "s", guards=guards
        )
    )


CHECK = _fn("check", "store.py", "find_by_filter")


class OriginsTests(unittest.TestCase):
    def test_a_handler_parameter_reaches_the_check_through_a_service(self):
        found = _trace(
            [
                CHECK,
                _fn("svc", "svc.go", "Service.Lookup"),
                _fn("h", "api.go", "handleLookup", serves=["POST /lookup"]),
            ],
            [
                ("svc", "check", 12, ["0:11,p0"], "CALLS"),
                ("h", "svc", 30, ["0:28,p0"], "CALLS"),
            ],
        )
        self.assertEqual(
            [(e["name"], e["origin"], e["path"]) for e in found["entries"]],
            [("handleLookup", "serves", ["handleLookup", "Service.Lookup"])],
        )
        self.assertEqual(found["settled"], [])
        words = st.origin_words(found["entries"][0], "find_by_filter")
        self.assertIn("from POST /lookup", words)
        self.assertIn("handleLookup -> Service.Lookup -> find_by_filter", words)

    def test_a_file_line_inside_a_route_it_registers_serves_that_route(self):
        # A handler written as a function literal in the call registering
        # it is no declaration: its calls come from the file's own lines,
        # within the lines the route's registration spans.
        module = _fn(
            "m",
            "router.ts",
            "router.ts",
            spans=[(4, 8, "GET /notes"), (9, 12, "POST /notes")],
        )
        found = _trace(
            [CHECK, module],
            [("m", "check", 6, ["0:6"], "CALLS")],
        )
        self.assertEqual(
            [(e["origin"], e["serves"]) for e in found["entries"]],
            [("serves", ["GET /notes"])],
        )
        found = _trace(
            [CHECK, module],
            [("m", "check", 2, ["0:2"], "CALLS")],
        )
        self.assertEqual(
            [(e["origin"], e["serves"]) for e in found["entries"]],
            [("uncalled", [])],
        )

    def test_a_caller_handing_a_value_its_code_builds_is_settled(self):
        found = _trace(
            [
                CHECK,
                _fn(
                    "job",
                    "jobs.ts",
                    "nightly",
                    signature="function nightly()",
                    code="function nightly() {\n  const f = defaultFilter();\n  find(f);\n}",
                    start=5,
                ),
                _fn("runner", "main.ts", "main"),
            ],
            [
                ("job", "check", 7, ["0:6"], "CALLS"),
                ("runner", "job", 2, None, "CALLS"),
            ],
        )
        self.assertEqual(found["entries"], [])
        self.assertEqual([s["name"] for s in found["settled"]], ["nightly"])

    def test_only_the_checked_position_is_followed(self):
        found = _trace(
            [
                CHECK,
                _fn(
                    "c",
                    "a.py",
                    "caller",
                    code="def caller(x):\n    find(x, 3)",
                    start=1,
                ),
                _fn("top", "b.py", "top"),
            ],
            [
                # The checked value (position 1) is built here; position 0
                # comes from the caller's parameter.
                ("c", "check", 3, ["0:p0", "1:2"], "CALLS"),
                ("top", "c", 9, ["0:8"], "CALLS"),
            ],
            positions={1},
        )
        self.assertEqual([s["name"] for s in found["settled"]], ["caller"])

    def test_values_read_from_the_codes_own_object_are_not_settled(self):
        for signature, line in (
            ("def run(self)", "        q = self.query"),
            ("func (s *Job) Run()", "\tq := s.query"),
        ):
            found = _trace(
                [
                    CHECK,
                    _fn(
                        "m",
                        "job",
                        "Job.run",
                        signature=signature,
                        code=f"x\n{line}\ny",
                        start=1,
                    ),
                    _fn("top", "main", "main"),
                ],
                [
                    ("m", "check", 3, ["0:2"], "CALLS"),
                    ("top", "m", 1, None, "CALLS"),
                ],
            )
            self.assertEqual(found["settled"], [])
            self.assertEqual([e["origin"] for e in found["entries"]], ["held"])

    def test_a_parameter_taken_apart_is_followed_to_the_callers(self):
        found = _trace(
            [
                CHECK,
                _fn(
                    "h",
                    "routes.js",
                    "update",
                    signature="async function update({ body }, res)",
                    code="async function update({ body }, res) {\n  find_by_filter(body.filter);\n}",
                ),
                _fn("top", "app.js", "boot"),
            ],
            [
                ("h", "check", 2, ["0:2"], "CALLS"),
                ("top", "h", 1, ["0:1"], "CALLS"),
            ],
        )
        self.assertEqual(found["settled"], [])
        self.assertEqual(
            [(e["name"], e["path"]) for e in found["entries"]],
            [("boot", ["boot", "update"])],
        )

    def test_code_handed_on_as_a_value_is_where_its_arguments_come_in(self):
        found = _trace(
            [
                CHECK,
                _fn("dep", "deps.py", "get_item_from_path", start=20),
                _fn("r1", "routes.py", "read_item"),
                _fn("r2", "routes.py", "delete_item"),
            ],
            [
                ("dep", "check", 24, ["0:p0"], "CALLS"),
                ("r1", "dep", 5, None, "REFERENCES_FUNCTION"),
                ("r2", "dep", 9, None, "REFERENCES_FUNCTION"),
            ],
        )
        self.assertEqual(
            [(e["name"], e["origin"]) for e in found["entries"]],
            [("get_item_from_path", "handed")],
        )

    def test_a_nested_function_follows_what_its_outer_function_was_given(self):
        found = _trace(
            [
                CHECK,
                _fn("outer", "app.py", "make_handler"),
                _fn(
                    "inner",
                    "app.py",
                    "make_handler.handle",
                    code="def handle():\n    find_by_filter(settings)",
                    start=3,
                    outer="outer",
                ),
            ],
            [
                ("inner", "check", 4, ["0:4"], "CALLS"),
                # The outer function hands the inner one on (returns it).
                ("outer", "inner", 5, None, "REFERENCES_FUNCTION"),
            ],
        )
        self.assertEqual(found["settled"], [])
        self.assertEqual(
            [(e["name"], e["origin"]) for e in found["entries"]],
            [("make_handler", "uncalled")],
        )

    def test_paths_through_a_planned_check_come_after_unguarded_ones(self):
        found = _trace(
            [
                CHECK,
                _fn("guard", "mw.ts", "sanitize"),
                _fn("a", "a.ts", "createThing", serves=["POST /things"]),
                _fn("b", "b.ts", "refreshJob", serves=["queue refresh"]),
            ],
            [
                ("guard", "check", 3, ["0:p0"], "CALLS"),
                ("a", "guard", 5, ["0:4,p0"], "CALLS"),
                ("b", "check", 8, ["0:7,p0"], "CALLS"),
            ],
            guards={"guard": "sanitize"},
        )
        self.assertEqual(
            [(e["name"], e["guarded"]) for e in found["entries"]],
            [("refreshJob", None), ("createThing", "sanitize")],
        )


if __name__ == "__main__":
    unittest.main()


class EntryOrderTest(unittest.TestCase):
    """Entry lines of a changed check: unguarded before guarded, and within
    a rank the entries history changed with the plan's code first."""

    def test_history_orders_entries_only_within_a_rank(self):
        from types import SimpleNamespace

        from deepthought.planning.loop import _stated_lines

        def row(group, file, rank, weight):
            return {
                "group": group,
                "group_label": group,
                "origin_rank": rank,
                "changed_with": weight,
                "place": SimpleNamespace(file=file, line=1, name="h"),
            }

        lines = _stated_lines(
            [
                row("cold", "a.py", 0, 0),
                row("warm", "b.py", 0, 0.5),
                row("guarded", "c.py", 1, 3.0),
            ]
        )
        self.assertEqual(
            [line.split(":")[0] for line in lines], ["warm", "cold", "guarded"]
        )


class RouteGuardsTests(unittest.TestCase):
    def test_each_function_lists_the_routes_running_it_first(self):
        class Tx:
            async def run(self, query, params):
                if query == st._ROUTE_MIDDLEWARE:
                    return _Result(
                        [
                            {
                                "pairs": [
                                    ["auth", "GET /a"],
                                    ["auth", "GET /b"],
                                    ["log", "GET /a"],
                                ]
                            }
                        ]
                    )
                return _Result([])

        scope = {"repo_url": "r", "snapshot_id": "s"}
        guards = asyncio.run(st._route_guards(Tx(), scope))
        self.assertEqual(guards, {"auth": ["GET /a", "GET /b"], "log": ["GET /a"]})
