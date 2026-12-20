"""Members of object type literals inside an alias's intersection or union
get the global symbol of a member of the alias, in every file the checker
resolves a name to them."""

from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from deepthought.analysis.adapters.languages.typescript import facts
from deepthought.analysis.adapters.languages.typescript.literal_members import (
    name_members,
)
from deepthought.analysis.tools.scip.proto import scip_pb2
from typescript_ready import needs_typescript

FILES = {
    "tsconfig.json": '{"compilerOptions": {"strict": true}, "include": ["*.ts"]}',
    "types.ts": """export type Item = {
  price: number;
};
export type Row = Item & {
  name: string;
};
""",
    "read.ts": """import { Row } from "./types";
export const label = (row: Row) => row.name;
export function show({ name }: Row) {
  return name;
}
export const make = (): Row => ({ price: 1, name: "x" });
""",
}

PREFIX = "scip-typescript npm app 1.0.0 "
ITEM = PREFIX + "`types.ts`/Item#"
ROW = PREFIX + "`types.ts`/Row#"

# What scip-typescript writes: (file, line, start, end, symbol, roles).
OCCURRENCES = [
    ("types.ts", 0, 12, 16, ITEM, 1),
    ("types.ts", 1, 2, 7, ITEM + "typeLiteral0:price.", 1),
    ("types.ts", 3, 12, 15, ROW, 1),
    ("types.ts", 4, 2, 6, "local 3", 1),
    ("read.ts", 1, 39, 43, "local 1", 0),
    # The shorthand name declares a variable and reads the member.
    ("read.ts", 2, 23, 27, "local 2", 1),
    ("read.ts", 2, 23, 27, "local 5", 0),
    ("read.ts", 3, 9, 13, "local 2", 0),
    ("read.ts", 5, 44, 48, "local 6", 0),
]


def index():
    built = scip_pb2.Index()
    documents = {}
    for file, line, start, end, symbol, roles in OCCURRENCES:
        if file not in documents:
            documents[file] = built.documents.add(relative_path=file)
        documents[file].occurrences.add(
            symbol=symbol, range=[line, start, end], symbol_roles=roles
        )
    documents["types.ts"].symbols.add(symbol="local 3")
    return built


@needs_typescript
class LiteralMembersTest(unittest.TestCase):
    def test_members_are_named_as_the_alias_members(self):
        built = index()
        with tempfile.TemporaryDirectory() as directory:
            for name, text in FILES.items():
                (Path(directory) / name).write_text(text, encoding="utf-8")
            counts = name_members(built, directory, "")
        found = sorted(
            (d.relative_path, o.range[0], o.range[1], o.symbol, o.symbol_roles)
            for d in built.documents
            for o in d.occurrences
            if "Row#" in o.symbol or o.symbol.startswith("local ")
        )
        name = ROW + "name."
        self.assertEqual(
            found,
            [
                ("read.ts", 1, 39, name, 0),
                # The variable stays local; its read of the member is named.
                ("read.ts", 2, 23, "local 2", 1),
                ("read.ts", 2, 23, name, 0),
                ("read.ts", 3, 9, "local 2", 0),
                # An object literal's property, by its contextual type.
                ("read.ts", 5, 44, name, 0),
                ("types.ts", 3, 12, ROW, 1),
                ("types.ts", 4, 2, name, 1),
            ],
        )
        self.assertEqual(counts["members"], 1)
        self.assertEqual(counts["occurrences"], 4)
        types = next(d for d in built.documents if d.relative_path == "types.ts")
        self.assertEqual([s.symbol for s in types.symbols], [name])

    def test_a_member_another_run_declares(self):
        # This run reads only read.ts; it names the alias under the
        # package of the run that indexed types.ts.
        other = "scip-typescript npm other 1.0.0 `types.ts`/Row#"
        built = scip_pb2.Index()
        document = built.documents.add(relative_path="read.ts")
        document.occurrences.add(symbol=other, range=[1, 27, 30])
        document.occurrences.add(symbol="local 1", range=[1, 39, 43])
        with tempfile.TemporaryDirectory() as directory:
            for name, text in FILES.items():
                (Path(directory) / name).write_text(text, encoding="utf-8")
            name_members(built, directory, "")
        self.assertEqual(
            [o.symbol for o in document.occurrences], [other, other + "name."]
        )


