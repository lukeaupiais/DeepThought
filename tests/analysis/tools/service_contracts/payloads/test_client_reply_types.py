"""What a client takes a route's reply as: the route CARRIES the client's
own types with ``side: client``, beside the types its handler writes. Read
from the function holding the linked request: a TypeScript call's first
type argument, its written return type or cast, a Python return annotation
or constructed class, a Go encoding/json decode of the response body."""

import asyncio
import importlib.util
import json
import re
import tempfile
import unittest
from pathlib import Path

from go_stubs import needs_go
from typescript_ready import needs_typescript

from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool


def _ready(*grammars):
    return importlib.util.find_spec("tree_sitter") and all(
        importlib.util.find_spec(g) for g in grammars
    )


def write(root, files):
    for name, text in files.items():
        path = Path(root) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def client_side(output):
    return sorted(
        (
            (
                r.target_match["qualified_name"].split("::")[1],
                r.target_match["qualified_name"].split("::")[2].rsplit(".", 1)[-1],
                r.properties["direction"],
                r.properties.get("via_field"),
                r.properties["rule_id"],
            )
            for r in output.relationships
            if r.type == "CARRIES" and r.properties.get("side") == "client"
        ),
        key=lambda entry: tuple("" if part is None else part for part in entry),
    )


GO_SERVER = """package main

import (
\t"encoding/json"
\t"net/http"
)

type Item struct {
\tName string `json:"name"`
}

func items(w http.ResponseWriter, r *http.Request) {
\tjson.NewEncoder(w).Encode(Item{})
}

func main() {
\thttp.HandleFunc("/items", items)
\thttp.ListenAndServe(":8080", nil)
}
"""

GO_CLIENT = """package client

import (
\t"encoding/json"
\t"io"
\t"net/http"
)

type Price struct {
\tAmount int `json:"amount"`
}

type ItemView struct {
\tName  string `json:"name"`
\tPrice Price  `json:"price"`
}

type Note struct {
\tText string
}

func Fetch(base string) (*ItemView, error) {
\tresp, err := http.Get(base + "/items")
\tif err != nil {
\t\treturn nil, err
\t}
\tdefer resp.Body.Close()
\tvar out ItemView
\terr = json.NewDecoder(resp.Body).Decode(&out)
\treturn &out, err
}

func Raw(base string) ([]ItemView, error) {
\tresp, err := http.Get(base + "/items")
\tif err != nil {
\t\treturn nil, err
\t}
\tdata, _ := io.ReadAll(resp.Body)
\tvar out []ItemView
\treturn out, json.Unmarshal(data, &out)
}

// A handler decoding its own request is not a reply.
func Accept(w http.ResponseWriter, r *http.Request) {
\tvar n Note
\tjson.NewDecoder(r.Body).Decode(&n)
}
"""


@unittest.skipUnless(_ready("tree_sitter_go"), "tree-sitter-go is not installed")
@needs_go
class GoClientReplyTests(unittest.TestCase):
    def test_a_decoded_response_is_the_reply(self):
        with tempfile.TemporaryDirectory() as directory:
            write(
                directory,
                {
                    "svc/go.mod": "module example.com/svc\n\ngo 1.22\n",
                    "svc/main.go": GO_SERVER,
                    "client/go.mod": "module example.com/client\n\ngo 1.22\n",
                    "client/client.go": GO_CLIENT,
                },
            )
            output = asyncio.run(ServiceContractTool(Path(directory)).analyze("r"))
        rule = "service-contracts.client-reply-go-decode"
        self.assertEqual(
            client_side(output),
            [
                ("client/client.go", "ItemView", "response", None, rule),
                (
                    "client/client.go",
                    "Price",
                    "response",
                    "ItemView.Price",
                    "service-contracts.go-field-type",
                ),
            ],
        )
        # The handler's own type stays the server side.
        self.assertIn(
            ("svc/main.go", "Item", "response"),
            [
                (
                    r.target_match["qualified_name"].split("::")[1],
                    r.target_match["qualified_name"].split("::")[2],
                    r.properties["direction"],
                )
                for r in output.relationships
                if r.type == "CARRIES" and "side" not in r.properties
            ],
        )


