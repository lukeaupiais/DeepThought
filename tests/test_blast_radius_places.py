"""The places answer of getBlastRadius on a hand-built walk."""

import unittest

from deepthought.query.blast_radius import _places


def code(name, file, line):
    return {
        "name": name,
        "qualified_name": f"r::{file}::{name}",
        "file": file,
        "start_line": line,
    }


def walk(failure, extra=(), group=None):
    """redis <- Writer.save (uses it) <- Job.run (calls save); a table
    Writer.save writes <- Reader.load (reads it) <- Page.show (calls load,
    catches, falls back)."""
    nodes = {
        "redis": {
            "name": "redis",
            "qualified_name": "r::datastore::redis",
            "contract": True,
            "contract_kind": "Datastore",
        },
        "save": code("Writer.save", "svc/writer.ts", 3),
        "run": code("Job.run", "svc/job.ts", 5),
        "table": {
            "name": "items",
            "qualified_name": "r::db-table::items",
            "contract": True,
            "contract_kind": "DbTable",
        },
        "load": code("Reader.load", "web/reader.ts", 8),
        "show": code("Page.show", "web/page.ts", 2),
    }
    parent = {
        "save": ("redis", "USES_DATASTORE", 4, None, None, None),
        "run": ("save", "CALLS", 6, None, None, None),
        "table": ("save", "WRITES", 5, None, None, None),
        "load": ("table", "READS", 9, None, None, None),
        "show": ("load", "CALLS", 3, None, "try", "falls back to []"),
    }
    depth = {"redis": 0, "save": 1, "run": 2, "table": 2, "load": 3, "show": 4}
    for name, node, hop in extra:
        nodes[name], parent[name] = node, hop
        depth[name] = depth[hop[0]] + 1
    crossed = {"load", "show"} | {n for n, _, h in extra if h[0] in ("load", "show")}
    entries = [("main", None, "run"), ("uncalled", None, "show")]
    entries += [("api", f"GET /{n}", n) for n, _, _ in extra if n.startswith("e")]
    components = {
        n["file"]: n["file"].split("/")[0] + "/"
        for n in nodes.values()
        if n.get("file")
    }
    return _places(
        "redis",
        nodes["redis"],
        {"redis": nodes["redis"]},
        nodes,
        depth,
        parent,
        entries,
        components,
        set(),
        {
            "walk": "complete over the stored links",
            "unresolved_by_name": {},
            "ambiguous_calls_naming_these": 0,
        },
        {},
        failure,
        group,
        crossed,
    )