if __name__ == "__main__":
    unittest.main()


# Types the checker works out from object literals: a class built from a
# schema object by a generic function, one built from a literal written in
# its own declaration, and an alias inferred from the schema's type.
DERIVED_FILES = {
    "tsconfig.json": '{"compilerOptions": {"strict": true}, "include": ["*.ts"]}',
    "schema.ts": """type Shape = Record<string, unknown>;
type Infer<S> = { [K in keyof S]: S[K] };
declare function model<S extends Shape>(shape: S): new () => Infer<S>;
const schema = {
  ids: [] as string[],
};
export class Bulk extends model(schema) {}
export class Inline extends model({
  id: "",
}) {}
export type Alias = Infer<typeof schema>;
export class Other extends model({ ids: 1 }) {}
""",
    "read.ts": """import { Bulk } from "./schema";
export const ids = (bulk: Bulk) => bulk.ids;
""",
}

SCHEMA = PREFIX + "`schema.ts`/"
DERIVED_OCCURRENCES = [
    ("schema.ts", 4, 2, 5, SCHEMA + "ids0:", 1),
    ("schema.ts", 6, 13, 17, SCHEMA + "Bulk#", 1),
    ("schema.ts", 7, 13, 19, SCHEMA + "Inline#", 1),
    ("schema.ts", 8, 2, 4, SCHEMA + "id0:", 1),
    ("schema.ts", 10, 12, 17, SCHEMA + "Alias#", 1),
    # The indexer gives this literal's property the schema's symbol.
    ("schema.ts", 11, 13, 18, SCHEMA + "Other#", 1),
    ("schema.ts", 11, 35, 38, SCHEMA + "ids0:", 1),
    ("read.ts", 1, 40, 43, SCHEMA + "ids0:", 0),
]


@needs_typescript
class DerivedMembersTest(unittest.TestCase):
    def test_literal_properties_are_named_as_members_of_their_type(self):
        built = scip_pb2.Index()
        documents = {}
        for file, line, start, end, symbol, roles in DERIVED_OCCURRENCES:
            if file not in documents:
                documents[file] = built.documents.add(relative_path=file)
            documents[file].occurrences.add(
                symbol=symbol, range=[line, start, end], symbol_roles=roles
            )
        documents["schema.ts"].symbols.add(symbol=SCHEMA + "ids0:")
        with tempfile.TemporaryDirectory() as directory:
            for name, text in DERIVED_FILES.items():
                (Path(directory) / name).write_text(text, encoding="utf-8")
            counts = name_members(built, directory, "")
        found = sorted(
            (d.relative_path, o.range[0], o.symbol)
            for d in built.documents
            for o in d.occurrences
            if o.symbol.endswith(".")
        )
        # The schema's property is named under the first type built from
        # it; the literal written in a class's declaration under that class.
        self.assertEqual(
            found,
            [
                ("read.ts", 1, SCHEMA + "Bulk#ids."),
                ("schema.ts", 4, SCHEMA + "Bulk#ids."),
                ("schema.ts", 8, SCHEMA + "Inline#id."),
                ("schema.ts", 11, SCHEMA + "Other#ids."),
            ],
        )
        self.assertEqual(
            sorted(s.symbol for s in documents["schema.ts"].symbols),
            [
                SCHEMA + "Bulk#ids.",
                SCHEMA + "Inline#id.",
                SCHEMA + "Other#ids.",
                SCHEMA + "ids0:",
            ],
        )
        self.assertEqual(
            (counts["derived_members"], counts["derived_occurrences"]), (3, 4)
        )


