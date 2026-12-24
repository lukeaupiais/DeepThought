"""The live pane's picture: the system on one map, with the plan on it."""

import unittest

from deepthought.apps.viewer.pane.picture import WHOLE, assemble, base_picture


def component(name, kind="python_project"):
    return {"qualified_name": name, "kind": kind, "root": name, "name": name}


def link(kind, file, contract, label="DbTable", owner=None):
    return {
        "type": kind,
        "properties": {},
        "source": {"file": file},
        "contract": {"id": contract, "name": contract, "kind": label, "owner": owner},
    }


HOMES = {f"{n}/m.x": [component(n)] for n in ("shop", "mail", "pay")}
BOXES = {n: {"id": n, "name": n} for n in ("shop", "mail", "pay", "unit")}
LINKS = [
    link("WRITES", "shop/m.x", "orders"),
    link(
        "READS_COLUMN",
        "mail/m.x",
        "orders.id",
        owner={"id": "orders", "name": "orders"},
    ),
    link("DECLARES", "shop/m.x", "unused"),
    link("REQUESTS", "shop/m.x", "POST /pay", "HttpRoute"),
    link("HANDLES", "pay/m.x", "POST /pay", "HttpRoute"),
]


def base(fold=None):
    return base_picture(BOXES, fold or {}, LINKS, HOMES)


def node(key, file, step, role="changed", **more):
    return {
        "key": key,
        "name": key,
        "file": file,
        "line": 3,
        "role": role,
        "change": "modify" if role == "changed" else None,
        "reason": f"step {step}: words; planned",
        **more,
    }


def export(nodes, places=(), steps=None):
    return {
        "plan": "plan-1",
        "intent": "Do it",
        "layer": {"nodes": nodes},
        "places": list(places),
        "steps": steps or [{"id": "e1", "note": "one row each"}, {"id": "e2"}],
    }


class BasePictureTests(unittest.TestCase):
    def test_data_is_a_node_and_a_request_is_a_line(self):
        picture = assemble(base())
        self.assertEqual(
            {n["id"]: n["group"] for n in picture["nodes"]},
            {"orders": "data", "shop": "part", "mail": "part", "pay": "part"},
        )
        self.assertEqual(
            {(x["from"], x["to"]) for x in picture["lines"]},
            {("shop", "orders"), ("orders", "mail"), ("shop", "pay")},
        )
        self.assertIsNone(picture["plan"])

    def test_a_deploy_unit_is_drawn_as_what_it_runs(self):
        ids = {n["id"] for n in assemble(base({"mail": "unit"}))["nodes"]}
        self.assertIn("unit", ids)
        self.assertNotIn("mail", ids)

    def test_a_large_system_is_cut_around_the_plan(self):
        links = [link("WRITES", "shop/m.x", f"t{i:03}") for i in range(WHOLE + 5)]
        links.append(link("READS", "mail/m.x", "quiet"))
        large = base_picture(BOXES, {}, links, HOMES)
        picture = assemble(large, export([node("quiet", None, "e1")]), {})
        self.assertEqual({n["id"] for n in picture["nodes"]}, {"quiet", "mail"})
        self.assertEqual(picture["hidden"], WHOLE + 6)


class PlanTests(unittest.TestCase):
    def picture(self, nodes, places=(), **more):
        return assemble(base(), export(nodes, places), HOMES, **more)

    def test_changes_sit_on_the_part_or_table_they_are_in(self):
        picture = self.picture(
            [node("orders", None, "e1"), node("Send", "mail/m.x", "e2")]
        )
        by_id = {n["id"]: n for n in picture["nodes"]}
        self.assertEqual(by_id["orders"]["changes"][0]["note"], "one row each")
        self.assertEqual(by_id["mail"]["changes"][0]["note"], "words")
        self.assertEqual(by_id["shop"]["changes"], [])

    def test_a_part_is_done_once_all_its_steps_are_written(self):
        nodes = [node("A", "mail/m.x", "e1"), node("B", "mail/m.x", "e2")]
        for done, wanted in (({"e1"}, False), ({"e1", "e2"}, True)):
            picture = self.picture(nodes, done=done)
            mail = next(n for n in picture["nodes"] if n["id"] == "mail")
            self.assertEqual(mail["done"], wanted)
            self.assertEqual(picture["plan"]["written"], len(done))

    def test_new_things_nothing_holds_are_nodes_of_their_own(self):
        picture = self.picture([node("refunds", "db/all.x", "e1", role="added")])
        new = next(n for n in picture["nodes"] if n.get("new"))
        self.assertEqual((new["name"], new["group"]), ("refunds", "data"))

    def test_a_new_file_sits_on_the_part_holding_its_folder(self):
        nodes = [
            node("test_m.x", None, "e1", role="added"),
            node("001.x", None, "e2", role="added"),
        ]
        steps = [
            {"id": "e1", "note": "in new file mail/tests/test_m.x: tests"},
            {"id": "e2", "note": "in new file db/001.x"},
        ]
        picture = assemble(base(), export(nodes, steps=steps), HOMES)
        by_id = {n["id"]: n for n in picture["nodes"]}
        self.assertEqual(by_id["mail"]["changes"][0]["file"], "mail/tests/test_m.x")
        self.assertIn("new:001.x", by_id)

    def test_open_places_are_what_the_report_lists(self):
        places = [
            {"file": "pay/m.x", "name": "Charge", "line": 1, "open": True},
            {
                "file": "pay/m.x",
                "name": "Test",
                "line": 2,
                "open": False,
                "verdict": "open",
            },
            {"file": "nowhere.x", "name": "Loose", "line": 2, "open": True},
        ]
        picture = self.picture([], places)
        self.assertEqual(picture["plan"]["open"], 2)
        self.assertEqual(len(picture["elsewhere"]["open"]), 1)

    def test_one_reason_is_one_decision_about_every_part_it_names(self):
        places = [
            {"file": f, "name": "f", "decided": True, "reason": "stays"}
            for f in ("pay/m.x", "mail/m.x")
        ]
        (decision,) = self.picture([], places)["decisions"]
        self.assertEqual(
            (decision["text"], decision["about"]), ("stays", ["pay", "mail"])
        )
