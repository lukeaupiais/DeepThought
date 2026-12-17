"""Types a NestJS handler writes for its request body, response, message
payload and reply: the contract CARRIES the declaration the TypeScript
compiler resolves the written type to."""

import asyncio
import importlib.util
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from typescript_ready import needs_typescript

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
