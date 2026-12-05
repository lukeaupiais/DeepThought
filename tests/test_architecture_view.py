"""The drawn architecture: layers, areas, labelled lines, and what a line opens."""

import unittest

from deepthought.architecture_view import (
    INFRASTRUCTURE_AREA,
    assemble_architecture,
    choose_opening,
    runnable,
)


def box(name, kind="node_package", files=3, root=None, manifest=None):
    return {
        "id": "r::" + name,
        "name": name,
        "kind": kind,
        "group": "deployment" if kind == "compose_service" else "package",
        "root": root if root is not None else (None if kind == "compose_service" else name),
        "manifest": manifest or f"{name}/manifest",
        "files": files,
        "shared_name": False,
    }


def line(kind, a, b, contracts=(), links=1):
    return {
        "id": f"line:{kind}:{a}:{b}",
        "from": "r::" + a,
        "to": "r::" + b,
        "kind": kind,
        "links": links,
        "contracts": [
            {"id": f"k::{name}", "name": name, "kind": ckind} for ckind, name in contracts
        ],
    }


def role(component, relation, kind, contract):
    return {
        "component": "r::" + component,
        "relation": relation,
        "kind": kind,
        "contract": f"k::{contract}",
        "file": component + "/x",
    }


SYSTEM = {
    "boxes": [
        box("web", root="apps/web"),
        box("gateway", kind="go_module", root="services/gateway"),
        box("orders", kind="go_module", root="services/orders"),
        box("mailer", kind="python_package", root="workers/mailer"),
        box("shared", root="libs/shared"),
        box("db", kind="compose_service", files=0, manifest="deploy/compose.yml"),
        box("gateway-svc", kind="compose_service", files=0, manifest="deploy/compose.yml"),
    ],
    "lines": [
        line("USES_CONTRACT_OF", "web", "gateway", [("HttpRoute", "GET /orders"), ("HttpRoute", "POST /orders")]),
        line("USES_CONTRACT_OF", "gateway", "orders", [("GrpcMethod", "Orders.Create")]),
        line("USES_CONTRACT_OF", "mailer", "orders", [("MessageDestination", "order.created")]),
        line("REQUIRES", "gateway", "shared"),
        line("DEPLOYS", "gateway-svc", "gateway"),
        line("CONNECTS_TO", "gateway-svc", "db"),
    ],
}
ROLES = [
    role("web", "REQUESTS", "HttpRoute", "GET /orders"),
    role("gateway", "HANDLES", "HttpRoute", "GET /orders"),
    role("gateway", "REQUESTS", "GrpcMethod", "Orders.Create"),
    role("orders", "HANDLES", "GrpcMethod", "Orders.Create"),
    role("orders", "PUBLISHES", "MessageDestination", "order.created"),
    role("mailer", "CONSUMES", "MessageDestination", "order.created"),
]


class LayersAndLines(unittest.TestCase):
    def setUp(self):
        self.view = assemble_architecture("repo", "snap", SYSTEM, ROLES)
        self.boxes = {b["name"]: b for b in self.view["boxes"]}

    def test_small_system_is_one_picture(self):
        self.assertEqual(self.view["level"], "area")
        self.assertEqual(len(self.view["areas"]), 1)

    def test_layers_come_from_contract_roles(self):
        layers = {name: b["layer"] for name, b in self.boxes.items()}
        self.assertEqual(layers["web"], "clients")
        self.assertEqual(layers["gateway"], "entry")
        self.assertEqual(layers["orders"], "services")
        self.assertEqual(layers["mailer"], "background")
        self.assertEqual(layers["db"], "data")

    def test_deploy_unit_is_drawn_as_what_it_deploys(self):
        self.assertNotIn("gateway-svc", self.boxes)
        self.assertEqual(self.boxes["gateway"]["runs_as"][0]["name"], "gateway-svc")
        connects = [l for l in self.view["lines"] if l["to"] == "r::db"]
        self.assertEqual(connects[0]["from"], "r::gateway")

    def test_library_is_listed_not_drawn(self):
        self.assertNotIn("shared", self.boxes)
        self.assertEqual([b["name"] for b in self.view["built_in"]], ["shared"])

    def test_lines_say_what_flows_and_point_the_way_it_goes(self):
        by = {(l["from"][3:], l["to"][3:]): l["label"] for l in self.view["lines"]}
        self.assertEqual(by[("web", "gateway")], "calls · 2 HTTP routes")
        self.assertEqual(by[("gateway", "orders")], "calls · Orders.Create")
        # Messages flow from the publisher to the consumer.
        self.assertEqual(by[("orders", "mailer")], "sends · order.created")