class PlacesTests(unittest.TestCase):
    def lines(self, answer):
        return sorted(line for g in answer["by_component"] for line in g["places"])

    def test_readers_of_what_a_failure_writes_get_stale_data(self):
        answer = walk(True)
        self.assertEqual(
            self.lines(answer),
            [
                "svc/job.ts:6 Job.run: calls Writer.save, the program fails",
                "svc/writer.ts:4 Writer.save: uses redis, "
                "the error passes to its callers",
                "web/page.ts:3 Page.show: calls Reader.load, "
                "works on stale or missing data from table items",
                "web/reader.ts:9 Reader.load: reads items, works on stale or missing data",
            ],
        )
        self.assertIn("2 work on stale or missing data", answer["says"])
        self.assertNotIn("handle the error", answer["says"])

    def test_a_change_lists_no_catch_outcome(self):
        lines = self.lines(walk(False))
        self.assertIn(
            "web/page.ts:3 Page.show: calls Reader.load, entry point: nothing "
            "in the graph calls it",
            lines,
        )

    def test_long_answers_list_fewer_lines_and_name_pass_on_examples(self):
        extra = []
        for i in range(400):
            extra.append(
                (
                    f"c{i}",
                    code(f"Caller{i}.go", f"web/d{i % 5}/c{i}.ts", 1),
                    ("load", "CALLS", 2, None, None, None),
                )
            )
            extra.append(
                (
                    f"p{i}",
                    code(f"Pass{i}.on", f"web/d{i % 5}/p{i}.ts", 1),
                    (f"c{i}", "CALLS", 3, None, None, None),
                )
            )
            extra.append(
                (
                    f"e{i}",
                    code(f"Api{i}.get", f"web/d{i % 5}/e{i}.ts", 1),
                    (f"p{i}", "CALLS", 4, None, None, None),
                )
            )
        answer = walk(False, extra)
        listed = sum(len(g["places"]) for g in answer["by_component"])
        self.assertLessEqual(listed, 260)
        # paste is complete: one line per file, every listed place's file.
        pasted = answer["paste"].split("\n")
        files = {line.split(":", 1)[0] for line in pasted[1:]}
        for g in answer["by_component"]:
            for line in g["places"]:
                self.assertIn(line.split(":", 1)[0], files)
        groups = [g for g in answer["by_component"] if g.get("only_pass_it_on")]
        self.assertTrue(groups)
        self.assertTrue(all(", e.g. " in g["only_pass_it_on"] for g in groups))
        self.assertTrue(any("more" in g for g in answer["by_component"]))

    def test_groups_show_where_the_change_crosses_in_and_entry_points_first(self):
        # Reader.load (web) reads the table; 60 helpers call it, each called
        # by a deeper helper; one API handler sits at the end of one chain.
        extra = []
        for i in range(60):
            extra.append(
                (
                    f"h{i}",
                    code(f"Helper{i}.get", f"web/h{i}.ts", 1),
                    ("load", "CALLS", 2, None, None, None),
                )
            )
            extra.append(
                (
                    f"d{i}",
                    code(f"Deep{i}.get", f"web/d{i}.ts", 1),
                    (f"h{i}", "CALLS", 3, None, None, None),
                )
            )
        extra.append(
            (
                "e0",
                code("Api.get", "web/api.ts", 1),
                ("d59", "CALLS", 4, None, None, None),
            )
        )
        answer = walk(True, extra)
        (web,) = [g for g in answer["by_component"] if g["component"] == "web/"]
        names = [line.split(" ", 1)[1].split(":", 1)[0] for line in web["places"]]
        # The reader where the data crosses in, then the API handler, then
        # the nearest plumbing; the deeper helpers are counted.
        self.assertEqual(names[:2], ["Reader.load", "Api.get"])
        self.assertTrue(all(n.startswith("Helper") for n in names[2:]), names)
        # paste names every place, those counted under "more" included.
        pasted = answer["paste"].split("\n")
        self.assertTrue(
            pasted[0].startswith("125 places in 125 files, most"), pasted[0]
        )
        self.assertIn("web/h7.ts: Helper7.get (2); stale data from table items", pasted)
        # Most consequential first: nearest the change, and at one distance
        # an entry point before plumbing.
        self.assertEqual(
            [line.split(":", 1)[0] for line in pasted[1:5]],
            ["svc/writer.ts", "svc/job.ts", "web/reader.ts", "web/h0.ts"],
        )
        self.assertEqual(
            pasted[3], "web/reader.ts: Reader.load (9); stale data (reads items)"
        )


if __name__ == "__main__":
    unittest.main()


class NoiseTests(unittest.TestCase):
    def test_mocks_are_counted_and_names_decide_nothing(self):
        # Test doubles (the ``mock`` source role) are counted, not listed.
        # Repository code is listed whatever it is called: a function named
        # ``info`` or ``inc``, or one in a ``metrics`` folder, can be the
        # code a change matters to. Code that only hands the value to a
        # logging, metrics or tracing library is left out earlier, by that
        # library (``_observers``).
        extra = [
            (
                "log",
                code("Logger.info", "web/util/logger.ts", 1),
                ("load", "PASSES_VALUE", 10, None, None, None),
            ),
            (
                "metric",
                code("inc", "web/metrics/stats.ts", 1),
                ("load", "PASSES_VALUE", 11, None, None, None),
            ),
            (
                "mock",
                code("MockReader.load", "web/__mocks__/reader.ts", 1),
                ("load", "CALLS", 2, None, None, None),
            ),
            (
                "named",
                code("MockReader.load", "web/reader_double.ts", 1),
                ("load", "PASSES_VALUE", 13, None, None, None),
            ),
            (
                "use",
                code("Render.view", "web/render.ts", 1),
                ("load", "PASSES_VALUE", 12, None, None, None),
            ),
        ]
        answer = walk(False, extra)
        lines = [line for g in answer["by_component"] for line in g["places"]]
        for listed in ("Logger.info", " inc", "Render.view", "reader_double.ts"):
            self.assertTrue(any(listed in x for x in lines), (listed, lines))
        self.assertFalse(any("__mocks__" in x for x in lines), lines)
        self.assertIn("1 place in 1 file in mocks and fakes", answer["says"])


class PassOnTests(unittest.TestCase):
    def test_value_receivers_and_caught_calls_are_listed(self):
        extra = [
            (
                "fwd",
                code("Svc.updateStatus", "web/svc.ts", 1),
                ("load", "PASSES_VALUE", 10, None, None, None),
            ),
            (
                "next",
                code("Svc.store", "web/svc.ts", 20),
                ("fwd", "PASSES_VALUE", 3, None, None, None),
            ),
            (
                "guard",
                code("Guard.check", "web/guard.ts", 1),
                ("load", "CALLS", 4, None, "try", "returns nothing (silent)"),
            ),
            (
                "top",
                code("Top.run", "web/top.ts", 1),
                ("guard", "CALLS", 2, None, None, None),
            ),
        ]
        answer = walk(False, extra)
        lines = " ".join(line for g in answer["by_component"] for line in g["places"])
        for name in ("Svc.updateStatus", "Svc.store", "Guard.check"):
            self.assertIn(name, lines)
        self.assertNotIn("Top.run", lines)
        self.assertIn("getBlastRadius(subject='redis', group=", answer["list_a_group"])


