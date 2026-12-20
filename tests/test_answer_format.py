"""The shared answer format: place lines, groups, completeness, suggestions."""

import unittest

from deepthought.query import answer_format as fmt


def place(file, line, name, relation="CALLS", target="helper", **extra):
    words, rank = fmt.mechanism({relation}, {target})
    return fmt.Place(file, line, name, words, rank, **extra)


class AnswerFormatTests(unittest.TestCase):
    def test_a_place_reads_as_where_name_how_and_outcome(self):
        line = place("app.py", 4, "use", outcome="throws to caller").line_text()
        self.assertEqual(line, "app.py:4 use: calls helper, throws to caller")
        self.assertEqual(
            fmt.mechanism({"USES_PACKAGE", "CALLS"}, {"x::go-package::grpc::v1"}),
            ("calls grpc", 40),
        )
        self.assertEqual(
            fmt.mechanism({"IMPLEMENTS"}, {"Server"})[0], "implements Server"
        )

    def test_short_names_drop_repositories_and_hashes(self):
        self.assertEqual(fmt.short_name("r::a.py::Base.run::" + "a" * 64), "Base.run")
        self.assertEqual(
            fmt.short_name("r::go-package::google.golang.org/grpc::v1.8"),
            "google.golang.org/grpc",
        )
        self.assertEqual(fmt.short_name("r::grpc::v1.Svc/Call"), "v1.Svc/Call")
        self.assertEqual(
            fmt.short_name("r::go.mod::db-table::job::column::id"), "job.id"
        )

    def test_groups_list_every_place_and_set_generated_code_apart(self):
        places = [
            place("svc/a.py", 3, "a", component="svc"),
            place("svc/b.py", 1, "b", relation="IMPLEMENTS", component="svc"),
            place("web/c.ts", 9, "c", component="web"),
            place("svc/d.py", 2, "d", component="svc", passes_on=True),
            place("gen/x_pb.go", 5, "X", component="gen", generated=True),
        ]
        answer = fmt.grouped(places, ask=lambda g: f"ask {g}")
        svc, web = answer["by_component"]
        self.assertEqual(svc["component"], "svc")
        self.assertEqual(svc["says"], "3 places in 3 files")
        # Implementations before calls; pass-through places as a count and a call.
        self.assertEqual(
            svc["places"],
            ["svc/b.py:1 b: implements helper", "svc/a.py:3 a: calls helper"],
        )
        self.assertEqual(
            svc["only_pass_it_on"], "1 place in svc only pass it on: ask svc"
        )
        self.assertEqual(web["places"], ["web/c.ts:9 c: calls helper"])
        self.assertEqual(answer["generated"]["files"], ["gen/x_pb.go"])
        whole = fmt.grouped(places, ask=str, group="svc")
        self.assertEqual(len(whole["by_component"]), 1)
        self.assertEqual(len(whole["by_component"][0]["only_pass_it_on"]), 1)
        self.assertEqual(
            fmt.copy_list(places),
            ["svc/a.py:3", "svc/b.py:1", "svc/d.py:2", "web/c.ts:9"],
        )
        self.assertEqual(
            fmt.counted(places[:3]), "3 places in 3 files across 2 components"
        )

    def test_a_big_component_splits_by_directory_and_offers_the_rest(self):
        places = [
            place(f"pkg/client/f{i}.go", i + 1, f"F{i}", component="mod")
            for i in range(5)
        ]
        places.append(place("internal/svc/s.go", 1, "S", component="mod"))
        answer = fmt.grouped(places, ask=lambda g: f"ask {g}", per_group=3)
        first = answer["by_component"][0]
        self.assertEqual(first["component"], "mod › pkg/client/")
        self.assertEqual(len(first["places"]), 3)
        self.assertEqual(
            first["more"], "2 more in mod › pkg/client/: ask mod › pkg/client/"
        )

    def test_a_split_component_is_asked_for_by_its_name_or_a_directory(self):
        places = [
            place(f"pkg/client/f{i}.go", i + 1, f"F{i}", component="mod")
            for i in range(5)
        ]
        places.append(place("internal/svc/s.go", 1, "S", component="mod"))

        def asked(group):
            answer = fmt.grouped(places, ask=str, per_group=3, group=group)
            return {e["component"]: len(e["places"]) for e in answer["by_component"]}

        # The component names every part it was split into; a directory
        # names the places under it.
        self.assertEqual(
            asked("mod"), {"mod › pkg/client/": 5, "mod › internal/svc/": 1}
        )
        self.assertEqual(asked("pkg/client"), {"mod › pkg/client/": 5})
        self.assertEqual(asked("internal/svc/"), {"mod › internal/svc/": 1})
        self.assertEqual(asked("mod › pkg/client/"), {"mod › pkg/client/": 5})
        self.assertEqual(asked("elsewhere"), {})
        # A part an answer split finer is found when the group is not split.
        answer = fmt.grouped(places, ask=str, per_group=10, group="mod › pkg/client/")
        self.assertEqual(
            [(e["component"], len(e["places"])) for e in answer["by_component"]],
            [("mod", 5)],
        )

    def test_completeness_and_suggestions_read_as_sentences(self):
        self.assertTrue(fmt.completeness().startswith("Complete:"))
        text = fmt.completeness(unlinked={"helper": 2}, ambiguous=1)
        self.assertIn("2 calls named helper could not be linked", text)
        self.assertIn("1 call could be this or another", text)
        self.assertEqual(
            fmt.did_you_mean("x", ["a (b)", "a (b)"])["did_you_mean"], ["a (b)"]
        )
        self.assertIn("Nothing named x", fmt.did_you_mean("x", [])["says"])

    def test_a_name_several_declarations_carry_says_pick_one(self):
        answer = fmt.did_you_mean(
            "Comment",
            ["a.ts:6 (Comment, class)", "b.ts:3 (Comment, interface)", "comment (table)"],
        )
        self.assertEqual(answer["says"], "Comment names 2 declarations; pick one.")
        one = fmt.did_you_mean("Comment", ["a.ts:6 (Comment, class)", "comment (table)"])
        self.assertEqual(one["says"], "Nothing is named exactly Comment.")