TS_FILES = {
    "package.json": json.dumps({"name": "web"}),
    "tsconfig.json": json.dumps({"compilerOptions": {"strict": True}}),
    "server/main.go": GO_SERVER,
    "server/go.mod": "module example.com/svc\n\ngo 1.22\n",
    "src/api.ts": (
        "export interface Item { name: string; price: Price; }\n"
        "export interface Price { amount: number; }\n"
        "export interface Other { x: number; }\n"
        "export async function fetchItem(base: string): Promise<Item> {\n"
        "  const res = await fetch(`${base}/items`);\n"
        "  return res.json();\n"
        "}\n"
        "export const cast = async (base: string) => {\n"
        "  const res = await fetch(`${base}/items`);\n"
        "  return (await res.json()) as Item[];\n"
        "};\n"
        "// The type of an outer function is not the reply's.\n"
        "export function outer(base: string): Other {\n"
        "  const load = () => fetch(`${base}/items`);\n"
        "  load();\n"
        "  return { x: 1 };\n"
        "}\n"
    ),
}


@unittest.skipUnless(
    _ready("tree_sitter_go", "tree_sitter_typescript"), "grammars are not installed"
)
@needs_go
@needs_typescript
class ScriptClientReplyTests(unittest.TestCase):
    def test_the_requesting_functions_return_type_is_the_reply(self):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, TS_FILES)
            output = asyncio.run(ServiceContractTool(Path(directory)).analyze("r"))
        rule = "service-contracts.client-reply-return-type"
        field = "service-contracts.ts-field-type"
        self.assertEqual(
            sorted(set(client_side(output))),
            [
                ("src/api.ts", "Item", "response", None, rule),
                ("src/api.ts", "Price", "response", "Item.price", field),
            ],
        )


HANDLE_FILES = {
    **{k: v for k, v in TS_FILES.items() if not k.startswith("src/")},
    "src/api.ts": (
        "export interface Item { name: string; }\n"
        "export interface Handle<T> { raw: Response; value(): Promise<T>; }\n"
        "export interface Envelope<T> { data: T; status: number; }\n"
        "export async function load(base: string): Promise<Handle<Item>> {\n"
        "  const raw = await fetch(`${base}/items`);\n"
        "  return { raw, value: () => raw.json() };\n"
        "}\n"
        "export async function wrapped(base: string): Promise<Envelope<Item>> {\n"
        "  const res = await fetch(`${base}/items`);\n"
        "  return res.json();\n"
        "}\n"
    ),
}


@unittest.skipUnless(
    _ready("tree_sitter_go", "tree_sitter_typescript"), "grammars are not installed"
)
@needs_go
@needs_typescript
class HandleReplyTests(unittest.TestCase):
    def test_a_handle_on_the_reply_yields_its_type_argument(self):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, HANDLE_FILES)
            output = asyncio.run(ServiceContractTool(Path(directory)).analyze("r"))
        rule = "service-contracts.client-reply-return-type"
        found = set(client_side(output))
        # Handle holds T in no field (only value() returns it): the
        # document is Item. Envelope holds T under data: Item stays there.
        self.assertIn(("src/api.ts", "Handle", "response", None, rule), found)
        self.assertIn(("src/api.ts", "Item", "response", None, rule), found)
        self.assertIn(("src/api.ts", "Envelope", "response", None, rule), found)
        self.assertIn(
            (
                "src/api.ts",
                "Item",
                "response",
                "Envelope.data",
                "service-contracts.ts-field-type",
            ),
            found,
        )


AWAITED_FILES = {
    **{k: v for k, v in TS_FILES.items() if not k.startswith("src/")},
    "src/api.ts": (
        'import axios from "axios";\n'
        "export interface Item { name: string; }\n"
        "export async function load(base: string) {\n"
        "  const item = (\n"
        "    await axios.get<Item>(base + '/items')\n"
        "  ).data;\n"
        "  return item.name;\n"
        "}\n"
    ),
}