# A schema shared with another module: a form type elsewhere reuses it.
SHARED_FILES = {
    "tsconfig.json": '{"compilerOptions": {"strict": true}, "include": ["*.ts"]}',
    "form.ts": """import { schema } from "./schema";
type Infer<S> = { [K in keyof S]: S[K] };
export type Form = Infer<typeof schema>;
""",
    "schema.ts": """type Infer<S> = { [K in keyof S]: S[K] };
export const schema = {
  ids: [] as string[],
};
export type Row = Infer<typeof schema>;
""",
}


@needs_typescript
class SharedSchemaTest(unittest.TestCase):
    def test_the_schemas_own_module_names_its_properties(self):
        # form.ts sorts first, but the property is named under the type
        # built from it in the schema's own module.
        form = PREFIX + "`form.ts`/"
        built = scip_pb2.Index()
        schema = built.documents.add(relative_path="schema.ts")
        schema.occurrences.add(symbol=SCHEMA + "ids0:", range=[2, 2, 5], symbol_roles=1)
        schema.occurrences.add(
            symbol=SCHEMA + "Row#", range=[4, 12, 15], symbol_roles=1
        )
        schema.symbols.add(symbol=SCHEMA + "ids0:")
        other = built.documents.add(relative_path="form.ts")
        other.occurrences.add(symbol=form + "Form#", range=[2, 12, 16], symbol_roles=1)
        with tempfile.TemporaryDirectory() as directory:
            for name, text in SHARED_FILES.items():
                (Path(directory) / name).write_text(text, encoding="utf-8")
            name_members(built, directory, "")
        self.assertEqual(
            [o.symbol for o in schema.occurrences if o.symbol.endswith(".")],
            [SCHEMA + "Row#ids."],
        )


CONDITION_FILES = {
    "tsconfig.json": '{"compilerOptions": {"strict": true}, "include": ["*.ts"]}',
    "entity.ts": """export class User {
  name!: string;
  age?: number;
}
""",
    "store.ts": """import { User } from "./entity";
export class Operator<T> { constructor(readonly value: T) {} }
type Where<T> = { [P in keyof T]?: T[P] | Operator<T[P]> };
type Selector<T> = { [P in keyof T]?: any };
type Patch<T> = { [P in keyof T]?: T[P] };
export declare function find(where: Where<User>): User[];
export declare function select(filter: Selector<User>): User[];
export declare function save(patch: Patch<User>): void;
export function work(name: string) {
  find({ name });
  select({ name: name });
  save({ name, age: 3 });
  const user: User = { name };
  return user;
}
""",
}


@needs_typescript
class ConditionKeysTest(unittest.TestCase):
    """A key of an object literal whose type maps the member to a value it
    could not hold (a filter's operators, a selector's any) names it as a
    condition; a literal building the type or a partial of it writes it."""

    def test_filter_keys_are_conditions(self):
        with tempfile.TemporaryDirectory() as directory:
            for name, text in CONDITION_FILES.items():
                (Path(directory) / name).write_text(text, encoding="utf-8")
            *_, conditions = facts.literal_members(directory, ["store.ts"])
        self.assertEqual(
            sorted((c["line"], c["character"], c["end"]) for c in conditions),
            [(9, 9, 13), (10, 11, 15)],
        )

    def test_a_condition_key_is_marked_as_reading_the_member(self):
        index = scip_pb2.Index()
        document = index.documents.add(relative_path="store.ts")
        user = PREFIX + "`entity.ts`/User#name."
        document.occurrences.add(range=[9, 9, 13], symbol=user)
        document.occurrences.add(range=[11, 9, 13], symbol=user)
        with tempfile.TemporaryDirectory() as directory:
            for name, text in CONDITION_FILES.items():
                (Path(directory) / name).write_text(text, encoding="utf-8")
            counts = name_members(index, directory, "")
        self.assertEqual(counts["condition_keys"], 1)
        self.assertEqual([o.symbol_roles for o in document.occurrences], [8, 0])


