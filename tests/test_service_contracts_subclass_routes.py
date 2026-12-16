"""Requests a base class sends to an address its subclasses give: a field
the base constructor sets that a subclass declares again with an
initializer or assigns in its own constructor (both run after the base
constructor returns), and a method the base calls that a subclass replaces
with a field holding a function (written in place or named from a route
table). Each concrete subclass gives the request its own address."""

import asyncio
import importlib.util
from pathlib import Path
import tempfile
import unittest

from deepthought.analysis_tools import ServiceContractTool
from typescript_ready import needs_typescript

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_typescript"
)

BASE = """
import axios from "axios";

export abstract class ReadOnlyApi<T> {
  public baseRoute: string;
  public itemRouteFn: (id: string) => string;

  constructor(baseRoute: string, itemRoute: (id: string) => string) {
    this.baseRoute = baseRoute;
    this.itemRouteFn = itemRoute;
  }

  itemRoute(id: string): string {
    return this.itemRouteFn(id);
  }

  async getOne(id: string) {
    return await axios.get<T>(this.itemRoute(id));
  }
}

export abstract class CrudApi<T> extends ReadOnlyApi<T> {
  async createOne(payload: T) {
    return await axios.post<T>(this.baseRoute, payload);
  }
}
"""

TOOLS = """
import { CrudApi } from "./base";

const prefix = "/api/organizers";
const routes = {
  tools: `${prefix}/tools`,
  toolsId: (id: string) => `${prefix}/tools/${id}`,
};

export class ToolsApi extends CrudApi<{ name: string }> {
  baseRoute: string = routes.tools;
  itemRoute = routes.toolsId;
}

export class FoodsApi extends CrudApi<{ name: string }> {
  baseRoute = "/api/foods";
  itemRoute = (id: string) => `/api/foods/${id}`;
}
"""

USERS = """
import { CrudApi } from "./base";

export class UsersApi extends CrudApi<{ name: string }> {
  constructor() {
    super("", (id: string) => id);
    this.baseRoute = "/api/users";
  }
}
"""

CLIENT = """
import { ToolsApi, FoodsApi } from "./tools";
import { UsersApi } from "./users";

export const tools = new ToolsApi("", (id: string) => id);
export const foods = new FoodsApi("", (id: string) => id);
export const users = new UsersApi();
"""

SERVER = """
const express = require("express");
const app = express();
app.post("/api/organizers/tools", (req, res) => res.json({}));
app.get("/api/organizers/tools/:id", (req, res) => res.json({}));
app.post("/api/foods", (req, res) => res.json({}));
app.get("/api/foods/:id", (req, res) => res.json({}));
app.post("/api/users", (req, res) => res.json({}));
app.listen(3000);
"""

FILES = {
    "web/package.json": '{"name": "web", "dependencies": {"axios": "1.7.9"}}',
    "web/src/base.ts": BASE,
    "web/src/tools.ts": TOOLS,
    "web/src/users.ts": USERS,
    "web/src/client.ts": CLIENT,
    "server/package.json": '{"name": "server", "dependencies": {"express": "4.21.2"}}',
    "server/app.js": SERVER,
}


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
@needs_typescript
class SubclassRouteTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        root = Path(self.directory.name)
        for name, text in FILES.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        self.output = asyncio.run(ServiceContractTool(root).analyze("r"))

    def tearDown(self):
        self.directory.cleanup()

    def test_each_subclass_gives_the_request_its_address(self):
        found = sorted(
            (r.properties["request"], tuple(r.properties.get("argument_from", ())))
            for r in self.output.relationships
            if r.type == "REQUESTS"
        )
        self.assertEqual(
            found,
            [
                # A function field written in place.
                ("GET /api/foods/{?}", ("web/src/tools.ts:15",)),
                # A function field named from a route table.
                ("GET /api/organizers/tools/{?}", ("web/src/tools.ts:10",)),
                ("POST /api/foods", ("web/src/tools.ts:15",)),
                # A field declared again with an initializer.
                ("POST /api/organizers/tools", ("web/src/tools.ts:10",)),
                # A field the subclass's own constructor assigns; the
                # function it hands the base constructor is not followed.
                ("POST /api/users", ("web/src/users.ts:4",)),
            ],
        )
