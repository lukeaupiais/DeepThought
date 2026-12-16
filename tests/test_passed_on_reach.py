import asyncio
import contextlib
import unittest
from unittest import mock

from deepthought.query import blast_radius
from deepthought.planning import session as plan_session


def _call(target, caller, values, receiver=None, file="svc.go", dispatched=False):
    return {
        "target": target,
        "changed": target,
        "target_name": target,
        "dispatched": dispatched,
        "dependent": caller,
        "line": 1,
        "value_from": values,
        "receiver_from": receiver,
        "evidence": "scip",
        "rule": None,
        "node": {"qualified_name": caller, "name": caller, "file": file},
    }


# check <- handler (hands its own param 0 on as argument 1)
#       <- route (picks the value itself: a lookup) ends the path
# handler <- api (passes its param 1 on as handler's param 0)
#         <- job (hands handler something at another position: not met)
# api <- test helper (test code: left out)
CALLS = [
    _call("check", "handler", ["0:3", "1:4,p0"]),
    _call("check", "route", ["1:9"]),
    _call("handler", "api", ["0:12,p1"]),
    _call("handler", "job", ["1:20,p0"]),
    _call("api", "api_test", ["1:5"], file="svc_test.go"),
]


async def _walk(calls=CALLS, ids=("check",), owners=(), uses=()):
    async def rows(_tx, query, **kw):
        if query is blast_radius._MEMBER_OWNERS:
            return [
                {"member": m["id"], "owner": o}
                for m in kw["members"]
                for member, o in owners
                if member == m["id"]
            ]
        if query is blast_radius._USES_TYPES:
            return [
                {"caller": p["caller"]}
                for p in kw["pairs"]
                if any((p["caller"], t) in uses for t in p["types"])
            ]
        return [c for c in calls if c["target"] in kw["ids"]]

    with mock.patch.object(blast_radius, "_rows", rows):
        return await blast_radius.passed_on_callers(None, list(ids), "r", "s")


class PassedOnCallersTests(unittest.TestCase):
    def test_follows_only_callers_that_hand_the_checked_value_on(self):
        levels = asyncio.run(_walk())
        self.assertEqual(
            [[r["dependent"] for r in level] for level in levels],
            [["handler", "route"], ["api"]],
        )

    def test_a_caller_handing_another_argument_is_not_met(self):
        levels = asyncio.run(_walk())
        self.assertNotIn("job", [r["dependent"] for lv in levels for r in lv])

    def test_receiver_counts_when_the_callee_is_asked_about_it(self):
        calls = [
            _call("check", "a", [], receiver="p0"),
            _call("a", "b", ["0:7"]),
        ]
        levels = asyncio.run(_walk(calls))
        self.assertEqual(
            [[r["dependent"] for r in level] for level in levels], [["a"], ["b"]]
        )

    def test_above_an_interface_call_only_users_of_the_type_are_met(self):
        # generic runs Record.Check through an interface it holds (param 0);
        # one route uses Record, the other another type.
        calls = [
            _call("Record.Check", "generic", ["0:5,p0"], dispatched=True),
            _call("generic", "record_route", ["0:9"]),
            _call("generic", "other_route", ["0:9"]),
        ]
        levels = asyncio.run(
            _walk(
                calls,
                ids=("Record.Check",),
                owners=[("Record.Check", "Record")],
                uses=[("record_route", "Record"), ("other_route", "Other")],
            )
        )
        self.assertEqual(
            [[r["dependent"] for r in level] for level in levels],
            [["generic"], ["record_route"]],
        )

    def test_an_interface_call_to_a_member_of_no_known_type_is_not_met(self):
        calls = [_call("free", "generic", ["0:5,p0"], dispatched=True)]
        self.assertEqual(asyncio.run(_walk(calls, ids=("free",))), [])

    def test_a_call_handing_nothing_known_is_not_met(self):
        levels = asyncio.run(_walk([_call("check", "x", ["0:"])]))
        self.assertEqual(levels, [])


def _level(prefix, n):
    return [_call("t", f"{prefix}{i}", ["0:1"]) for i in range(n)]


class _Service:
    database = None

    class driver:
        @staticmethod
        def session(**_kw):
            @contextlib.asynccontextmanager
            async def opened():
                class Tx:
                    async def rollback(self):
                        pass

                class S:
                    async def begin_transaction(self, **_kw):
                        return Tx()

                yield S()

            return opened()


def _deeper(levels, reach=None):
    async def walk(*_a, **_kw):
        return levels

    edit = {"id": "e1", "op": "change_behaviour"} | ({"reach": reach} if reach else {})
    found = {}
    seeds = {"n1": {"qualified_name": "Check"}}
    with mock.patch.object(plan_session, "passed_on_callers", walk):
        out = asyncio.run(
            plan_session._deeper_reach(
                _Service, edit, seeds, {"Check"}, found, "r", "s", 30
            )
        )
    return out, found


class DeeperReachTests(unittest.TestCase):
    def test_whole_levels_are_listed_while_they_fit(self):
        out, found = _deeper(
            [_level("d", 5), _level("a", 20), _level("b", 30), _level("c", 200)]
        )
        self.assertEqual(
            out, {"levels": 2, "listed": 50, "beyond": 200, "beyond_levels": 1}
        )
        self.assertEqual(len(found), 50)
        self.assertEqual(next(iter(found.values()))["relations"], {"PASSES_ON"})

    def test_reach_sets_the_levels_listed(self):
        out, _found = _deeper(
            [_level("d", 5), _level("a", 20), _level("b", 30), _level("c", 200)],
            reach=3,
        )
        self.assertEqual((out["levels"], out["listed"], out["beyond"]), (3, 250, 0))

    def test_a_first_level_too_large_is_only_counted(self):
        out, found = _deeper([_level("d", 1), _level("a", 300)])
        self.assertEqual((out["listed"], out["beyond"]), (0, 300))
        self.assertEqual(found, {})

    def test_direct_users_only_gives_nothing(self):
        out, _ = _deeper([_level("d", 3)])
        self.assertIsNone(out)


if __name__ == "__main__":
    unittest.main()