@needs_typescript
class SharedCheckerRunTest(unittest.TestCase):
    """Parts of one index ask for some of its files each: the checker runs
    once over all of them, and each part gets what a run over its own files
    finds."""

    def test_parts_share_one_checker_run(self):
        with tempfile.TemporaryDirectory() as directory:
            for name, text in FILES.items():
                (Path(directory) / name).write_text(text, encoding="utf-8")
            alone = {
                name: facts.literal_members(directory, [name])
                for name in ("read.ts", "types.ts")
            }
            runs = mock.Mock(wraps=facts._literal_members_run)
            with (
                mock.patch.object(facts, "_literal_members_run", runs),
                facts.sharing_literal_members(["read.ts", "types.ts"]),
            ):
                shared = {
                    name: facts.literal_members(directory, [name])
                    for name in ("read.ts", "types.ts")
                }
        self.assertEqual(runs.call_count, 1)
        self.assertEqual(
            {k: [sorted(map(repr, v)) for v in lists] for k, lists in shared.items()},
            {k: [sorted(map(repr, v)) for v in lists] for k, lists in alone.items()},
        )
        self.assertTrue(any(shared["read.ts"]))

    def test_files_outside_the_shared_ones_are_read_by_a_run_of_their_own(self):
        with tempfile.TemporaryDirectory() as directory:
            for name, text in FILES.items():
                (Path(directory) / name).write_text(text, encoding="utf-8")
            alone = facts.literal_members(directory, ["read.ts", "types.ts"])
            runs = mock.Mock(wraps=facts._literal_members_run)
            with (
                mock.patch.object(facts, "_literal_members_run", runs),
                facts.sharing_literal_members(["types.ts"]),
            ):
                shared = facts.literal_members(directory, ["read.ts", "types.ts"])
        self.assertEqual(
            [c.args[1] for c in runs.call_args_list], [["types.ts"], ["read.ts"]]
        )
        self.assertEqual(
            [sorted(map(repr, v)) for v in shared],
            [sorted(map(repr, v)) for v in alone],
        )

    def _shared_with_failing(self, fails):
        """Two calls for read.ts inside a session over both files, where a
        shared run ``fails(files)``; their results, the result alone, the
        runs made and the warnings logged."""
        with tempfile.TemporaryDirectory() as directory:
            for name, text in FILES.items():
                (Path(directory) / name).write_text(text, encoding="utf-8")
            alone = facts.literal_members(directory, ["read.ts"])
            real = facts._literal_members_run

            def run(root, files, timeout, sized=False):
                if sized and fails(files):
                    raise subprocess.CalledProcessError(134, "node")
                return real(root, files, timeout)

            runs = mock.Mock(side_effect=run)
            with (
                mock.patch.object(facts, "_literal_members_run", runs),
                facts.sharing_literal_members(["read.ts", "types.ts"]),
                self.assertLogs(facts.__name__, "WARNING") as logged,
            ):
                first = facts.literal_members(directory, ["read.ts"])
                again = facts.literal_members(directory, ["read.ts"])
        made = [
            (len(c.args[1]), bool(c.kwargs.get("sized", False)))
            for c in runs.call_args_list
        ]
        return (first, again), alone, made, logged.output

    def test_a_shared_run_too_large_is_run_in_halves(self):
        results, alone, made, logged = self._shared_with_failing(lambda f: len(f) > 1)
        self.assertEqual(results, (alone, alone))
        self.assertEqual(made, [(2, True), (1, True), (1, True)])
        self.assertIn("over 2 files", logged[0])
        self.assertIn("two halves", logged[0])

    def test_each_part_runs_alone_when_no_shared_run_holds(self):
        results, alone, made, logged = self._shared_with_failing(lambda f: True)
        self.assertEqual(results, (alone, alone))
        # The halves fail too: each call runs over its own files.
        self.assertEqual(
            made, [(2, True), (1, True), (1, True), (1, False), (1, False)]
        )
        self.assertIn("each part runs the checker", logged[-1])
