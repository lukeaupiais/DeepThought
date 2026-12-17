"""Types a NestJS handler writes for its request body, response, message
payload and reply: the contract CARRIES the declaration the TypeScript
compiler resolves the written type to."""

import asyncio
import importlib.util
import json
import io
import shutil
import tarfile
import tempfile
import unittest
from pathlib import Path

from typescript_ready import needs_typescript

from deepthought.analysis.tools.scip import indexers
from deepthought.analysis.tools.service_contracts.payloads import wire_fields
from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_typescript"
)

FILES = {
    "package.json": json.dumps(
        {"dependencies": {"@nestjs/common": "10", "@nestjs/microservices": "10"}}
    ),
    "tsconfig.json": json.dumps(
        {"compilerOptions": {"experimentalDecorators": True, "baseUrl": "."}}
    ),
    "src/dto/index.ts": "export * from './order';\n",
    "src/dto/order.ts": (
        "export class CreateOrderDto { item: string; }\n"
        "export interface OrderView { id: string; }\n"
        "export type OrderId = string;\n"
    ),
    "src/orders.controller.ts": (
        "import { Body, Controller, Get, Param, Post } from '@nestjs/common';\n"
        "import { CreateOrderDto, OrderView } from './dto';\n"
        "@Controller('orders')\n"
        "export class OrdersController {\n"
        "  @Post()\n"
        "  create(@Body() body: CreateOrderDto): Promise<OrderView[]> {\n"
        "    return null as any;\n"
        "  }\n"
        "  @Get(':id')\n"
        "  one(@Param('id') id: string, @Body() x: number) {\n"
        "    return null;\n"
        "  }\n"
        "  @Post('bulk')\n"
        "  bulk(@Body('order') order: { item: CreateOrderDto; n: number }) {\n"
        "    return null;\n"
        "  }\n"
        "}\n"
    ),
    "src/events.controller.ts": (
        "import { Controller } from '@nestjs/common';\n"
        "import { EventPattern, MessagePattern, Payload } from "
        "'@nestjs/microservices';\n"
        "import { CreateOrderDto, OrderView } from 'src/dto';\n"
        "@Controller()\n"
        "export class EventsController {\n"
        "  @EventPattern('order_created')\n"
        "  created(data: CreateOrderDto) {}\n"
        "  @MessagePattern('get_order')\n"
        "  get(ctx: unknown, @Payload() order: CreateOrderDto | null): "
        "Observable<OrderView> {\n"
        "    return null as any;\n"
        "  }\n"
        "}\n"
    ),
}


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
@needs_typescript
class PayloadTypeTests(unittest.TestCase):
    def test_contracts_carry_the_types_their_handlers_write(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, text in FILES.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            output = asyncio.run(ServiceContractTool(root).analyze("r"))
        found = sorted(
            (
                r.source_match["qualified_name"].split("::")[-1]
                if "message-destination" in r.source_match["qualified_name"]
                else r.source_match["qualified_name"].split("::")[1],
                r.target_match["qualified_name"].split("::")[2],
                r.properties["direction"],
                r.properties["rule_id"],
                r.properties["evidence_type"],
            )
            for r in output.relationships
            if r.type == "CARRIES"
        )
        self.assertEqual(
            found,
            [
                (
                    "event:order_created",
                    "CreateOrderDto",
                    "request",
                    "service-contracts.nestjs-message-payload-type",
                    "resolved",
                ),
                (
                    "message:get_order",
                    "CreateOrderDto",
                    "request",
                    "service-contracts.nestjs-message-payload-type",
                    "resolved",
                ),
                (
                    "message:get_order",
                    "OrderView",
                    "response",
                    "service-contracts.nestjs-message-reply-type",
                    "resolved",
                ),
                (
                    "src/orders.controller.ts",
                    "CreateOrderDto",
                    "request",
                    "service-contracts.nestjs-body-type",
                    "resolved",
                ),
                (
                    "src/orders.controller.ts",
                    "CreateOrderDto",
                    "request",
                    "service-contracts.nestjs-body-type",
                    "resolved",
                ),
                (
                    "src/orders.controller.ts",
                    "OrderView",
                    "response",
                    "service-contracts.nestjs-response-type",
                    "resolved",
                ),
            ],
        )
        self.assertEqual(output.metadata.custom_metrics["payload_types"], 6)
        keys = sorted(
            r.properties.get("body_key", "")
            for r in output.relationships
            if r.properties.get("rule_id") == "service-contracts.nestjs-body-type"
        )
        self.assertEqual(keys, ["", "order"])


if __name__ == "__main__":
    unittest.main()


EXPRESS = {
    "package.json": json.dumps({"dependencies": {"express": "4"}}),
    "tsconfig.json": json.dumps({"compilerOptions": {"strict": True}}),
    "src/types.ts": (
        "export interface Item { id: string; name: string; }\n"
        "export interface Report { count: number; }\n"
        "export interface Cast { name: string; }\n"
        "export interface Crew { name: string; }\n"
        "export interface Movie { credits: { cast: Cast[]; crew: Crew[] }; }\n"
    ),
    "src/items.ts": "import { Item } from './types';\n"
    "export async function loadItems(): Promise<Item[]> { return []; }\n",
    "src/server.ts": (
        "import express from 'express';\n"
        "import { Item, Movie, Report } from './types';\n"
        "import { loadItems } from './items';\n"
        "const app = express();\n"
        "app.get('/items', async (req, res) => {\n"
        "  const items = await loadItems();\n"
        "  res.json(items);\n"
        "});\n"
        "app.get('/report', (req, res) => {\n"
        "  const report: Report = { count: 1 };\n"
        "  res.status(200).send(report);\n"
        "});\n"
        "app.get('/movie', (req, res) => {\n"
        "  const movie: Movie = { credits: { cast: [], crew: [] } };\n"
        "  res.json(movie);\n"
        "});\n"
        "app.post('/items', (req, res) => {\n"
        "  const created: Item = req.body;\n"
        "  res.status(201).json(created);\n"
        "});\n"
        "app.put('/report', (req, res) => {\n"
        "  save(req.body as Report);\n"
        "  res.send('ok');\n"
        "});\n"
        "app.delete('/items', (req, res) => {\n"
        "  const { id } = req.body;\n"
        "});\n"
        "app.get('/text', (req, res) => {\n"
        "  const res2 = { json: (x: Item) => x };\n"
        "  res2.json({ id: '1', name: 'a' });\n"
        "  res.send('ok');\n"
        "});\n"
        "app.listen(3000);\n"
    ),
}


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
@needs_typescript
class ScriptReplyTests(unittest.TestCase):
    def test_inline_handlers_carry_what_their_reply_object_sends(self):
        # The value a handler sends through the reply object its router
        # library gives it, typed by the compiler (a written type, or one
        # inferred through an awaited call); another object's json() and a
        # plain string carry nothing.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, text in EXPRESS.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            output = asyncio.run(ServiceContractTool(root).analyze("r"))
        found = sorted(
            (
                r.properties["line"],
                r.target_match["qualified_name"].split("::")[2],
                r.properties["direction"],
                r.properties["rule_id"],
            )
            for r in output.relationships
            if r.type == "CARRIES" and "via" not in r.properties
        )
        self.assertEqual(
            found,
            [
                (5, "Item", "response", "service-contracts.script-reply-sent"),
                (9, "Report", "response", "service-contracts.script-reply-sent"),
                (13, "Movie", "response", "service-contracts.script-reply-sent"),
                # A request body read where the code says what it is: the
                # variable's written type, a cast; an untyped read carries
                # nothing.
                (17, "Item", "request", "service-contracts.script-request-received"),
                (17, "Item", "response", "service-contracts.script-reply-sent"),
                (21, "Report", "request", "service-contracts.script-request-received"),
            ],
        )
        # The types a field's inline object type holds sit under its
        # members' names, each at its own place in the document.
        nested = sorted(
            (
                r.target_match["qualified_name"].split("::")[2],
                tuple(r.properties.get("wire_path") or ()),
            )
            for r in output.relationships
            if r.type == "CARRIES" and "via" in r.properties
        )
        self.assertEqual(
            nested, [("Cast", ("credits", "cast")), ("Crew", ("credits", "crew"))]
        )


INSTALLED = {
    "package.json": json.dumps(
        {
            "name": "app",
            "private": True,
            "dependencies": {"boxlib": "file:./vendor/boxlib"},
        }
    ),
    "tsconfig.json": json.dumps({"compilerOptions": {"strict": True}}),
    "vendor/boxlib/package.json": json.dumps(
        {"name": "boxlib", "version": "1.0.0", "types": "index.d.ts"}
    ),
    "vendor/boxlib/index.d.ts": (
        "export declare function unbox<T>(box: { value: T }): T;\n"
    ),
    "src/server.ts": (
        "import express from 'express';\n"
        "import { unbox } from 'boxlib';\n"
        "export interface Item { id: string; }\n"
        "const app = express();\n"
        "app.get('/item', (req, res) => {\n"
        "  const item: Item = { id: 'a' };\n"
        "  res.json(unbox({ value: item }));\n"
        "});\n"
    ),
}


@unittest.skipUnless(READY and shutil.which("npm"), "Install the grammars and npm")
@needs_typescript
class InstalledPackageReplyTests(unittest.TestCase):
    def test_a_type_inferred_through_an_installed_package_is_carried(self):
        # The compiler infers the reply's type through a declared package's
        # generic function only once the package is installed: the run's
        # shared install (the one SCIP indexed) gives the facts checker it.
        with tempfile.TemporaryDirectory() as directory:
            root, packages = Path(directory) / "work", Path(directory) / "packages"
            for name, text in INSTALLED.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            packages.mkdir()
            found = {}
            for label, given in (("bare", None), ("installed", packages)):
                output = asyncio.run(
                    ServiceContractTool(root).analyze("r", packages_directory=given)
                )
                found[label] = [
                    r.target_match["qualified_name"].split("::")[2]
                    for r in output.relationships
                    if r.type == "CARRIES"
                ]
            self.assertFalse((root / "node_modules").exists())
        self.assertEqual(found, {"bare": [], "installed": ["Item"]})


SCHEMA_INFERRED = {
    "package.json": json.dumps(
        {
            "name": "app",
            "private": True,
            "dependencies": {"shapelib": "file:./vendor/shapelib-1.0.0.tgz"},
        }
    ),
    "tsconfig.json": json.dumps({"compilerOptions": {"strict": True}}),
}

# Packed, so the install unpacks it into node_modules as a registry
# package would be (a directory dependency links back into the workspace).
SHAPELIB = {
    "package.json": json.dumps(
        {"name": "shapelib", "version": "1.0.0", "types": "index.d.ts"}
    ),
    "index.d.ts": (
        "export interface Schema<T> { readonly _out: T; }\n"
        "export declare function text(): Schema<string>;\n"
        "export declare function object<S>(shape: S): Schema<Out<S>>;\n"
        "export type Out<S> = { [K in keyof S]: S[K] extends Schema<infer U> ? U : never };\n"
        "export type Infer<T> = T extends Schema<infer U> ? U : never;\n"
        "export declare function parse<T>(schema: T, value: unknown): Infer<T>;\n"
    ),
}

SCHEMA_APP = {
    "src/schemas.ts": (
        "import { object, text, Infer } from 'shapelib';\n"
        "export const itemSchema = object({ id: text(), name: text() });\n"
        "export type Item = Infer<typeof itemSchema>;\n"
        "export const tagSchema = object({ label: text() });\n"
    ),
    "src/server.ts": (
        "import express from 'express';\n"
        "import { parse } from 'shapelib';\n"
        "import { itemSchema, tagSchema } from './schemas';\n"
        "const app = express();\n"
        "app.get('/item', (req, res) => {\n"
        "  res.json(parse(itemSchema, req.query));\n"
        "});\n"
        "app.get('/item-list', (req, res) => {\n"
        "  res.json([parse(itemSchema, req.query)]);\n"
        "});\n"
        "app.get('/tag', (req, res) => {\n"
        "  res.json(parse(tagSchema, req.query));\n"
        "});\n"
    ),
}


@unittest.skipUnless(READY and shutil.which("npm"), "Install the grammars and npm")
@needs_typescript
class SchemaInferredReplyTests(unittest.TestCase):
    def test_a_shape_inferred_from_a_schema_carries_the_type_built_from_it(self):
        # The reply's type is inferred from a schema object and named
        # nowhere at the reply: its members are the schema literal's
        # properties, which the type built from that schema takes. A schema
        # no type is built from carries nothing.
        with tempfile.TemporaryDirectory() as directory:
            root, packages = Path(directory) / "work", Path(directory) / "packages"
            for name, text in {**SCHEMA_INFERRED, **SCHEMA_APP}.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            (root / "vendor").mkdir()
            with tarfile.open(root / "vendor" / "shapelib-1.0.0.tgz", "w:gz") as packed:
                for name, text in SHAPELIB.items():
                    data = text.encode()
                    info = tarfile.TarInfo(f"package/{name}")
                    info.size = len(data)
                    packed.addfile(info, io.BytesIO(data))
            packages.mkdir()
            output = asyncio.run(
                ServiceContractTool(root).analyze("r", packages_directory=packages)
            )
        found = sorted(
            (r.properties["line"], r.target_match["qualified_name"].split("::")[2])
            for r in output.relationships
            if r.type == "CARRIES"
        )
        self.assertEqual(found, [(5, "Item"), (8, "Item")])


CONTROLLERS = {
    "package.json": json.dumps({"dependencies": {"express": "4"}}),
    "tsconfig.json": json.dumps({"compilerOptions": {"strict": True}}),
    "src/types.ts": (
        "export interface Item { id: string; }\n"
        "export interface NewItem { name: string; }\n"
    ),
    "src/controllers/items.ts": (
        "import { Item, NewItem } from '../types';\n"
        "export const create = (req: any, res: any) => {\n"
        "  const body: NewItem = req.body;\n"
        "  const item: Item = { id: body.name };\n"
        "  res.status(201).json(item);\n"
        "};\n"
        "export function list(req: any, res: any) {\n"
        "  const items: Item[] = [];\n"
        "  res.json(items);\n"
        "}\n"
    ),
    "src/server.ts": (
        "import express from 'express';\n"
        "import * as items from './controllers/items';\n"
        "import { list } from './controllers/items';\n"
        "const app = express();\n"
        "app.post('/items', items.create);\n"
        "app.get('/items', list);\n"
    ),
}


@unittest.skipUnless(
    READY and indexers.locate(indexers.INDEXERS["scip-typescript"]),
    "Install the grammars and scip-typescript",
)
@needs_typescript
class DeclaredHandlerTests(unittest.TestCase):
    def test_a_handler_declared_in_another_file_is_read_there(self):
        # The route's handler name resolves to a controller's function;
        # its request and reply bodies are read in the controller's file.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, text in CONTROLLERS.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            _, index = indexers.index_for_analysis(
                root,
                Path(directory) / "scip",
                repository_id="r",
                languages=("typescript",),
            )
            output = asyncio.run(
                ServiceContractTool(root).analyze("r", scip_indexes=index)
            )
        found = sorted(
            (
                r.properties["file_path"],
                r.target_match["qualified_name"].split("::")[2],
                r.properties["direction"],
            )
            for r in output.relationships
            if r.type == "CARRIES" and "via" not in r.properties
        )
        self.assertEqual(
            found,
            [
                ("src/controllers/items.ts", "Item", "response"),
                ("src/controllers/items.ts", "Item", "response"),
                ("src/controllers/items.ts", "NewItem", "request"),
            ],
        )


