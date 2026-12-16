"""Flows of one component, step by step (apps/viewer/flows/flow.py)."""

from deepthought.apps.viewer.flows.flow import assemble_flows, signature_of

ROUTE = {"relation": "HANDLES", "id": "route", "name": "GET /items/{id}", "line": 44}


def code(name, file, start, end):
    return {
        "id": f"{file}::{name}",
        "name": name,
        "file": file,
        "start": start,
        "end": end,
    }


def row(
    entry, code_, order, effects, triggers=(), unresolved=0, file="catalog/main.go"
):
    return {
        "entry": f"{file}::{entry}",
        "entry_name": entry,
        "entry_file": file,
        "entry_line": 30,
        "triggers": list(triggers),
        "code": code_,
        "order": order,
        "effects": effects,
        "unresolved": unresolved,
    }


TABLE = {"id": "items", "name": "items"}


def handler_rows():
    """A Go route handler that loads an item through an interface and
    stops when the load fails, then answers the item."""
    route = dict(
        ROUTE,
        carries=[
            {
                "direction": "response",
                "name": "Item",
                "file": "catalog/main.go",
                "line": 10,
            }
        ],
    )
    check = {"relation": "CALLS", "line": 32, "decides": "failure:stops", "name": None}
    return [
        row(
            "server.getItem",
            code("server.getItem", "catalog/main.go", 30, 38),
            [],
            [
                dict(check, id="Store.Load", name="Store.Load"),
                dict(check, id="sqlStore.Load", name="sqlStore.Load"),
            ],
            [route],
            unresolved=4,
        ),
        row(
            "server.getItem",
            code("sqlStore.Load", "catalog/main.go", 22, 27),
            [32],
            [
                {
                    "relation": "READS",
                    "line": 24,
                    "id": "items",
                    "name": "items",
                    "table": None,
                },
                {
                    "relation": "READS_COLUMN",
                    "line": 24,
                    "id": "items.price",
                    "name": "items.price",
                    "table": TABLE,
                },
                {
                    "relation": "READS_COLUMN",
                    "line": 24,
                    "id": "items.id",
                    "name": "items.id",
                    "table": TABLE,
                },
            ],
            [route],
            unresolved=2,
        ),
        row(
            "server.getItem",
            code("Store.Load", "catalog/main.go", 17, 17),
            [32],
            [],
            [route],
        ),
    ]


def test_steps_follow_the_code_in_the_order_it_runs():
    view = assemble_flows("shop", "s1", {"id": "c", "name": "catalog"}, handler_rows())
    (flow,) = view["flows"]
    assert [t["name"] for t in flow["triggers"]] == ["GET /items/{id}"]
    words = [signature_of(s) for s in flow["steps"]]
    # The table read inside the call comes before the check on the call's
    # failure; the interface and its implementation give one check.
    assert words == [
        "reads items (id, price)",
        "checks Load (fails) stops",
        "answers Item",
    ]
    assert (
        flow["steps"][0]["file"] == "catalog/main.go" and flow["steps"][0]["line"] == 24
    )
    assert flow["unresolved"] == 6
    assert flow["code"] == 3
    assert "plan" not in view


def test_an_uncalled_entry_needs_steps_and_requests_join_their_handler():
    rows = [
        row(
            "helper",
            code("helper", "web/src/util.ts", 1, 3),
            [],
            [],
            file="web/src/util.ts",
        ),
        row(
            "showItem",
            code("showItem", "web/src/page.ts", 3, 6),
            [],
            [],
            file="web/src/page.ts",
        ),
        row(
            "showItem",
            code("fetchItem", "web/src/api.ts", 7, 10),
            [4],
            [
                {
                    "relation": "REQUESTS",
                    "line": 8,
                    "id": "route",
                    "name": "GET /items/{id}",
                    "table": None,
                    "answer": {
                        "id": "catalog::getItem",
                        "file": "catalog/main.go",
                        "line": 30,
                    },
                }
            ],
            file="web/src/page.ts",
        ),
        row(
            "testFetch",
            code("testFetch", "web/src/api.test.ts", 1, 9),
            [],
            [
                {
                    "relation": "READS_ENV",
                    "line": 2,
                    "id": "env",
                    "name": "API",
                    "table": None,
                }
            ],
            file="web/src/api.test.ts",
        ),
    ]
    view = assemble_flows("shop", "s1", {"id": "w", "name": "web"}, rows)
    assert [f["name"] for f in view["flows"]] == ["showItem"]
    (step,) = view["flows"][0]["steps"]
    assert (step["kind"], step["target"], step["to"]["id"]) == (
        "requests",
        "GET /items/{id}",
        "catalog::getItem",
    )


