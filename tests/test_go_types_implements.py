"""Go implementations the type checker decides (go_types_implements):
across the modules of a repository and through embedded types."""

import asyncio
import importlib.util
from pathlib import Path
import tempfile
import unittest

from go_stubs import needs_go

from deepthought.analysis.tools.tree_sitter.tool import TreeSitterTool
from deepthought.analysis.adapters.languages.go.toolchain.types_implements import (
    GO_TYPES_IMPLEMENTATION,
)

FILES = {
    "consumer/go.mod": (
        "module example.com/consumer\n\ngo 1.22\n\n"
        "require example.com/store v0.0.0\n\n"
        "replace example.com/store => ../store\n"
    ),
    # The consumer declares the one method it needs; the store module never
    # names the interface.
    "consumer/rules/rules.go": (
        "package rules\n\n"
        'import "example.com/store/db"\n\n'
        "type RuleReader interface {\n"
        "\tGetRule(id string) (db.Rule, error)\n"
        "}\n\n"
        "type Service struct{ store RuleReader }\n\n"
        "func (s *Service) Show(id string) { s.store.GetRule(id) }\n"
    ),
    "consumer/cmd/main.go": (
        "package main\n\n"
        'import (\n\t"example.com/consumer/rules"\n'
        '\t"example.com/store/cache"\n)\n\n'
        "func main() { _ = rules.Service{}; _ = cache.Cached{} }\n"
    ),
    "store/go.mod": "module example.com/store\n\ngo 1.22\n",
    "store/db/db.go": (
        "package db\n\n"
        "type Rule struct{ ID string }\n\n"
        "type DB struct{}\n\n"
        "func (d *DB) GetRule(id string) (Rule, error) { return Rule{id}, nil }\n\n"
        "// Same name, another signature: no implementation.\n"
        "type Other struct{}\n\n"
        "func (Other) GetRule(id int) (Rule, error) { return Rule{}, nil }\n"
    ),
    # Gets GetRule from the embedded *db.DB.
    "store/cache/cache.go": (
        "package cache\n\n"
        'import "example.com/store/db"\n\n'
        "type Cached struct{ *db.DB }\n"
    ),
}


@needs_go
@unittest.skipUnless(
    importlib.util.find_spec("tree_sitter_go"), "Install the languages extra"
)
class GoTypesImplementationTest(unittest.TestCase):
    files = FILES

    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as scratch:
            for path, text in cls.files.items():
                target = Path(scratch) / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text)
            cls.output = asyncio.run(
                TreeSitterTool(scratch).analyze(
                    "repo", languages={"go"}, scip_indexes=()
                )
            )
        names = {
            n.properties["qualified_name"]: n.properties.get("name")
            for n in cls.output.nodes
        }
        cls.edges = sorted(
            (
                r.type,
                names[r.source_match["qualified_name"]],
                names[r.target_match["qualified_name"]],
                r.properties["rule_id"],
            )
            for r in cls.output.relationships
            if r.type in {"IMPLEMENTS", "DISPATCHES_TO"}
        )

    def test_a_consumer_interface_is_implemented_from_another_module(self):
        self.assertEqual(
            self.edges,
            [
                (
                    "DISPATCHES_TO",
                    "RuleReader.GetRule",
                    "DB.GetRule",
                    GO_TYPES_IMPLEMENTATION,
                ),
                ("IMPLEMENTS", "Cached", "RuleReader", GO_TYPES_IMPLEMENTATION),
                ("IMPLEMENTS", "DB", "RuleReader", GO_TYPES_IMPLEMENTATION),
            ],
        )


class UnjoinedModulesTest(GoTypesImplementationTest):
    """The consumer requires the store at a release and nothing joins the two
    modules (the go.work that would is not committed): the store the
    repository holds is checked as that release."""

    files = {
        **FILES,
        "consumer/go.mod": (
            "module example.com/consumer\n\ngo 1.22\n\n"
            "require example.com/store v0.0.0\n"
        ),
    }


class EmbeddedInterfaceTest(GoTypesImplementationTest):
    """A type embedding an interface gets its methods: each is the
    interface's own method, which dispatches to the implementations, not
    to itself."""

    files = {
        "go.mod": "module example.com/app\n\ngo 1.22\n",
        "store/store.go": (
            "package store\n\n"
            "type Store interface {\n\tGet() string\n\tSave()\n}\n\n"
            "type DB struct{}\n\n"
            'func (DB) Get() string { return "" }\n\n'
            "func (DB) Save() {}\n\n"
            "// Overrides Get, gets Save from the store it wraps.\n"
            "type Cache struct{ Store }\n\n"
            "func (c Cache) Get() string { return c.Store.Get() }\n"
        ),
    }

    def test_a_consumer_interface_is_implemented_from_another_module(self):
        self.assertEqual(
            self.edges,
            [
                ("DISPATCHES_TO", "Store.Get", "Cache.Get", GO_TYPES_IMPLEMENTATION),
                ("DISPATCHES_TO", "Store.Get", "DB.Get", GO_TYPES_IMPLEMENTATION),
                ("DISPATCHES_TO", "Store.Save", "DB.Save", GO_TYPES_IMPLEMENTATION),
                ("IMPLEMENTS", "Cache", "Store", GO_TYPES_IMPLEMENTATION),
                ("IMPLEMENTS", "DB", "Store", GO_TYPES_IMPLEMENTATION),
            ],
        )


class GenericTypesTest(GoTypesImplementationTest):
    """A generic type is checked as instantiated with its own type
    parameters: against interfaces, and against generic interfaces of as
    many type parameters instantiated with the same ones."""

    files = {
        "go.mod": "module example.com/app\n\ngo 1.22\n",
        "handler/handler.go": (
            "package handler\n\n"
            "type Handler[C any] interface {\n\tHandle(cmd C) error\n}\n\n"
            "type Namer interface {\n\tName() string\n}\n\n"
            "// Wraps the next handler of the same command type.\n"
            "type logging[C any] struct{ base Handler[C] }\n\n"
            "func (d logging[C]) Handle(cmd C) error { return d.base.Handle(cmd) }\n\n"
            'func (d logging[C]) Name() string { return "logging" }\n\n'
            "// Handles only ints: no Handler[C] for every C.\n"
            "type ints[C any] struct{}\n\n"
            "func (ints[C]) Handle(cmd int) error { return nil }\n"
        ),
    }

    def test_a_consumer_interface_is_implemented_from_another_module(self):
        self.assertEqual(
            self.edges,
            [
                (
                    "DISPATCHES_TO",
                    "Handler.Handle",
                    "logging.Handle",
                    GO_TYPES_IMPLEMENTATION,
                ),
                (
                    "DISPATCHES_TO",
                    "Namer.Name",
                    "logging.Name",
                    GO_TYPES_IMPLEMENTATION,
                ),
                ("IMPLEMENTS", "logging", "Handler", GO_TYPES_IMPLEMENTATION),
                ("IMPLEMENTS", "logging", "Namer", GO_TYPES_IMPLEMENTATION),
            ],
        )


if __name__ == "__main__":
    unittest.main()