INLINE = {
    "package.json": json.dumps({"dependencies": {"express": "4"}}),
    "tsconfig.json": json.dumps({"compilerOptions": {"strict": True}}),
    "src/types.ts": (
        "export interface Tag { label: string; }\n"
        "export interface Report { count: number; }\n"
    ),
    "src/present.ts": (
        "import { Tag } from './types';\n"
        "export function present(u: { id: string; tags: Tag[] }) {\n"
        "  return { id: u.id, owner: { name: 'x' }, tags: u.tags };\n"
        "}\n"
    ),
    "src/server.ts": (
        "import express from 'express';\n"
        "import { Report } from './types';\n"
        "import { present } from './present';\n"
        "const app = express();\n"
        "app.get('/users', (req, res) => {\n"
        "  res.json(present({ id: 'a', tags: [] }));\n"
        "});\n"
        "app.get('/count', (req, res) => {\n"
        "  const out = { total: 1 };\n"
        "  res.json(out);\n"
        "});\n"
        "app.get('/report', (req, res) => {\n"
        "  const r: Report = { count: 1 };\n"
        "  res.json({ ...r, extra: true });\n"
        "});\n"
        "app.get('/labels', (req, res) => {\n"
        "  res.json(['a'].map((label) => ({ label })));\n"
        "});\n"
    ),
}


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
@needs_typescript
class InlineTypeTests(unittest.TestCase):
    def test_an_object_literal_no_type_names_is_carried_as_its_keys(self):
        # A reply written as an object literal (in place, held by a
        # variable, or returned by a function declared without a return
        # type) is carried as an inline type whose keys are its fields;
        # what a key's value carries sits under the key, and what the
        # literal spreads beside its keys.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, text in INLINE.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            output = asyncio.run(ServiceContractTool(root).analyze("r"))
        route = {
            r.properties["qualified_name"]: r.properties["path"]
            for r in output.nodes
            if "HttpRoute" in r.labels
        }
        found = sorted(
            (
                route[r.source_match["qualified_name"]],
                r.target_match["qualified_name"].split("::")[-1]
                if "InlineType" in r.target_labels
                else r.target_match["qualified_name"].split("::")[2],
                tuple(r.properties.get("document_path") or ()),
                tuple(r.properties.get("wire_names") or ()),
                r.properties["rule_id"],
            )
            for r in output.relationships
            if r.type == "CARRIES"
        )
        inline = "service-contracts.inline-type"
        sent = "service-contracts.script-reply-sent"
        self.assertEqual(
            found,
            [
                ("/count", "9:14", (), ("total",), inline),
                # An array of literals the compiler types (a callback's
                # returned literal): its elements' keys.
                ("/labels", "17:33", (), ("label",), inline),
                ("/report", "14:11", (), ("extra",), inline),
                ("/report", "Report", (), ("count",), sent),
                ("/users", "3:28", ("owner",), ("name",), inline),
                ("/users", "3:9", (), ("id", "owner", "tags"), inline),
                ("/users", "Tag", ("tags",), ("label",), sent),
            ],
        )
        fields = sorted(
            (
                n.properties["file_path"],
                n.properties["start_line"],
                n.properties["name"],
            )
            for n in output.nodes
            if "Field" in n.labels and "inline-type" in n.properties["qualified_name"]
        )
        self.assertEqual(
            fields,
            [
                ("src/present.ts", 3, "id"),
                ("src/present.ts", 3, "name"),
                ("src/present.ts", 3, "owner"),
                ("src/present.ts", 3, "tags"),
                ("src/server.ts", 9, "total"),
                ("src/server.ts", 14, "extra"),
                ("src/server.ts", 17, "label"),
            ],
        )