def test_a_plan_colours_steps_and_flows_and_draws_added_code():
    places = [
        {
            "role": "edit",
            "name": "items.price",
            "file": None,
            "line": None,
            "endpoint": {"id": "items.price"},
        },
        {
            "role": "gap",
            "name": "server.getItem",
            "file": "catalog/main.go",
            "line": 32,
            "endpoint": {},
        },
        {
            "role": "added",
            "name": "price is 0",
            "file": "catalog/main.go",
            "line": None,
            "at": 33,
            "endpoint": {},
        },
        {
            "role": "covered",
            "name": "elsewhere",
            "file": "other.go",
            "line": 3,
            "endpoint": {},
        },
    ]
    view = assemble_flows(
        "shop", "s1", {"id": "c", "name": "catalog"}, handler_rows(), places
    )
    (flow,) = view["flows"]
    assert flow["plan"] == "red"
    assert flow["plan_counts"] == {"red": 1, "indigo": 2, "grey": 0}
    assert [(s["kind"], s.get("plan")) for s in flow["steps"]] == [
        ("reads", "indigo"),
        ("checks", "red"),
        ("planned", "indigo"),
        ("answers", None),
    ]
    # Planned code is drawn but is not part of what the code does today.
    assert "planned price is 0" not in flow["signature"]
    assert view["plan"] == {"red": 1, "indigo": 0, "grey": 0}


def test_new_code_from_a_plan_layer_goes_at_the_line_its_step_names():
    from deepthought.apps.viewer.maps.system import _place_new_code

    planned = [
        {"role": "added", "name": "price check", "file": "catalog/main.go"},
        {"role": "added", "name": "elsewhere", "file": "other.go"},
    ]
    overlay = [
        {
            "op": "add",
            "name": "price check",
            "target": "catalog/main.go:32",
            "node": {"file": "catalog/main.go", "line": 31},
        },
        {"op": "add", "name": "elsewhere", "target": "pkg/", "node": None},
    ]
    _place_new_code(planned, overlay)
    assert planned[0]["at"] == 32
    assert "at" not in planned[1]


def test_a_branch_on_a_field_is_a_check_on_a_value():
    view = assemble_flows(
        "shop",
        "s1",
        {"id": "catalog", "name": "catalog"},
        [
            row(
                "server.getItem",
                code("server.getItem", "catalog/main.go", 30, 38),
                [],
                [
                    {
                        "relation": "READS_FIELD",
                        "line": 33,
                        "decides": "answer:stops",
                        "id": "Item.Hidden",
                        "name": "Item.Hidden",
                    }
                ],
                triggers=[ROUTE],
            )
        ],
    )
    (step,) = view["flows"][0]["steps"]
    assert (step["kind"], step["target"], step["detail"], step["stops"]) == (
        "checks",
        "Item.Hidden",
        "value",
        True,
    )


def test_how_a_check_stops_is_part_of_the_signature():
    step = {
        "kind": "checks",
        "target": "session.get",
        "detail": "answer",
        "stops": True,
        "stops_with": 'raise HTTPException(status_code=404, detail="Item not found")',
    }
    assert signature_of(step) == (
        'checks session.get (answer) stops with raise HTTPException(status_code=404, detail="Item not found")'
    )
    assert (
        signature_of({**step, "stops_with": None})
        == "checks session.get (answer) stops"
    )


def test_a_plan_layer_marks_the_flows_it_changes():
    change = {
        "flow": "GET /items/{id}",
        "id": "GET /items/{id}",
        "start": {"by": "getItem", "at": "catalog/main.go:44"},
        "mark": "proven",
        "removed": ["reads Table items"],
        "added": [],
        "changed_code": ["sqlStore.Load"],
    }
    elsewhere = dict(
        change, start={"by": "reprice", "at": "worker/reprice.py:10"}, mark="blind"
    )
    view = assemble_flows(
        "shop",
        "s1",
        {"id": "c", "name": "catalog"},
        handler_rows(),
        [],
        [change, elsewhere],
    )
    (flow,) = view["flows"]
    assert flow["change"] == {
        "mark": "proven",
        "removed": ["reads Table items"],
        "changed_code": ["sqlStore.Load"],
    }
    assert flow["plan"] == "indigo"
    assert view["plan"] == {"red": 0, "indigo": 1, "grey": 0}


def test_a_flow_to_read_again_is_red_even_where_places_colour_it_grey():
    view = assemble_flows(
        "shop",
        "s1",
        {"id": "c", "name": "catalog"},
        handler_rows(),
        [{"role": "covered", "file": "catalog/main.go", "line": 24}],
        [
            {
                "start": {"by": "server.getItem", "at": "catalog/main.go:31"},
                "mark": "look here",
                "reads_changed_data": ["items.price"],
                "trigger_changed": "GET /items/{id}",
            }
        ],
    )
    (flow,) = view["flows"]
    assert flow["plan"] == "red"
    assert flow["change"]["reads_changed_data"] == ["items.price"]
    assert flow["change"]["trigger_changed"] == "GET /items/{id}"