@unittest.skipUnless(
    _ready("tree_sitter_go", "tree_sitter_typescript"), "grammars are not installed"
)
@needs_go
@needs_typescript
class AwaitedTypedCallTests(unittest.TestCase):
    def test_an_awaited_calls_type_argument_is_the_reply(self):
        # The grammar reads `await axios.get<Item>(...)` as a call of
        # `await axios.get`; the compiler's call starts after `await`.
        with tempfile.TemporaryDirectory() as directory:
            write(directory, AWAITED_FILES)
            output = asyncio.run(ServiceContractTool(Path(directory)).analyze("r"))
        self.assertIn(
            (
                "src/api.ts",
                "Item",
                "response",
                None,
                "service-contracts.client-reply-type-argument",
            ),
            client_side(output),
        )


SPEC_CLIENT_FILES = {
    **{k: v for k, v in TS_FILES.items() if not k.startswith("src/")},
    "openapi.json": json.dumps(
        {
            "openapi": "3.0.0",
            "info": {"title": "svc", "version": "1"},
            "paths": {"/items": {"get": {"responses": {"200": {"description": "ok"}}}}},
        },
        indent=2,
    ),
    # A library's fetcher, returning more than its type parameter.
    "node_modules/fetcher/package.json": json.dumps(
        {"name": "fetcher", "types": "index.d.ts"}
    ),
    "node_modules/fetcher/index.d.ts": (
        "export type ApiResponse = { status: number; data?: unknown };\n"
        "export declare function fetchJson<T extends ApiResponse>(\n"
        "  url: string, init: { method: string },\n"
        "): Promise<T & { headers: unknown }>;\n"
    ),
    "src/api.ts": (
        'import { fetchJson } from "fetcher";\n'
        "export interface Item { name: string; }\n"
        "export function listItems() {\n"
        '  return fetchJson<{ status: 200; data: Item }>("/items", {\n'
        '    method: "GET",\n'
        "  });\n"
        "}\n"
    ),
}


@unittest.skipUnless(
    _ready("tree_sitter_go", "tree_sitter_typescript"), "grammars are not installed"
)
@needs_go
@needs_typescript
class UrlArgumentTypedCallTests(unittest.TestCase):
    def test_the_call_the_url_is_passed_to_gives_the_reply(self):
        # A client generated from the API document passes the operation's
        # path to a library's typed fetcher: its type argument is the
        # reply.
        with tempfile.TemporaryDirectory() as directory:
            write(directory, SPEC_CLIENT_FILES)
            output = asyncio.run(ServiceContractTool(Path(directory)).analyze("r"))
        self.assertIn(
            (
                "src/api.ts",
                "Item",
                "response",
                None,
                "service-contracts.client-reply-type-argument",
            ),
            client_side(output),
        )


HELPER_FILES = {
    **{k: v for k, v in TS_FILES.items() if not k.startswith("src/")},
    "src/http.ts": (
        'import axios from "axios";\n'
        "export interface Envelope<T> { data: T | null; error: unknown; }\n"
        "export async function get<T>(url: string): Promise<Envelope<T>> {\n"
        "  const res = await axios.get<T>(url);\n"
        "  return { data: res.data, error: null };\n"
        "}\n"
    ),
    "src/api.ts": (
        'import { get } from "./http";\n'
        "export interface Item { name: string; }\n"
        "export function loadItem(base: string) {\n"
        "  return get<Item>(base + '/items');\n"
        "}\n"
    ),
}


@unittest.skipUnless(
    _ready("tree_sitter_go", "tree_sitter_typescript"), "grammars are not installed"
)
@needs_go
@needs_typescript
class SharedHelperReplyTests(unittest.TestCase):
    def test_the_callers_type_argument_is_the_reply(self):
        # The helper requests with its own type parameter: the caller's
        # type argument is the reply, never the helper's envelope.
        with tempfile.TemporaryDirectory() as directory:
            write(directory, HELPER_FILES)
            output = asyncio.run(ServiceContractTool(Path(directory)).analyze("r"))
        self.assertEqual(
            sorted({(f, t, r) for f, t, _, _, r in client_side(output)}),
            [
                (
                    "src/api.ts",
                    "Item",
                    "service-contracts.client-reply-type-argument",
                )
            ],
        )