if __name__ == "__main__":
    unittest.main()


class PasteTests(unittest.TestCase):
    def test_every_listed_place_once_with_its_name_and_a_header(self):
        places = [
            fmt.Place("b.py", 3, "B.run", "calls x"),
            fmt.Place("a.py", 9, "A.go", "calls x"),
            fmt.Place("a.py", 9, "A.go", "uses x"),
            fmt.Place("gen.py", 1, "G", "calls x", generated=True),
            fmt.Place("t.py", 1, "test_x", "calls x", test=True),
        ]
        self.assertEqual(
            fmt.paste(places).split("\n"),
            [
                "2 places. Paste every line into your answer, one place per "
                "line: each is a separate place to check or change.",
                "a.py:9 A.go",
                "b.py:3 B.run",
            ],
        )

    def test_a_partial_list_says_so_and_how_to_get_the_rest(self):
        head = fmt.paste(
            [fmt.Place("a.py", 1, "A", "calls x")], total=40, rest="getPlan(group='x')"
        ).split("\n")[0]
        self.assertEqual(
            head,
            "Listed 1 of 40 places. Paste every line into your answer, one "
            "place per line, then list the rest: getPlan(group='x').",
        )


class PasteByFileTests(unittest.TestCase):
    def test_every_place_by_file_and_capped_names_past_the_limit(self):
        from deepthought.query.answer_format import Place, paste_by_file

        places = [Place(f"a/f{i % 3}.ts", i + 1, f"N{i}", "calls x") for i in range(30)]
        places.append(Place("gen/x.ts", 1, "G", "calls x", generated=True))
        whole = paste_by_file(places).split("\n")
        self.assertEqual(whole[0].split(".")[0], "30 places in 3 files")
        self.assertEqual(len(whole), 4)
        self.assertTrue(whole[1].startswith("a/f0.ts: N0 (1), N3 (4)"), whole[1])
        short = paste_by_file(places, limit=150).split("\n")
        self.assertEqual(len(short), 4)
        self.assertIn(" more", short[1])
        self.assertIn("how many more a file has", short[0])

    def test_members_are_written_inside_their_declaration(self):
        from deepthought.query.answer_format import Place, paste_by_file

        places = [
            Place("c.go", 10, "Client", "uses x"),
            Place("c.go", 12, "Client.Send", "uses x"),
            Place("c.go", 14, "Client.Close", "uses x"),
            Place("c.go", 20, "other.Thing", "uses x"),
        ]
        text = paste_by_file(places).split("\n")
        self.assertEqual(
            text[1], "c.go: Client (10) {Send (12), Close (14)}, other.Thing (20)"
        )
        self.assertIn("names in {braces} are members", text[0])


class PasteSizeTests(unittest.TestCase):
    def test_a_huge_reach_keeps_the_first_files_whole_and_the_rest_as_paths(self):
        from deepthought.query.answer_format import Place, paste_by_file

        places = [
            Place(f"dir/file{i:03}.ts", 1, f"LongName{i}.method", "calls x")
            for i in range(400)
        ]
        order = [f"dir/file{i:03}.ts" for i in range(400)]
        effects = {f: "stale data from table t" for f in order}
        text = paste_by_file(places, limit=12000, order=order, effects=effects)
        lines = text.split("\n")
        self.assertLessEqual(len(text), 12500)
        self.assertEqual(len(lines), 401)
        self.assertIn("each is its path and its count", lines[0])
        self.assertTrue(lines[1].endswith("; stale data from table t"), lines[1])
        self.assertEqual(lines[-1], "dir/file399.ts")


class PasteKeepTests(unittest.TestCase):
    def test_the_first_files_keep_their_names_before_the_farthest_go(self):
        from deepthought.query.answer_format import Place, paste_by_file

        files = [f"src/area/file{i:03}.go" for i in range(200)]
        places = [
            Place(file, line, f"Func{line}", "x")
            for file in files
            for line in range(1, 6)
        ]
        text = paste_by_file(places, limit=6000, order=files, rest="group=G")
        lines = text.split("\n")[1:]
        for line in lines[:40]:
            self.assertRegex(line, r"^src/area/file\d+\.go: Func1 \(1\), ")
            self.assertIn("and 2 more", line)
        self.assertRegex(lines[-1], r"^and \d+ more files farther from the change")
        self.assertLessEqual(len(text), 6400)


class PasteCutTests(unittest.TestCase):
    def test_files_past_what_fits_become_a_count_with_the_call(self):
        from deepthought.query.answer_format import Place, paste_by_file

        places = [
            Place(f"a/very/deep/path/number/{i:04}/file.ts", 1, "N", "x")
            for i in range(300)
        ]
        text = paste_by_file(places, limit=3000, rest="group=G")
        lines = text.split("\n")
        self.assertLessEqual(len(text), 3400)
        self.assertRegex(
            lines[-1], r"^and \d+ more files farther from the change: group=G$"
        )
