"""GraphQL root fields of Python servers: Strawberry, Graphene and Ariadne,
and a TypeScript client selecting them."""

import asyncio
import importlib.util
import tempfile
import unittest
from pathlib import Path

from typescript_ready import needs_typescript

from deepthought.analysis.tools.service_contracts.rpc.python_graphql import (
    to_camel_case,
)
from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool

READY = all(
    importlib.util.find_spec(name)
    for name in ("tree_sitter", "tree_sitter_python", "tree_sitter_typescript")
)

FILES = {
    "straw/pyproject.toml": "[project]\nname = 'straw'\n",
    "straw/schema.py": """import strawberry
from strawberry.tools import merge_types


def all_books() -> list[str]:
    return []


@strawberry.type
class BookQuery:
    books: list[str] = strawberry.field(resolver=all_books)

    @strawberry.field(name="topBook")
    def best(self) -> str:
        return ""


@strawberry.type
class AuthorQuery:
    @strawberry.field
    def author_by_id(self, id: int) -> str:
        return ""


@strawberry.type
class Query(BookQuery):
    version: str


Root = merge_types("Root", (Query, AuthorQuery))


@strawberry.type
class Mutation:
    @strawberry.mutation
    def add_book(self, title: str) -> str:
        return title

    def helper(self) -> None:
        pass


schema = strawberry.Schema(query=Root, mutation=Mutation)
""",
    "gra/requirements.txt": "graphene\n",
    "gra/schema.py": """import graphene


class UsersQuery:
    all_users = graphene.List(graphene.String)

    def resolve_all_users(root, info):
        return []


class CreateUser(graphene.Mutation):
    class Arguments:
        name = graphene.String()

    ok = graphene.Boolean()

    def mutate(root, info, name):
        return CreateUser(ok=True)


class Query(UsersQuery, graphene.ObjectType):
    node = graphene.Field(graphene.String, name="theNode")

    class Meta:
        description = "root"


class Mutation(graphene.ObjectType):
    create_user = CreateUser.Field()


schema = graphene.Schema(query=Query, mutation=Mutation, auto_camelcase=True)
plain = graphene.Schema(Query, auto_camelcase=False)
""",
    "ari/requirements.txt": "ariadne\n",
    "ari/app.py": '''from ariadne import MutationType, ObjectType, QueryType, gql

type_defs = gql("""
    type Query {
        hello: String
        unresolved: Int
    }
""")

query = QueryType()
mutation = ObjectType("Mutation")


@query.field("hello")
def resolve_hello(_, info):
    return "hi"


def resolve_bump(_, info):
    return 1


mutation.set_field("bump", resolve_bump)
''',
    # A class with the same shape that no schema uses is not a server.
    "unused/requirements.txt": "strawberry-graphql\n",
    "unused/types.py": """import strawberry


@strawberry.type
class Query:
    @strawberry.field
    def ghost(self) -> str:
        return ""
""",
    "web/package.json": '{"dependencies": {"@apollo/client": "3.9.0"}}',
    "web/q.ts": """import { gql } from '@apollo/client';

export const Q = gql`
  query { topBook authorById(id: 1) }
`;
""",
}


class CamelCaseTests(unittest.TestCase):
    def test_libraries_conversion(self):
        self.assertEqual(to_camel_case("all_users"), "allUsers")
        self.assertEqual(to_camel_case("get_URL_path"), "getUrlPath")
        self.assertEqual(to_camel_case("a__b"), "a_B")
        self.assertEqual(to_camel_case("_private_name"), "_privateName")
        self.assertEqual(to_camel_case("plain"), "plain")


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
@needs_typescript
class PythonGraphqlTests(unittest.TestCase):
    def test_fields(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, content in FILES.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding="utf-8")
            output = asyncio.run(ServiceContractTool(root).analyze("r"))
        handled = sorted(
            (
                r.target_match["qualified_name"].split("::", 2)[2],
                r.source_match["qualified_name"].split("::", 1)[1],
                r.properties["rule_id"],
            )
            for r in output.relationships
            if r.type == "HANDLES" and "::graphql::" in r.target_match["qualified_name"]
        )
        self.maxDiff = None
        self.assertEqual(
            [(field, rule.rsplit(".", 1)[1]) for field, _, rule in handled],
            [
                ("ari::Mutation.bump", "ariadne-resolver"),
                ("ari::Query.hello", "ariadne-resolver"),
                ("gra::Mutation.createUser", "graphene-resolver"),
                ("gra::Query.allUsers", "graphene-resolver"),
                ("gra::Query.all_users", "graphene-resolver"),
                ("gra::Query.theNode", "graphene-resolver"),
                ("straw::Mutation.addBook", "strawberry-resolver"),
                ("straw::Query.authorById", "strawberry-resolver"),
                ("straw::Query.books", "strawberry-resolver"),
                ("straw::Query.topBook", "strawberry-resolver"),
                ("straw::Query.version", "strawberry-resolver"),
            ],
        )
        sources = {field: source.split("::")[1] for field, source, _ in handled}
        self.assertEqual(sources["gra::Query.allUsers"], "UsersQuery.resolve_all_users")
        self.assertEqual(sources["gra::Mutation.createUser"], "CreateUser.mutate")
        self.assertEqual(sources["straw::Query.books"], "all_books")
        self.assertEqual(sources["ari::Mutation.bump"], "resolve_bump")
        requests = sorted(
            r.target_match["qualified_name"].split("::", 2)[2]
            for r in output.relationships
            if r.type == "REQUESTS"
            and "::graphql::" in r.target_match["qualified_name"]
        )
        self.assertEqual(requests, ["straw::Query.authorById", "straw::Query.topBook"])
        unread = output.metadata.custom_metrics["unread"]
        self.assertEqual(unread["graphql:declared_not_resolved"], 1)


if __name__ == "__main__":
    unittest.main()