GENERIC_BASE_FILES = {
    **{k: v for k, v in HELPER_FILES.items() if k != "src/api.ts"},
    "src/base.ts": (
        'import { get } from "./http";\n'
        "export abstract class ReadOnlyApi<Read> {\n"
        "  abstract baseRoute: string;\n"
        "  getAll() {\n"
        "    return get<Read>(this.baseRoute);\n"
        "  }\n"
        "}\n"
        "export abstract class CrudApi<Create, Read> extends ReadOnlyApi<Read> {}\n"
    ),
    "src/items.ts": (
        'import { CrudApi } from "./base";\n'
        "export interface ItemCreate { name: string; }\n"
        "export interface Item { name: string; }\n"
        "export class ItemApi extends CrudApi<ItemCreate, Item> {\n"
        "  baseRoute = '/items';\n"
        "}\n"
    ),
}


@unittest.skipUnless(
    _ready("tree_sitter_go", "tree_sitter_typescript"), "grammars are not installed"
)
@needs_go
@needs_typescript
class GenericBaseReplyTests(unittest.TestCase):
    def test_the_subclass_type_argument_is_the_reply(self):
        # The base class requests with its own type parameter, which each
        # subclass gives through the classes it extends.
        with tempfile.TemporaryDirectory() as directory:
            write(directory, GENERIC_BASE_FILES)
            output = asyncio.run(ServiceContractTool(Path(directory)).analyze("r"))
        self.assertEqual(
            sorted({(f, t, r) for f, t, _, _, r in client_side(output)}),
            [
                (
                    "src/items.ts",
                    "Item",
                    "service-contracts.client-reply-type-argument",
                )
            ],
        )

    def test_a_decorated_subclass_gives_its_type_argument(self):
        # The subclass's name follows decorator lines, where the compiler
        # starts the class.
        files = {
            **GENERIC_BASE_FILES,
            "src/items.ts": (
                'import { CrudApi } from "./base";\n'
                "function Injectable(options: object) {\n"
                "  return (target: object) => {};\n"
                "}\n"
                "export interface ItemCreate { name: string; }\n"
                "export interface Item { name: string; }\n"
                "@Injectable({\n"
                "  providedIn: 'root',\n"
                "})\n"
                "export class ItemApi extends CrudApi<ItemCreate, Item> {\n"
                "  baseRoute = '/items';\n"
                "}\n"
            ),
        }
        with tempfile.TemporaryDirectory() as directory:
            write(directory, files)
            output = asyncio.run(ServiceContractTool(Path(directory)).analyze("r"))
        self.assertEqual(
            sorted({(f, t, r) for f, t, _, _, r in client_side(output)}),
            [
                (
                    "src/items.ts",
                    "Item",
                    "service-contracts.client-reply-type-argument",
                )
            ],
        )


WRAPPED_BASE_FILES = {
    **GENERIC_BASE_FILES,
    "src/base.ts": (
        'import { get } from "./http";\n'
        "export interface Page<T> { items: T[]; total: number; }\n"
        "export abstract class ReadOnlyApi<Read> {\n"
        "  abstract baseRoute: string;\n"
        "  getAll() {\n"
        "    return get<Page<Read>>(this.baseRoute);\n"
        "  }\n"
        "}\n"
        "export abstract class CrudApi<Create, Read> extends ReadOnlyApi<Read> {}\n"
    ),
}


