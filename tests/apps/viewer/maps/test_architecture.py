"""The drawn architecture: layers, areas, labelled lines, and what a line opens."""

import unittest

from deepthought.apps.viewer.maps.architecture import (
    INFRASTRUCTURE_AREA,
    assemble_architecture,
    choose_opening,
    runnable,
    short_name,
    toward_box,
)


def box(name, kind="node_package", files=3, root=None, manifest=None):
    return {
        "id": "r::" + name,
        "name": name,
        "kind": kind,
        "group": "deployment" if kind == "compose_service" else "package",
        "root": root
        if root is not None
        else (None if kind == "compose_service" else name),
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
            {"id": f"k::{name}", "name": name, "kind": ckind}
            for ckind, name in contracts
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
        box(
            "gateway-svc",
            kind="compose_service",
            files=0,
            manifest="deploy/compose.yml",
        ),
    ],
    "lines": [
        line(
            "USES_CONTRACT_OF",
            "web",
            "gateway",
            [("HttpRoute", "GET /orders"), ("HttpRoute", "POST /orders")],
        ),
        line(
            "USES_CONTRACT_OF", "gateway", "orders", [("GrpcMethod", "Orders.Create")]
        ),
        line(
            "USES_CONTRACT_OF",
            "mailer",
            "orders",
            [("MessageDestination", "order.created")],
        ),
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
        connects = [ln for ln in self.view["lines"] if ln["to"] == "r::db"]
        self.assertEqual(connects[0]["from"], "r::gateway")

    def test_library_is_listed_not_drawn(self):
        self.assertNotIn("shared", self.boxes)
        self.assertEqual([b["name"] for b in self.view["built_in"]], ["shared"])

    def test_lines_say_what_flows_and_point_the_way_it_goes(self):
        by = {(ln["from"][3:], ln["to"][3:]): ln["label"] for ln in self.view["lines"]}
        self.assertEqual(by[("web", "gateway")], "calls · 2 HTTP routes")
        self.assertEqual(by[("gateway", "orders")], "Orders.Create · gRPC")
        # Messages flow from the publisher to the consumer.
        self.assertEqual(by[("orders", "mailer")], "sends · order.created")


class ConnectionWords(unittest.TestCase):
    def test_address_says_scheme_and_port_and_nothing_else(self):
        from deepthought.apps.viewer.maps.system import wire_words

        self.assertEqual(wire_words("http://backend:8000"), "HTTP :8000")
        self.assertEqual(
            wire_words("postgresql://u:secret@db:5432/app"), "POSTGRESQL :5432"
        )
        self.assertEqual(wire_words("collector:4317"), "port 4317")
        self.assertEqual(wire_words("amqp://queue"), "AMQP")
        self.assertIsNone(wire_words("db"))
        self.assertIsNone(wire_words(None))

    def test_connection_reads_as_its_address_or_nothing(self):
        with_wire = {**line("CONNECTS_TO", "gateway-svc", "db"), "wire": ["HTTP :8080"]}
        lines = [ln for ln in SYSTEM["lines"] if ln["kind"] != "CONNECTS_TO"] + [
            with_wire
        ]
        view = assemble_architecture("repo", "snap", {**SYSTEM, "lines": lines}, ROLES)
        to_db = [ln for ln in view["lines"] if ln["to"] == "r::db"]
        self.assertEqual(to_db[0]["label"], "HTTP :8080")
        plain = assemble_architecture("repo", "snap", SYSTEM, ROLES)
        to_db = [ln for ln in plain["lines"] if ln["to"] == "r::db"]
        self.assertEqual(to_db[0]["label"], "")

    def test_connection_without_scheme_or_port_reads_as_its_setting(self):
        bare = {**line("CONNECTS_TO", "gateway-svc", "db"), "settings": ["DB_ADDR"]}
        lines = [ln for ln in SYSTEM["lines"] if ln["kind"] != "CONNECTS_TO"] + [bare]
        view = assemble_architecture("repo", "snap", {**SYSTEM, "lines": lines}, ROLES)
        to_db = [ln for ln in view["lines"] if ln["to"] == "r::db"]
        self.assertEqual(to_db[0]["label"], "DB_ADDR")
        # An address that names its port wins over the setting's name.
        both = {**bare, "wire": ["port 5432"]}
        lines = [ln for ln in SYSTEM["lines"] if ln["kind"] != "CONNECTS_TO"] + [both]
        view = assemble_architecture("repo", "snap", {**SYSTEM, "lines": lines}, ROLES)
        to_db = [ln for ln in view["lines"] if ln["to"] == "r::db"]
        self.assertEqual(to_db[0]["label"], "port 5432")


class Areas(unittest.TestCase):
    def test_large_system_splits_by_folder(self):
        boxes, lines, roles = [], [], []
        for team in ("billing", "search", "accounts"):
            for i in range(7):
                name = f"{team}{i}"
                boxes.append(
                    box(name, kind="go_module", root=f"services/{team}/{name}")
                )
                roles.append(role(name, "HANDLES", "HttpRoute", f"{name}-route"))
                if i:
                    lines.append(
                        line(
                            "USES_CONTRACT_OF",
                            f"{team}0",
                            name,
                            [("HttpRoute", f"{name}-route")],
                        )
                    )
                    roles.append(
                        role(f"{team}0", "REQUESTS", "HttpRoute", f"{name}-route")
                    )
        lines.append(
            line(
                "USES_CONTRACT_OF",
                "billing0",
                "accounts1",
                [("HttpRoute", "accounts1-route")],
            )
        )
        boxes.append(box("db", kind="compose_service", files=0, manifest="compose.yml"))
        lines.append(line("CONNECTS_TO", "billing1", "db"))
        system = assemble_architecture(
            "repo", "snap", {"boxes": boxes, "lines": lines}, roles
        )
        self.assertEqual(system["level"], "system")
        self.assertEqual(
            [b["name"] for b in system["boxes"]],
            [
                "services/accounts/",
                "services/billing/",
                "services/search/",
                "Data and infrastructure",
            ],
        )
        labels = {(ln["from"], ln["to"]): ln["label"] for ln in system["lines"]}
        self.assertEqual(
            labels[("area:services/billing", "area:services/accounts")],
            "accounts1-route",
        )
        self.assertEqual(labels[("area:services/billing", INFRASTRUCTURE_AREA)], "")
        area = assemble_architecture(
            "repo",
            "snap",
            {"boxes": boxes, "lines": lines},
            roles,
            area="area:services/billing",
        )
        inside = [b for b in area["boxes"] if not b["outside"]]
        outside = [b for b in area["boxes"] if b["outside"]]
        self.assertEqual(len(inside), 7)
        self.assertEqual([b["name"] for b in outside], ["accounts1", "db"])
        self.assertTrue(any(ln["crosses_areas"] for ln in area["lines"]))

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

    def test_unit_shipping_several_packages_runs_the_one_serving(self):
        system = {
            "boxes": [
                box("server"),
                box("site"),
                box("tool"),
                box("image", kind="compose_service", files=0),
            ],
            "lines": [line("DEPLOYS", "image", p) for p in ("server", "site", "tool")],
        }
        roles = [
            role("server", "HANDLES", "HttpRoute", "GET /"),
            role("site", "REQUESTS", "HttpRoute", "GET /"),
        ]
        _, fold, _ = runnable(system, roles)
        self.assertEqual(fold["r::image"], "r::server")
        # Two serving packages: which one runs is not known.
        roles.append(role("tool", "HANDLES", "HttpRoute", "GET /x"))
        _, fold, _ = runnable(system, roles)
        self.assertEqual(fold["r::image"], "r::image")

    def test_package_inside_a_workspace_wins_over_the_workspace(self):
        def unit(manifest):
            b = box("api", kind="compose_service", files=0, manifest=manifest)
            b["id"] = f"r::{manifest}::api"
            return b

        dev, prod = unit("dev.yml"), unit("prod.yml")
        system = {
            "boxes": [
                box("workspace", root=""),
                box("server", root="server"),
                dev,
                prod,
            ],
            "lines": [
                {**line("DEPLOYS", "x", "workspace"), "from": dev["id"]},
                {**line("DEPLOYS", "x", "server"), "from": prod["id"]},
            ],
        }
        _, fold, _ = runnable(system)
        self.assertEqual({fold[dev["id"]], fold[prod["id"]]}, {"r::server"})
        # Packages side by side are not one inside the other: kept apart.
        system["boxes"][0] = box("workspace", root="client")
        _, fold, _ = runnable(system)
        self.assertEqual(fold[dev["id"]], "r::workspace")
        self.assertEqual(fold[prod["id"]], "r::server")

    def test_one_unit_declared_in_several_manifests_is_one_box(self):
        def unit(name, manifest):
            b = box(name, kind="k8s_workload", files=0, manifest=manifest)
            b["id"] = f"r::{manifest}::{name}"
            return b

        base = unit("Deployment/api", "k8s/base/api.yaml")
        overlay = unit("Deployment/prod/api", "k8s/overlays/prod/api.yaml")
        release = unit("Deployment/api", "release/all.yaml")
        cache = [unit("Deployment/cache", f"env{i}/cache.yaml") for i in range(3)]
        system = {
            "boxes": [box("api", kind="go_module"), base, overlay, release, *cache],
            "lines": [
                {**line("DEPLOYS", "x", "api"), "from": base["id"]},
                {**line("CONNECTS_TO", "api", "x"), "to": cache[2]["id"]},
            ],
        }
        _, fold, runs_as = runnable(system)
        self.assertEqual({fold[u["id"]] for u in (base, overlay, release)}, {"r::api"})
        self.assertEqual(len(runs_as["r::api"]), 3)
        self.assertEqual(len({fold[u["id"]] for u in cache}), 1)
        view = assemble_architecture("repo", "snap", system, [])
        self.assertEqual(sorted(b["name"] for b in view["boxes"]), ["api", "cache"])

    def test_units_deploying_different_packages_stay_apart(self):
        a = box("Deployment/web", kind="k8s_workload", files=0, manifest="one/web.yaml")
        b = {
            **box(
                "Deployment/web", kind="k8s_workload", files=0, manifest="two/web.yaml"
            ),
            "id": "r::two-web",
        }
        system = {
            "boxes": [box("one"), box("two"), a, b],
            "lines": [
                line("DEPLOYS", "Deployment/web", "one"),
                {**line("DEPLOYS", "x", "two"), "from": "r::two-web"},
            ],
        }
        _, fold, _ = runnable(system)
        self.assertEqual(fold[a["id"]], "r::one")
        self.assertEqual(fold["r::two-web"], "r::two")

    def test_unit_built_from_the_repository_root_is_placed_by_its_dockerfile(self):
        unit = box("currency", kind="compose_service", files=0, root="")
        unit["dockerfile"] = "src/currency/Dockerfile"
        system = {"boxes": [box("api", root="src/api"), unit], "lines": []}
        roles = [role("api", "HANDLES", "HttpRoute", "GET /")]
        view = assemble_architecture("repo", "snap", system, roles)
        drawn = {b["name"]: b for b in view["boxes"]}
        self.assertEqual(
            drawn["currency"]["role"],
            "builds from src/currency/; the package it runs is not linked",
        )
        without = dict(unit)
        del without["dockerfile"]
        system["boxes"][1] = without
        view = assemble_architecture("repo", "snap", system, roles)
        drawn = {b["name"]: b for b in view["boxes"]}
        self.assertIn("the repository root", drawn["currency"]["role"])

    def test_unit_nothing_links_to_is_listed_not_drawn(self):
        system = {
            "boxes": [box("api"), box("job", kind="compose_service", files=0)],
            "lines": [],
        }
        roles = [role("api", "HANDLES", "HttpRoute", "GET /")]
        view = assemble_architecture("repo", "snap", system, roles)
        self.assertEqual([b["name"] for b in view["boxes"]], ["api"])
        self.assertEqual([u["name"] for u in view["not_linked"]], ["job"])

    def test_short_names(self):
        self.assertEqual(short_name({"name": "github.com/acme/shop/src/cart"}), "cart")
        self.assertEqual(short_name({"name": "Deployment/default/cart"}), "cart")
        self.assertEqual(short_name({"name": "@acme/cart"}), "@acme/cart")
        self.assertEqual(short_name({"name": "cart"}), "cart")
        self.assertEqual(short_name({"name": "github.com/acme/shop/v2"}), "shop/v2")


class ManyFolders(unittest.TestCase):
    def setUp(self):
        boxes, lines, roles = [], [], []
        # 20 sibling folders of one box each: two linked groups and loners.
        for i in range(20):
            name = f"c{i:02}"
            boxes.append(box(name, kind="go_module", root=f"components/{name}"))
            roles.append(role(name, "HANDLES", "HttpRoute", f"{name}-route"))
        for group in (range(6), range(6, 12)):
            first = f"c{group[0]:02}"
            for i in group[1:]:
                lines.append(
                    line(
                        "USES_CONTRACT_OF",
                        first,
                        f"c{i:02}",
                        [("HttpRoute", f"c{i:02}-route")],
                    )
                )
        for i in range(12, 16):
            lines.append(
                line(
                    "USES_CONTRACT_OF", f"c{i:02}", "c00", [("HttpRoute", "c00-route")]
                )
            )
        self.system = {"boxes": boxes, "lines": lines}
        self.roles = roles

    def test_areas_are_capped_and_marked_suggested(self):
        view = assemble_architecture("repo", "snap", self.system, self.roles)
        self.assertLessEqual(len(view["areas"]), 8)
        unlinked = [a for a in view["areas"] if a["id"] == "area:~unlinked"]
        self.assertEqual(unlinked[0]["boxes"], 4)
        self.assertTrue(all(a["suggested"] for a in view["areas"] if a["boxes"] > 1))
        # Linked folders end up together.
        area = {b: a["id"] for a in view["boxes"] for b in a["members"]}
        self.assertEqual(area["r::c00"], area["r::c03"])
        self.assertEqual(area["r::c06"], area["r::c09"])
        # A merged area is named after its busiest part, not after a folder,
        # and lists its parts busiest first.
        names = {a["id"]: a["name"] for a in view["areas"]}
        self.assertEqual(names[area["r::c00"]], "c00")
        self.assertEqual(names[area["r::c06"]], "c06")
        drawn = next(a for a in view["boxes"] if "r::c06" in a["members"])
        self.assertEqual(drawn["part_names"][0], "c06")
        self.assertEqual(
            sorted(drawn["part_names"]), [f"c{i:02}" for i in range(6, 12)]
        )

    def test_area_sits_in_the_layer_of_its_busiest_box(self):
        roles = [r for r in self.roles if r["component"] != "r::c07"]
        roles.append(role("c07", "REQUESTS", "HttpRoute", "c06-route"))
        view = assemble_architecture("repo", "snap", self.system, roles)
        area = next(a for a in view["boxes"] if "r::c06" in a["members"])
        self.assertIn("r::c07", area["members"])
        self.assertEqual(area["layers"].get("clients"), 1)
        self.assertNotEqual(area["layer"], "clients")

    def test_merging_is_deterministic(self):
        a = assemble_architecture("repo", "snap", self.system, self.roles)
        b = assemble_architecture(
            "repo", "snap", self.system, list(reversed(self.roles))
        )
        self.assertEqual(a, b)


class Toward(unittest.TestCase):
    def test_request_points_at_its_server(self):
        self.assertEqual(
            toward_box(SYSTEM, ROLES, "k::Orders.Create", None, "r::gateway"),
            "r::orders",
        )

    def test_call_points_at_the_drawn_box(self):
        self.assertEqual(
            toward_box(SYSTEM, ROLES, None, "r::gateway-svc", "r::web"), "r::gateway"
        )
        self.assertIsNone(
            toward_box(SYSTEM, ROLES, None, "r::gateway-svc", "r::gateway")
        )


class Opening(unittest.TestCase):
    here = {"name": "start", "file": "svc/start.go", "line": 40}

    def test_declaration_opens_code(self):
        o = choose_opening(self.here, 40, [], "c1", "c1", "area:svc")
        self.assertEqual(o["level"], "code")

    def test_call_into_another_component_opens_its_area(self):
        links = [
            {
                "type": "CALLS",
                "target": "x",
                "target_kind": None,
                "target_component": "c2",
            }
        ]
        o = choose_opening(self.here, 42, links, "c1", "c1", "area:svc")
        self.assertEqual((o["level"], o["toward"]), ("area", "c2"))

    def test_table_write_opens_data(self):
        links = [
            {
                "type": "WRITES",
                "target": "t",
                "target_kind": "DbTable",
                "target_component": None,
            }
        ]
        o = choose_opening(self.here, 43, links, "c1", "c1", "area:svc")
        self.assertEqual((o["level"], o["contract"]), ("data", "t"))

    def test_local_call_stays_in_code(self):
        links = [
            {
                "type": "CALLS",
                "target": "y",
                "target_kind": None,
                "target_component": "c1",
            }
        ]
        self.assertEqual(
            choose_opening(self.here, 44, links, "c1", "c1", "a")["level"], "code"
        )

    def test_no_links_keeps_the_view(self):
        self.assertIsNone(choose_opening(self.here, 45, [], "c1", "c1", "a")["level"])

    def test_file_outside_components_opens_system(self):
        self.assertEqual(
            choose_opening(None, 3, [], None, None, None)["level"], "system"
        )


if __name__ == "__main__":
    unittest.main()


class DeclaredGroups(unittest.TestCase):
    """Areas from what the repository declares: owners, namespaces."""

    def setUp(self):
        # 21 services in three folders; the links run inside each folder.
        boxes, lines, roles = [], [], []
        for team in ("one", "two", "three"):
            for i in range(7):
                name = f"{team}{i}"
                boxes.append(box(name, kind="go_module", root=f"svc/{team}/{name}"))
                roles.append(role(name, "HANDLES", "HttpRoute", f"{name}-route"))
                if i:
                    lines.append(
                        line(
                            "USES_CONTRACT_OF",
                            f"{team}0",
                            name,
                            [("HttpRoute", f"{name}-route")],
                        )
                    )
                    roles.append(
                        role(f"{team}0", "REQUESTS", "HttpRoute", f"{name}-route")
                    )
        self.boxes, self.lines, self.roles = boxes, lines, roles

    def system(self, groups, extra_boxes=(), extra_lines=()):
        return {
            "boxes": self.boxes + list(extra_boxes),
            "lines": self.lines + list(extra_lines),
            "groups": groups,
        }

    def owner_rows(self, owner_of):
        return [
            {"grouped_by": "owner", "name": owner, "component": "r::" + b["name"]}
            for b in self.boxes
            if (owner := owner_of(b["name"])) is not None
        ]

    def test_declared_owners_come_first(self):
        # Two owners split across the folders.
        rows = self.owner_rows(lambda n: "@a" if n[-1] in "0123" else "@b")
        view = assemble_architecture("repo", "snap", self.system(rows), self.roles)
        self.assertEqual(view["grouping"]["by"], "owner")
        self.assertEqual(sorted(a["name"] for a in view["areas"]), ["@a", "@b"])
        self.assertTrue(
            all(a["declared"] and not a["suggested"] for a in view["areas"])
        )
        choices = {c["by"]: c for c in view["grouping"]["choices"]}
        self.assertEqual(sorted(choices), ["folder", "links", "owner"])
        # The folders keep more of the lines inside one area than the owners
        # do: the drift a person can see.
        self.assertGreater(
            choices["folder"]["lines_inside"], choices["owner"]["lines_inside"]
        )
        self.assertIn("CODEOWNERS", view["reading"])

    def test_owner_per_part_groups_nothing(self):
        rows = self.owner_rows(lambda n: "@" + n)
        view = assemble_architecture("repo", "snap", self.system(rows), self.roles)
        self.assertEqual(view["grouping"]["by"], "folder")
        owner = next(c for c in view["grouping"]["choices"] if c["by"] == "owner")
        self.assertFalse(owner["groups_parts"])

    def test_few_owned_parts_do_not_decide(self):
        rows = self.owner_rows(
            lambda n: "@a" if n in ("one1", "one2", "two1") else None
        )
        view = assemble_architecture("repo", "snap", self.system(rows), self.roles)
        self.assertEqual(view["grouping"]["by"], "folder")

    def test_parts_without_one_owner_are_kept_together(self):
        rows = self.owner_rows(
            lambda n: None if n == "three6" else ("@a" if n.startswith("one") else "@b")
        )
        view = assemble_architecture("repo", "snap", self.system(rows), self.roles)
        names = {a["name"]: a["boxes"] for a in view["areas"]}
        self.assertEqual(names, {"@a": 7, "@b": 13, "No single owner": 1})

    def test_namespace_of_a_deploy_unit_goes_with_its_package(self):
        units, deploys, rows = [], [], []
        for b in self.boxes:
            unit = box(
                "Deployment/" + b["name"],
                kind="k8s_workload",
                files=0,
                manifest="k8s/all.yaml",
            )
            unit["root"] = None
            units.append(unit)
            deploys.append(line("DEPLOYS", unit["name"], b["name"]))
            ns = "front" if b["name"].startswith("one") else "back"
            rows.append(
                {"grouped_by": "namespace", "name": ns, "component": unit["id"]}
            )
        view = assemble_architecture(
            "repo", "snap", self.system(rows, units, deploys), self.roles
        )
        self.assertEqual(view["grouping"]["by"], "namespace")
        self.assertEqual(
            {a["name"]: a["boxes"] for a in view["areas"]}, {"front": 7, "back": 14}
        )

    def test_links_grouping_is_suggested(self):
        view = assemble_architecture(
            "repo", "snap", self.system([]), self.roles, group_by="links"
        )
        self.assertEqual(view["grouping"]["by"], "links")
        self.assertEqual(len(view["areas"]), 3)
        self.assertTrue(all(a["suggested"] for a in view["areas"]))
        area = {b: a["id"] for a in view["boxes"] for b in a["members"]}
        self.assertEqual(area["r::two0"], area["r::two5"])
        self.assertNotEqual(area["r::two0"], area["r::one0"])

    def test_a_grouping_can_be_picked_by_name(self):
        rows = self.owner_rows(lambda n: "@a" if n[-1] in "0123" else "@b")
        view = assemble_architecture(
            "repo", "snap", self.system(rows), self.roles, group_by="folder"
        )
        self.assertEqual(view["grouping"]["by"], "folder")
        self.assertEqual(len(view["areas"]), 3)
        fallback = assemble_architecture(
            "repo", "snap", self.system([]), self.roles, group_by="namespace"
        )
        self.assertEqual(fallback["grouping"]["by"], "folder")


class TestPartsTests(unittest.TestCase):
    def test_a_part_in_test_or_example_code_is_counted_not_drawn(self):
        from deepthought.apps.viewer.maps.architecture import _test_or_example

        self.assertTrue(_test_or_example("pkg/plugins/manager/testdata/app"))
        self.assertTrue(_test_or_example("examples/hello"))
        self.assertTrue(_test_or_example("services/api/__tests__"))
        self.assertFalse(_test_or_example("services/api"))
        self.assertFalse(_test_or_example("."))
        self.assertFalse(_test_or_example(None))