class SizeTests(unittest.TestCase):
    def test_a_group_listing_keeps_the_answer_size(self):
        import json

        extra = [
            (
                f"c{i}",
                code(f"VeryLongClassName{i}.someLongMethodName", f"web/f{i}.ts", 1),
                ("load", "CALLS", 2, None, None, None),
            )
            for i in range(1500)
        ]
        answer = walk(True, extra, group="web/")
        self.assertLess(len(json.dumps(answer)), 42000)
        (web,) = answer["by_component"]
        self.assertRegex(web["places"][-1], r"^and [\d,]+ more places in [\d,]+ files")

    def test_a_huge_walk_keeps_its_answer_near_its_size(self):
        import json

        extra = []
        for i in range(1500):
            extra.append(
                (
                    f"c{i}",
                    code(
                        f"VeryLongClassName{i}.someLongMethodName",
                        f"web/d{i % 40}/f{i}.ts",
                        1,
                    ),
                    ("load", "CALLS", 2, None, None, None),
                )
            )
        answer = walk(True, extra)
        self.assertLess(len(json.dumps(answer)), 45000)
        # The nearest files keep their names; the rest are paths, and past
        # what fits, a count with the call that lists them.
        head = answer["paste"].split("\n")[0]
        self.assertIn("each is its path and its count", head)