@unittest.skipUnless(
    _ready("tree_sitter_go", "tree_sitter_typescript"), "grammars are not installed"
)
@needs_go
@needs_typescript
class WrappedTypeParameterReplyTests(unittest.TestCase):
    def test_the_wrapper_and_the_subclass_type_argument(self):
        # The base class requests a page of its own type parameter: the
        # reply is the page, and what each subclass gives the parameter
        # sits in the page's items.
        with tempfile.TemporaryDirectory() as directory:
            write(directory, WRAPPED_BASE_FILES)
            output = asyncio.run(ServiceContractTool(Path(directory)).analyze("r"))
        self.assertEqual(
            sorted({(f, t, v, r) for f, t, _, v, r in client_side(output)}),
            [
                (
                    "src/base.ts",
                    "Page",
                    None,
                    "service-contracts.client-reply-type-argument",
                ),
                (
                    "src/items.ts",
                    "Item",
                    "Page.items",
                    "service-contracts.ts-field-type",
                ),
            ],
        )

    def test_a_type_at_two_places_of_the_reply_is_followed_from_both(self):
        # One request takes the reply as the page, another (to the same
        # route) as the item itself: the item sits at the top of one
        # document and in the page's items of the other.
        files = {
            **WRAPPED_BASE_FILES,
            "src/base.ts": WRAPPED_BASE_FILES["src/base.ts"].replace(
                "  getAll() {\n",
                "  getOne() {\n"
                "    return get<Read>(this.baseRoute);\n"
                "  }\n"
                "  getAll() {\n",
            ),
        }
        with tempfile.TemporaryDirectory() as directory:
            write(directory, files)
            output = asyncio.run(ServiceContractTool(Path(directory)).analyze("r"))
        self.assertIn(
            ("src/items.ts", "Item", "Page.items", "service-contracts.ts-field-type"),
            {(f, t, v, r) for f, t, _, v, r in client_side(output)},
        )


RETURNING_HELPER_FILES = {
    **{k: v for k, v in TS_FILES.items() if not k.startswith("src/")},
    "src/fetcher.ts": (
        "export async function apiFetch<TData, TBody>({ url, body }: "
        "{ url: string; body?: TBody }): Promise<TData> {\n"
        "  const response = await fetch(url, { method: 'GET' });\n"
        "  return await response.json();\n"
        "}\n"
    ),
    "src/api.ts": (
        'import { apiFetch } from "./fetcher";\n'
        'import type * as Schemas from "./schemas";\n'
        "export const fetchItem = (base: string) =>\n"
        "  apiFetch<Schemas.Item, undefined>({ url: base + '/items' });\n"
    ),
    "src/schemas.ts": "export interface Item { name: string; }\n",
}


@unittest.skipUnless(
    _ready("tree_sitter_go", "tree_sitter_typescript"), "grammars are not installed"
)
@needs_go
@needs_typescript
class ReturningHelperReplyTests(unittest.TestCase):
    def test_the_callers_type_argument_for_the_returned_parameter(self):
        # A generated fetcher returns `Promise<TData>`: each caller's type
        # argument at TData is the reply.
        with tempfile.TemporaryDirectory() as directory:
            write(directory, RETURNING_HELPER_FILES)
            output = asyncio.run(ServiceContractTool(Path(directory)).analyze("r"))
        self.assertEqual(
            sorted({(f, t, r) for f, t, _, _, r in client_side(output)}),
            [
                (
                    "src/schemas.ts",
                    "Item",
                    "service-contracts.client-reply-type-argument",
                )
            ],
        )


WRAPPED_FILES = {
    **{k: v for k, v in TS_FILES.items() if not k.startswith("src/")},
    "src/api.ts": (
        "export interface Item { name: string; }\n"
        "async function json<T>(sent: Promise<Response>): Promise<T> {\n"
        "  return (await sent).json();\n"
        "}\n"
        "export const loadItem = (base: string) =>\n"
        "  json<Item>(fetch(base + '/items'));\n"
    ),
}


@unittest.skipUnless(
    _ready("tree_sitter_go", "tree_sitter_typescript"), "grammars are not installed"
)
@needs_go
@needs_typescript
class WrappedRequestReplyTests(unittest.TestCase):
    def test_the_type_argument_the_wrapping_call_returns(self):
        # The request is made inside the arguments of a call whose function
        # returns its type argument.
        with tempfile.TemporaryDirectory() as directory:
            write(directory, WRAPPED_FILES)
            output = asyncio.run(ServiceContractTool(Path(directory)).analyze("r"))
        self.assertEqual(
            sorted({(f, t, r) for f, t, _, _, r in client_side(output)}),
            [("src/api.ts", "Item", "service-contracts.client-reply-type-argument")],
        )


