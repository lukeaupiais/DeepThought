"""How a blast radius answer picks the groups it lists
(``deepthought.query.blast_radius._View``)."""

import unittest

from deepthought.query.blast_radius import _View


def view_and_entries():
    nodes, depth, parent, owners, components, entries = {}, {}, {}, {}, {}, []
    nodes["change"] = {"name": "change", "file": "lib/cache.ts"}
    depth["change"] = 0
    components["lib/cache.ts"] = "lib"
    # Four API classes in the server, three handlers each, and one handler
    # in the dashboard's API.
    places = [("server", f"Api{i}", 3) for i in range(4)] + [("dashboard", "Live", 1)]
    for component, owner, count in places:
        file = f"{component}/{owner}.ts"
        components[file] = component
        for n in range(count):
            node = f"{owner}.h{n}"
            nodes[node] = {"name": node, "file": file, "start_line": n + 1}
            depth[node] = 1
            parent[node] = ("change", "CALLS", 1, "resolved")
            owners[node] = {"name": owner, "file": file, "header": f"class {owner}"}
            entries.append(("api", f"GET /{node}", node))
    return _View(nodes, depth, parent, owners, components), entries


class GroupChoiceTests(unittest.TestCase):
    def answer(self, max_groups):
        view, entries = view_and_entries()
        return view.answer(
            nodes_root(view), {"change": {}}, entries, {}, 10, max_groups, None, 0
        )

    def test_each_component_gets_a_group_before_a_second_from_one(self):
        answer = self.answer(max_groups=2)
        self.assertEqual(
            sorted(g["file"] for g in answer["groups"]),
            ["dashboard/Live.ts", "server/Api0.ts"],
        )
        self.assertEqual(
            answer["more_groups"], {"groups": 3, "entry_points": {"api": 9}}
        )

    def test_every_component_is_listed(self):
        answer = self.answer(max_groups=1)
        self.assertEqual(
            [c["id"] for c in answer["by_component"]],
            ["component:server", "component:dashboard"],
        )


def nodes_root(view):
    return view.nodes["change"]


if __name__ == "__main__":
    unittest.main()