class ConsequenceTests(unittest.TestCase):
    def test_files_that_only_load_come_after_files_with_an_effect(self):
        from deepthought.query.answer_format import Place
        from deepthought.query.blast_radius import _consequence

        near = Place(
            "cmd/ssh.go",
            None,
            "cmd/ssh.go",
            "calls GetWSInfo",
            # Where the change crosses into the component: ranked high, but
            # only a module that loads.
            rank=1010,
            extra={"depth": 1, "hops": 0, "weak": True},
        )
        far = Place(
            "pkg/launch.go",
            12,
            "launch",
            "reads Info.CheckoutLocation",
            rank=3020,
            extra={
                "depth": 4,
                "hops": 2,
                "code": ("dir := info.CheckoutLocation", None),
            },
        )
        found = _consequence([near, far])
        self.assertEqual(found["order"], ["pkg/launch.go", "cmd/ssh.go"])
        self.assertEqual(
            found["effects"]["pkg/launch.go"],
            "reads Info.CheckoutLocation; line 12: `dir := info.CheckoutLocation`",
        )

    def test_a_line_in_the_code_that_hands_the_value_says_where_it_is(self):
        from deepthought.query.answer_format import Place
        from deepthought.query.blast_radius import _effect

        place = Place(
            "pkg/config.go",
            44,
            "NewConfigService",
            "gets the changed value from Run",
            rank=3020,
            extra={
                "code": ('cs := NewConfigService(root + "/.gitpod.yml")', "s.go:330")
            },
        )
        self.assertEqual(
            _effect(place),
            "gets the changed value from Run; at s.go:330: "
            '`cs := NewConfigService(root + "/.gitpod.yml")`',
        )

    def test_a_checked_module_call_still_comes_after_files_with_an_effect(self):
        nodes = {
            "env": {
                "name": "ROOT",
                "qualified_name": "r::env::ROOT",
                "contract": True,
                "contract_kind": "EnvironmentVariable",
            },
            "read": code("Config.Root", "sup/config.go", 4),
            "far": code("Status.update", "sup/status.go", 7),
            "farther": code("Git.status", "sup/git.go", 3),
            "mod": {
                "name": "cli/cmd/info.go",
                "qualified_name": "r::cli/cmd/info.go",
                "file": "cli/cmd/info.go",
                "file_node": True,
            },
        }
        parent = {
            "read": ("env", "READS_ENV", 4, None, None, None),
            "far": ("read", "PASSES_VALUE", 9, None, None, None),
            "farther": ("far", "PASSES_VALUE", 5, None, None, None),
            # A call in another component checked with ``if err != nil``.
            "mod": ("read", "CALLS", 12, None, "if err", None),
        }
        depth = {"env": 0, "read": 1, "far": 2, "mod": 2, "farther": 3}
        components = {
            "sup/config.go": "sup/",
            "sup/status.go": "sup/",
            "sup/git.go": "sup/",
            "cli/cmd/info.go": "cli/",
        }
        answer = _places(
            "ROOT",
            nodes["env"],
            {"env": nodes["env"]},
            nodes,
            depth,
            parent,
            [("module", None, "mod")],
            components,
            set(),
            {
                "walk": "complete over the stored links",
                "unresolved_by_name": {},
                "ambiguous_calls_naming_these": 0,
            },
            {},
            False,
            None,
        )
        files = [
            line.split(";")[0].split(":")[0] for line in answer["paste"].split("\n")[1:]
        ]
        self.assertEqual(
            files,
            ["sup/config.go", "sup/status.go", "sup/git.go", "cli/cmd/info.go"],
        )

    def test_files_that_act_on_a_change_come_before_files_that_pass_it_on(self):
        nodes = {
            "env": {
                "name": "ROOT",
                "qualified_name": "r::env::ROOT",
                "contract": True,
                "contract_kind": "EnvironmentVariable",
            },
            "read": code("Config.Root", "sup/config.go", 4),
            "far": code("Status.update", "sup/status.go", 7),
            "farther": code("Git.status", "sup/git.go", 3),
            "user": code("launch", "ide/launcher.go", 8),
            "rpc": {
                "name": "Info/Get",
                "qualified_name": "r::rpc::Info/Get",
                "contract": True,
                "contract_kind": "RpcMethod",
            },
            "client": code("GetInfo", "cli/client.go", 7),
            "mod": {
                "name": "cli/cmd/info.go",
                "qualified_name": "r::cli/cmd/info.go",
                "file": "cli/cmd/info.go",
                "file_node": True,
            },
        }
        parent = {
            "read": ("env", "READS_ENV", 4, None, None, None),
            "far": ("read", "PASSES_VALUE", 9, None, None, None),
            "farther": ("far", "PASSES_VALUE", 5, None, None, None),
            # Deeper, but reads a field the value went into.
            "user": ("farther", "READS_FIELD", 8, None, None, None),
            # A client of an RPC whose response carries the value: it gets
            # the whole response and reads no field of it.
            "rpc": ("read", "RESPONDS_VALUE", 4, None, None, None),
            "client": ("rpc", "REQUESTS", 7, None, None, None),
            # A call in another component checked with ``if err != nil``.
            "mod": ("read", "CALLS", 12, None, "if err", None),
        }
        depth = {
            "env": 0,
            "read": 1,
            "far": 2,
            "mod": 2,
            "farther": 3,
            "user": 4,
            "rpc": 2,
            "client": 3,
        }
        components = {
            "sup/config.go": "sup/",
            "sup/status.go": "sup/",
            "sup/git.go": "sup/",
            "cli/cmd/info.go": "cli/",
            "ide/launcher.go": "ide/",
            "cli/client.go": "cli/",
        }
        answer = _places(
            "ROOT",
            nodes["env"],
            {"env": nodes["env"]},
            nodes,
            depth,
            parent,
            [("module", None, "mod")],
            components,
            set(),
            {
                "walk": "complete over the stored links",
                "unresolved_by_name": {},
                "ambiguous_calls_naming_these": 0,
            },
            {},
            False,
            None,
            # Every value hop crosses data.
            {"far", "farther", "user"},
        )
        files = [
            line.split(";")[0].split(":")[0] for line in answer["paste"].split("\n")[1:]
        ]
        self.assertEqual(
            files,
            [
                "sup/config.go",
                "ide/launcher.go",
                "sup/status.go",
                "cli/client.go",
                "sup/git.go",
                "cli/cmd/info.go",
            ],
        )


class RingsTests(unittest.TestCase):
    def test_the_answer_walks_out_from_the_change_a_screen_long(self):
        # The code using the subject directly, by file; the entry points
        # where users meet it; the rest counted per component, opened by
        # group. Nothing asks to copy a list.
        extra = [
            (f"c{i}", code(f"Caller{i}.go", f"web/d{i % 5}/c{i}.ts", 1), ("load", "CALLS", 2, None, None, None))
            for i in range(300)
        ] + [
            (f"e{i}", code(f"Api{i}.get", f"web/d{i % 5}/e{i}.ts", 1), (f"c{i}", "CALLS", 3, None, None, None))
            for i in range(300)
        ]
        rings = walk(False, extra)["rings"]
        self.assertLess(len(rings), 2500, rings)
        self.assertIn("NEAR  1 place(s) in 1 file(s) use it directly", rings)
        self.assertIn("svc/writer.ts: Writer.save (4)", rings)
        self.assertIn("ENTRY POINTS", rings)
        self.assertIn("FARTHER", rings)
        self.assertIn("group=<a component", rings)
        self.assertNotIn("Paste", rings)
