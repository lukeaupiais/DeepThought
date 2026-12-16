"""Folding a change's reach into groups (``deepthought.query.impact_groups``)."""

import unittest

from deepthought.query.impact_groups import fold, interface_points, label


class Walk:
    """A small blast-radius walk built hop by hop."""

    def __init__(self, change="change", file="lib/core.py"):
        self.nodes = {change: {"name": change, "file": file}}
        self.parent, self.depth = {}, {change: 0}
        self.components = {file: "core"}
        self.entries = []
        self.seeds = {change}

    def add(self, node, frm, link="CALLS", file=None, component="core", **info):
        file = file or f"{component}/{node}.py"
        self.nodes[node] = {"name": node, "file": file, **info}
        self.components[file] = component
        self.parent[node] = (frm, link, 1, "resolved")
        self.depth[node] = self.depth[frm] + 1
        return self

    def route(self, node, frm, kind="HttpRoute", component="core"):
        return self.add(
            node,
            frm,
            "HANDLES",
            file="api.yaml",
            component=component,
            contract=True,
            contract_kind=kind,
        )

    def fold(self, owners=None):
        return fold(
            self.nodes,
            self.parent,
            self.depth,
            self.seeds,
            self.entries,
            self.components,
            owners,
        )


def groups_of(groups):
    return sorted(sorted(g["members"]) for g in groups)


class SharedStepTests(unittest.TestCase):
    def test_places_through_a_shared_step_form_one_group(self):
        w = Walk().add("helper", "change")
        for name in ("a", "b", "c"):
            w.add(name, "helper", component="web")
        groups = w.fold()
        self.assertIn(["a", "b", "c"], groups_of(groups))
        group = next(g for g in groups if "a" in g["members"])
        self.assertEqual(group["through"][0], "shared_step")
        self.assertEqual(group["through"][2], "helper")

    def test_registration_links_tests_and_contracts_are_not_uses(self):
        # A generated wrapper serves one route, is registered by a router and
        # called by one test: one real user at most, so not a shared step.
        w = Walk().add("handler", "change").add("wrapper", "handler")
        w.route("GET /x", "wrapper")
        w.add("router", "wrapper", "REFERENCES_FUNCTION")
        w.add("test_wrapper", "wrapper", file="tests/test_wrapper.py")
        groups = w.fold()
        kinds = {g["through"][0] for g in groups}
        self.assertNotIn("shared_step", kinds)

    def test_one_caller_is_a_hop_not_a_shared_step(self):
        w = Walk().add("hop", "change").add("only", "hop")
        self.assertNotIn("shared_step", {g["through"][0] for g in w.fold()})


class ContractTests(unittest.TestCase):
    def test_routes_of_one_kind_under_one_point_merge(self):
        w = Walk()
        for i in range(4):
            w.add(f"h{i}", "change")
            w.route(f"GET /r{i}", f"h{i}")
            w.add(f"client{i}", f"GET /r{i}", "REQUESTS", component="web")
        groups = w.fold()
        clients = next(g for g in groups if "client0" in g["members"])
        self.assertEqual(sorted(clients["members"]), [f"client{i}" for i in range(4)])
        self.assertEqual(clients["through"], ("contract", "HttpRoute"))
        self.assertEqual(clients["component"], "web")

    def test_contract_kinds_stay_apart(self):
        w = Walk().add("h", "change")
        w.route("GET /r", "h").route("topic", "h", kind="MessageDestination")
        w.add("http_client", "GET /r", "REQUESTS", component="web")
        w.add("consumer", "topic", "CONSUMES", component="worker")
        self.assertIn(["consumer"], groups_of(w.fold()))
        self.assertIn(["http_client"], groups_of(w.fold()))


class InterfaceTests(unittest.TestCase):
    def test_methods_of_one_interface_type_group_together(self):
        w = Walk()
        for m in ("Get", "Put"):
            w.add(f"Store.{m}", "change", "CALLS")
            w.add(f"Impl.{m}", f"Store.{m}", "DISPATCHES_TO")
            w.add(f"caller{m}", f"Impl.{m}")
        points = interface_points(
            w.nodes, w.parent, w.depth, w.seeds, w.entries, w.components
        )
        self.assertEqual(points, ["Store.Get", "Store.Put"])
        owners = {p: {"name": "Store", "file": "core/store.go"} for p in points}
        groups = w.fold(owners)
        impls = next(g for g in groups if "Impl.Get" in g["members"])
        self.assertEqual(sorted(impls["members"]), ["Impl.Get", "Impl.Put"])
        self.assertEqual(impls["through"], ("interface", "core/store.go", "Store"))


class KeyTests(unittest.TestCase):
    def test_parts_of_the_change_and_link_kinds_split_groups(self):
        w = Walk()
        w.seeds |= {"Type.field_a", "Type.field_b"}
        for f in ("field_a", "field_b"):
            w.nodes[f"Type.{f}"] = {"name": f"Type.{f}", "file": "lib/core.py"}
            w.depth[f"Type.{f}"] = 0
        w.add("reads_a1", "Type.field_a", "READS_FIELD")
        w.add("reads_a2", "Type.field_a", "READS_FIELD")
        w.add("reads_b", "Type.field_b", "READS_FIELD")
        w.add("writes_a", "Type.field_a", "WRITES_FIELD")
        self.assertEqual(
            groups_of(w.fold()), [["reads_a1", "reads_a2"], ["reads_b"], ["writes_a"]]
        )

    def test_tests_are_their_own_group(self):
        w = Walk().add("a", "change").add("test_a", "change", file="tests/test_a.py")
        self.assertEqual(groups_of(w.fold()), [["a"], ["test_a"]])

    def test_direct_and_further_users_are_apart(self):
        w = Walk().add("direct", "change").add("further", "direct")
        groups = w.fold()
        self.assertEqual(groups_of(groups), [["direct"], ["further"]])

    def test_key_ignores_code_above_the_nearest_shared_point(self):
        # Inserting a hop between the change and a shared step does not move
        # the places below the shared step to another group.
        def build(extra):
            w = Walk()
            top = "change"
            if extra:
                w.add("decorator", "change")
                top = "decorator"
            w.add("helper", top)
            for name in ("a", "b"):
                w.add(name, "helper", component="web")
            return {g["key"] for g in w.fold() if "a" in g["members"]}

        self.assertEqual(build(False), build(True))

    def test_folding_is_deterministic(self):
        w = Walk().add("helper", "change")
        for name in ("c", "a", "b"):
            w.add(name, "helper")
        self.assertEqual(w.fold(), w.fold())

    def test_label_is_made_from_the_key(self):
        w = Walk().add("helper", "change")
        for name in ("a", "b"):
            w.add(name, "helper", component="web")
        group = next(g for g in w.fold() if "a" in g["members"])
        self.assertEqual(
            label(group, w.nodes),
            "2 code places in web, directly through shared step helper (CALLS)",
        )


if __name__ == "__main__":
    unittest.main()