class Areas(unittest.TestCase):
    def test_large_system_splits_by_folder(self):
        boxes, lines, roles = [], [], []
        for team in ("billing", "search", "accounts"):
            for i in range(7):
                name = f"{team}{i}"
                boxes.append(box(name, kind="go_module", root=f"services/{team}/{name}"))
                roles.append(role(name, "HANDLES", "HttpRoute", f"{name}-route"))
                if i:
                    lines.append(line("USES_CONTRACT_OF", f"{team}0", name, [("HttpRoute", f"{name}-route")]))
                    roles.append(role(f"{team}0", "REQUESTS", "HttpRoute", f"{name}-route"))
        lines.append(line("USES_CONTRACT_OF", "billing0", "accounts1", [("HttpRoute", "accounts1-route")]))
        boxes.append(box("db", kind="compose_service", files=0, manifest="compose.yml"))
        lines.append(line("CONNECTS_TO", "billing1", "db"))
        system = assemble_architecture("repo", "snap", {"boxes": boxes, "lines": lines}, roles)
        self.assertEqual(system["level"], "system")
        self.assertEqual(
            [b["name"] for b in system["boxes"]],
            ["services/accounts/", "services/billing/", "services/search/", "Data and infrastructure"],
        )
        labels = {(l["from"], l["to"]): l["label"] for l in system["lines"]}
        self.assertEqual(labels[("area:services/billing", "area:services/accounts")], "calls · accounts1-route")
        self.assertEqual(labels[("area:services/billing", INFRASTRUCTURE_AREA)], "connects to")
        area = assemble_architecture(
            "repo", "snap", {"boxes": boxes, "lines": lines}, roles, area="area:services/billing"
        )
        inside = [b for b in area["boxes"] if not b["outside"]]
        outside = [b for b in area["boxes"] if b["outside"]]
        self.assertEqual(len(inside), 7)
        self.assertEqual([b["name"] for b in outside], ["accounts1", "db"])
        self.assertTrue(any(l["crosses_areas"] for l in area["lines"]))

    def test_same_input_same_drawing(self):
        a = assemble_architecture("repo", "snap", SYSTEM, ROLES)
        b = assemble_architecture("repo", "snap", SYSTEM, list(reversed(ROLES)))
        self.assertEqual(a, b)


class Fold(unittest.TestCase):
    def test_unit_deploying_two_packages_stays(self):
        system = {
            "boxes": [box("a"), box("b"), box("both", kind="compose_service", files=0)],
            "lines": [line("DEPLOYS", "both", "a"), line("DEPLOYS", "both", "b")],
        }
        _, fold, _ = runnable(system)
        self.assertEqual(fold["r::both"], "r::both")


class Opening(unittest.TestCase):
    here = {"name": "start", "file": "svc/start.go", "line": 40}

    def test_declaration_opens_code(self):
        o = choose_opening(self.here, 40, [], "c1", "c1", "area:svc")
        self.assertEqual(o["level"], "code")

    def test_call_into_another_component_opens_its_area(self):
        links = [{"type": "CALLS", "target": "x", "target_kind": None, "target_component": "c2"}]
        o = choose_opening(self.here, 42, links, "c1", "c1", "area:svc")
        self.assertEqual((o["level"], o["toward"]), ("area", "c2"))

    def test_table_write_opens_data(self):
        links = [{"type": "WRITES", "target": "t", "target_kind": "DbTable", "target_component": None}]
        o = choose_opening(self.here, 43, links, "c1", "c1", "area:svc")
        self.assertEqual((o["level"], o["contract"]), ("data", "t"))

    def test_local_call_stays_in_code(self):
        links = [{"type": "CALLS", "target": "y", "target_kind": None, "target_component": "c1"}]
        self.assertEqual(choose_opening(self.here, 44, links, "c1", "c1", "a")["level"], "code")

    def test_no_links_keeps_the_view(self):
        self.assertIsNone(choose_opening(self.here, 45, [], "c1", "c1", "a")["level"])

    def test_file_outside_components_opens_system(self):
        self.assertEqual(choose_opening(None, 3, [], None, None, None)["level"], "system")


if __name__ == "__main__":
    unittest.main()
