"""Requests a base class sends to an address its subclasses give: a field
the base constructor sets that a subclass declares again with an
initializer or assigns in its own constructor (both run after the base
constructor returns), and a method the base calls that a subclass replaces
with a field holding a function (written in place or named from a route
table), or values a subclass hands the base constructor through
``super(...)`` that it assigns to the field. Each concrete subclass gives
the request its own address."""

import asyncio
import importlib.util
import tempfile
import unittest
from pathlib import Path

from typescript_ready import needs_typescript

from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool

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

EXPLORE = """
import { CrudApi } from "./base";

const routes = {
  tags: (slug: string) => `/api/explore/${slug}/tags`,
  tag: (slug: string, id: string) => `/api/explore/${slug}/tags/${id}`,
};
const unknown = (slug: string) => `${prefixOf(slug)}/tools`;

export class TagsApi extends CrudApi<{ name: string }> {
  constructor(slug: string) {
    super(routes.tags(slug), (id: string) => routes.tag(slug, id));
  }
}

// An address whose start does not fold could match any route ending the
// same way: not given.
export class ToolsByPrefixApi extends CrudApi<{ name: string }> {
  constructor(slug: string) {
    super(unknown(slug), (id: string) => `${unknown(slug)}/${id}`);
  }
}

abstract class PassingApi<T> extends CrudApi<T> {
  constructor(base: string, item: (id: string) => string) {
    super(base, item);
  }
}

export class LabelsApi extends PassingApi<{ name: string }> {
  constructor() {
    super("/api/labels", (id: string) => `/api/labels/${id}`);
  }
}
"""

CLIENT = """
import { ToolsApi, FoodsApi } from "./tools";
import { UsersApi } from "./users";
import { TagsApi, LabelsApi } from "./explore";

export const tools = new ToolsApi("", (id: string) => id);
export const foods = new FoodsApi("", (id: string) => id);
export const users = new UsersApi();
export const tags = new TagsApi("home");
export const labels = new LabelsApi();
export const prefixed = new ToolsByPrefixApi("home");
"""

SERVER = """
const express = require("express");
const app = express();
app.post("/api/organizers/tools", (req, res) => res.json({}));
app.get("/api/organizers/tools/:id", (req, res) => res.json({}));
app.post("/api/foods", (req, res) => res.json({}));
app.get("/api/foods/:id", (req, res) => res.json({}));
app.post("/api/users", (req, res) => res.json({}));
app.post("/api/explore/:slug/tags", (req, res) => res.json({}));
app.get("/api/explore/:slug/tags/:id", (req, res) => res.json({}));
app.post("/api/labels", (req, res) => res.json({}));
app.get("/api/labels/:id", (req, res) => res.json({}));
app.listen(3000);
"""

FILES = {
    "web/package.json": '{"name": "web", "dependencies": {"axios": "1.7.9"}}',
    "web/src/base.ts": BASE,
    "web/src/tools.ts": TOOLS,
    "web/src/users.ts": USERS,
    "web/src/explore.ts": EXPLORE,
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
                # Addresses handed to the base constructor through super(...),
                # one of them through a class passing its own parameters on.
                ("GET /api/explore/{?}/tags/{?}", ("web/src/explore.ts:10",)),
                # A function field written in place.
                ("GET /api/foods/{?}", ("web/src/tools.ts:15",)),
                ("GET /api/labels/{?}", ("web/src/explore.ts:30",)),
                # A function field named from a route table.
                ("GET /api/organizers/tools/{?}", ("web/src/tools.ts:10",)),
                ("POST /api/explore/{?}/tags", ("web/src/explore.ts:10",)),
                ("POST /api/foods", ("web/src/tools.ts:15",)),
                ("POST /api/labels", ("web/src/explore.ts:30",)),
                # A field declared again with an initializer.
                ("POST /api/organizers/tools", ("web/src/tools.ts:10",)),
                # A field the subclass's own constructor assigns wins over
                # what it hands the base constructor; the function it hands
                # returns no address of its own.
                ("POST /api/users", ("web/src/users.ts:4",)),
            ],
        )