GENERIC_BODY_FILES = {
    **{k: v for k, v in TS_FILES.items() if not k.startswith("src/")},
    "src/http.ts": (
        'import axios from "axios";\n'
        "export async function post<T>(url: string, data: unknown) {\n"
        "  const res = await axios.post<T>(url, data);\n"
        "  return res.data;\n"
        "}\n"
    ),
    "src/base.ts": (
        'import { post } from "./http";\n'
        "export abstract class CrudApi<Create, Read> {\n"
        "  abstract baseRoute: string;\n"
        "  createOne(payload: Partial<Create>) {\n"
        "    return post<Read>(this.baseRoute, payload);\n"
        "  }\n"
        "}\n"
    ),
    "src/items.ts": (
        'import { CrudApi } from "./base";\n'
        "export interface ItemCreate { name: string; }\n"
        "export interface Item { name: string; }\n"
        "export class ItemApi extends CrudApi<ItemCreate, Item> {\n"
        "  baseRoute = '/items';\n"
        "}\n"
    ),
}


@unittest.skipUnless(
    _ready("tree_sitter_go", "tree_sitter_typescript"), "grammars are not installed"
)
@needs_go
@needs_typescript
class GenericBaseBodyTests(unittest.TestCase):
    def test_the_subclass_type_argument_is_the_body(self):
        # The base method takes the body as its class's type parameter,
        # which each subclass gives.
        with tempfile.TemporaryDirectory() as directory:
            files = dict(GENERIC_BODY_FILES)
            write(directory, files)
            output = asyncio.run(ServiceContractTool(Path(directory)).analyze("r"))
        self.assertIn(
            (
                "src/items.ts",
                "ItemCreate",
                "request",
                None,
                "service-contracts.client-body-parameter",
            ),
            client_side(output),
        )


PY_FILES = {
    "server/go.mod": "module example.com/svc\n\ngo 1.22\n",
    "server/main.go": GO_SERVER,
    "client/__init__.py": "",
    "client/models.py": (
        "from dataclasses import dataclass\n"
        "\n"
        "@dataclass\n"
        "class ItemView:\n"
        "    name: str\n"
        "\n"
        "class Other:\n"
        "    pass\n"
    ),
    "client/api.py": (
        "from typing import Optional\n"
        "import requests\n"
        "from client.models import ItemView, Other\n"
        "\n"
        "def annotated(base) -> Optional[list[ItemView]]:\n"
        '    return requests.get(base + "/items").json()\n'
        "\n"
        "def built(base):\n"
        '    data = requests.get(base + "/items").json()\n'
        "    return ItemView(**data)\n"
        "\n"
        "def outer(base) -> Other:\n"
        "    def load():\n"
        '        return requests.get(base + "/items")\n'
        "    load()\n"
        "    return Other()\n"
    ),
}

PY_SYMBOLS = {
    "ItemView": "scip-python python client 0 `client.models`/ItemView#",
    "Other": "scip-python python client 0 `client.models`/Other#",
    "Optional": "scip-python python python-stdlib 3.11 typing/Optional.",
    "list": "scip-python python python-stdlib 3.11 builtins/list#",
    "dataclass": "scip-python python python-stdlib 3.11 dataclasses/dataclass().",
}