READ = {
    "package.json": json.dumps({"dependencies": {"express": "4"}}),
    "tsconfig.json": json.dumps({"compilerOptions": {"strict": False}}),
    "src/server.ts": (
        "import express from 'express';\n"
        "const app = express();\n"
        "app.post('/api/users.info', (req, res) => {\n"
        "  res.json({ data: { id: 'a', name: 'b' }, policies: [] });\n"
        "});\n"
    ),
    "web/client.ts": (
        "export async function post(path: string, body?: object): Promise<any> {\n"
        "  const r = await fetch('/api' + path, { method: 'POST' });\n"
        "  return r.json();\n"
        "}\n"
    ),
    "web/users.ts": (
        "import { post } from './client';\n"
        "export async function info() {\n"
        "  const res = await post('/users.info');\n"
        "  const { policies } = res;\n"
        "  return [res.data.id, res.data.name, policies];\n"
        "}\n"
    ),
}


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
@needs_typescript
class ReplyReadTests(unittest.TestCase):
    def test_reads_off_an_untyped_reply_pair_with_the_server_keys(self):
        # The helper's reply is typed any: the fields its caller reads off
        # it are an inline type on the client side, and each pairs with the
        # server's key of the same name at the same place.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, text in READ.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            output = asyncio.run(ServiceContractTool(root).analyze("r"))
        client = sorted(
            (
                tuple(r.properties.get("document_path") or ()),
                tuple(r.properties["wire_names"]),
                r.properties["rule_id"],
            )
            for r in output.relationships
            if r.type == "CARRIES" and r.properties.get("side") == "client"
        )
        read = "service-contracts.client-reply-read"
        self.assertEqual(
            client,
            [((), ("policies", "data"), read), (("data",), ("id", "name"), read)],
        )
        edges, _ = wire_fields.bind_wire_fields(
            output.nodes, output.relationships, "r"
        )
        self.assertEqual(
            sorted(
                (
                    tuple(e.properties["wire"]),
                    e.source_match["qualified_name"].split("::")[1],
                    e.target_match["qualified_name"].split("::")[1],
                )
                for e in edges
            ),
            [
                (("data",), "src/server.ts", "web/users.ts"),
                (("data", "id"), "src/server.ts", "web/users.ts"),
                (("data", "name"), "src/server.ts", "web/users.ts"),
                (("policies",), "src/server.ts", "web/users.ts"),
            ],
        )


