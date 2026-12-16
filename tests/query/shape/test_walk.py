import unittest

from deepthought.query.shape.walk import Processes, instances, reach


class ProcessesTests(unittest.TestCase):
    def test_code_runs_in_its_component_and_what_it_requires(self):
        processes = Processes(
            {"a/x.go": "a", "b/y.go": "b", "lib/z.go": "lib"},
            {"a": {"a", "lib"}, "b": {"b", "lib"}, "lib": {"lib"}},
        )
        self.assertTrue(processes.runs_in("a", "lib/z.go"))
        self.assertFalse(processes.runs_in("a", "b/y.go"))
        # A library's code runs in the application that requires it.
        self.assertTrue(processes.runs_in("lib", "a/x.go"))
        # Undeclared files bound nothing.
        self.assertTrue(processes.runs_in("a", "scripts/run.go"))
        self.assertTrue(processes.runs_in(None, "b/y.go"))


class InstantiationTests(unittest.TestCase):
    def test_a_walk_through_generic_code_keeps_its_instantiation(self):
        # route -> decorator[Cancel] -> decorator.base.Handle, which one
        # declaration of the decorator calls for every instantiation.
        callees = {
            "route": [("decorator", ("|Cancel",), 3)],
            "decorator": [
                ("cancel", ("Cancel|",), 5),
                ("book", ("Book|",), 6),
                ("log", (), 7),
            ],
        }
        info = {
            n: (n, f"app/{n}.go", 1)
            for n in ("route", "decorator", "cancel", "book", "log")
        }
        reach_, _, _ = reach(["route"], callees, info, Processes({}, {}), 12, 100)
        self.assertEqual(set(reach_["route"]), {"route", "decorator", "cancel", "log"})
        # Entered with an unknown instantiation, every one is possible.
        reach_, _, _ = reach(["decorator"], callees, info, Processes({}, {}), 12, 100)
        self.assertEqual(
            set(reach_["decorator"]), {"decorator", "cancel", "book", "log"}
        )

    def testinstances(self):
        self.assertEqual(instances((), "A"), {None})
        self.assertEqual(instances(("A|", "B|"), "A"), {None})
        self.assertIsNone(instances(("B|",), "A"))
        self.assertEqual(instances(("|A", "|B"), None), {"A", "B"})

    def test_order_is_the_call_lines_on_the_first_path(self):
        callees = {"a": [("c", (), 9), ("b", (), 2)], "b": [("c", (), 4)]}
        info = {n: (n, f"app/{n}.py", 1) for n in "abc"}
        reach_, _, _ = reach(["a"], callees, info, Processes({}, {}), 12, 100)
        self.assertEqual(reach_["a"], {"a": [], "b": [2], "c": [9]})


class ServesTests(unittest.TestCase):
    def test_a_clients_copy_of_a_carried_type_is_left_to_the_client(self):
        processes = Processes(
            {
                "api/routes.py": "api",
                "web/client/types.ts": "web",
                "web/client/sdk.ts": "web",
                "schema/api.proto": "schemas",
            },
            {"api": {"api"}, "web": {"web"}, "schemas": {"schemas"}},
        )
        clients = ["web/client/sdk.ts"]
        self.assertTrue(processes.serves("api", "api/routes.py", clients))
        self.assertFalse(processes.serves("api", "web/client/types.ts", clients))
        # A shared schema no client's code sits beside is the contract's own.
        self.assertTrue(processes.serves("api", "schema/api.proto", clients))
        self.assertTrue(processes.serves("api", None, clients))