def python_index(directory, files):
    """A scip-python index of ``files`` recording every written name of
    PY_SYMBOLS; a class statement's name is its definition."""
    import deepthought
    from deepthought.analysis.tools.scip.proto import scip_pb2 as wire

    built = wire.Index()
    built.metadata.tool_info.name = "scip-python"
    built.metadata.tool_info.version = "0.6.8"
    pattern = re.compile(r"\b(" + "|".join(map(re.escape, PY_SYMBOLS)) + r")\b")
    for path, source in files.items():
        if not path.endswith(".py"):
            continue
        document = built.documents.add(relative_path=path)
        for line, written in enumerate(source.split("\n")):
            for match in pattern.finditer(written):
                defines = written.startswith("class " + match.group(1))
                document.occurrences.add(
                    symbol=PY_SYMBOLS[match.group(1)],
                    range=[line, match.start(), match.end()],
                    symbol_roles=wire.Definition if defines else 0,
                )
    path = Path(directory) / ".index.scip"
    path.write_bytes(built.SerializeToString())
    return deepthought.ingest_scip(path, repository_id="r"), "sha256:test"


@unittest.skipUnless(
    _ready("tree_sitter_go", "tree_sitter_python"), "grammars are not installed"
)
@needs_go
class PythonClientReplyTests(unittest.TestCase):
    def carried(self, files):
        with tempfile.TemporaryDirectory() as directory:
            write(directory, files)
            output = asyncio.run(
                ServiceContractTool(Path(directory)).analyze(
                    "r", scip_indexes=(python_index(directory, files),)
                )
            )
        return sorted(
            (r.target_match["qualified_name"].split("::")[2], r.properties["line"])
            for r in output.relationships
            if r.type == "CARRIES"
            and r.properties.get("rule_id")
            == "service-contracts.client-reply-python-return"
        )

    def test_the_annotation_is_the_reply(self):
        # One edge per route and type: the first request carries it. The
        # outer function's annotation is not the nested request's reply.
        self.assertEqual(self.carried(PY_FILES), [("ItemView", 6)])

    def test_a_class_built_from_the_reply_is_the_reply(self):
        files = dict(PY_FILES)
        files["client/api.py"] = files["client/api.py"].replace(
            "def annotated(base) -> Optional[list[ItemView]]:", "def annotated(base):"
        )
        self.assertEqual(self.carried(files), [("ItemView", 9)])


# A generated client: one method describes the request (its URL and
# method), another sends it and takes the reply.
BUILDER = b"""export class Api {
  async listOpts(): Promise<Opts> {
    const urlPath = `/items/`;
    return { path: urlPath, method: "GET" };
  }
  async listRaw(): Promise<ApiResponse<Item[]>> {
    const opts = await this.listOpts();
    return new JSONApiResponse(await this.request(opts));
  }
  async inline(): Promise<Item> {
    return fetch(`/items/`).then((r) => r.json());
  }
}
"""


class RequestBuilderTests(unittest.TestCase):
    def setUp(self):
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        self.tree = make_parser("typescript", "").parse(BUILDER)

    def request(self, line, text):
        from types import SimpleNamespace

        column = BUILDER.split(b"\n")[line - 1].index(text)
        return SimpleNamespace(file="src/api.ts", line=line, column=column)

    def test_a_method_returning_the_requests_description_hands_it_on(self):
        from deepthought.analysis.tools.service_contracts.tool import (
            _FUNCTION_NODES,
            _callers,
            _describing_request,
            _innermost,
        )

        request = self.request(3, b"`/items/`")
        function = _innermost(self.tree, 3, request.column, _FUNCTION_NODES["script"])
        name = _describing_request(function, self.tree, request, BUILDER)
        self.assertEqual(name.text, b"listOpts")

        class Index:
            def references_to(self, sites):
                assert sites == [("src/api.ts", 2, 8)]
                return [("src/api.ts", 7, 29, sites[0])]

        callers = _callers(
            Index(), {"src/api.ts": (self.tree, BUILDER)}, "src/api.ts", name
        )
        self.assertEqual(
            [f.child_by_field_name("name").text for _, f in callers], [b"listRaw"]
        )

    def test_a_method_sending_the_request_takes_the_reply_itself(self):
        from deepthought.analysis.tools.service_contracts.tool import (
            _FUNCTION_NODES,
            _describing_request,
            _innermost,
        )

        request = self.request(11, b"`/items/`")
        function = _innermost(self.tree, 11, request.column, _FUNCTION_NODES["script"])
        self.assertIsNone(_describing_request(function, self.tree, request, BUILDER))