RETURNED = {
    "package.json": json.dumps({"name": "app", "private": True}),
    "tsconfig.json": json.dumps({"compilerOptions": {"strict": False}}),
    "src/server.ts": (
        "import express from 'express';\n"
        "const app = express();\n"
        "app.post('/api/login', (req, res) => {\n"
        "  res.json({ code: 0, data: { token: 't' } });\n"
        "});\n"
    ),
    "web/api.ts": (
        "export function login(): any {\n"
        "  return fetch('/api/login', { method: 'POST' }).then((r) => r.json());\n"
        "}\n"
    ),
    "web/store.ts": (
        "import { login } from './api';\n"
        "export async function signIn() {\n"
        "  const res = await login();\n"
        "  return res.code === 0 ? res.data.token : null;\n"
        "}\n"
    ),
}


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
@needs_typescript
class ReturnedReplyReadTests(unittest.TestCase):
    def test_callers_of_a_function_returning_the_request_read_the_reply(self):
        # The function making the request returns it: its callers take the
        # reply, and what they read off it is the reply's fields.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, text in RETURNED.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            _, index = indexers.index_for_analysis(
                root,
                Path(directory) / "scip",
                repository_id="r",
                languages=("typescript",),
            )
            output = asyncio.run(
                ServiceContractTool(root).analyze("r", scip_indexes=index)
            )
        client = sorted(
            (
                r.properties["file_path"],
                tuple(r.properties.get("document_path") or ()),
                tuple(r.properties["wire_names"]),
            )
            for r in output.relationships
            if r.type == "CARRIES" and r.properties.get("side") == "client"
        )
        self.assertEqual(
            client,
            [
                ("web/api.ts", (), ("code", "data")),
                ("web/api.ts", ("data",), ("token",)),
            ],
        )
