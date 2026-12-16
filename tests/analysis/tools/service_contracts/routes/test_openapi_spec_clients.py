"""Requests of JavaScript/TypeScript clients generated from an OpenAPI
document the repository keeps, whichever generator wrote them: the
operation's path template and HTTP method, written as string literals in
one function (service_contracts.web.spec_requests)."""

import asyncio
import importlib.util
import tempfile
import unittest
from pathlib import Path

from typescript_ready import needs_typescript

from deepthought.analysis.tools.service_contracts.routes import openapi_specs
from deepthought.analysis.tools.service_contracts.routes.http import PLACEHOLDER
from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool
from deepthought.core.tools.evidence import get_rule

READY = (
    importlib.util.find_spec("tree_sitter")
    and importlib.util.find_spec("tree_sitter_typescript")
    and importlib.util.find_spec("yaml")
)

SPEC = """openapi: "3.0.0"
info: {title: Pets, version: "1"}
servers:
  - url: https://{host}/v1
    variables: {host: {default: localhost}}
paths:
  /pets:
    get: {operationId: listPets}
    post: {operationId: addPet}
  /pets/{petId}:
    get: {operationId: showPet}
    delete: {operationId: deletePet}
  /store/order:
    post: {operationId: placeOrder}
"""

FILES = {
    "api/openapi.yaml": SPEC,
    # Another JSON document that is no OpenAPI document.
    "web/package.json": '{"name": "web", "paths": {"/pets": {}}}',
    # A helper taking the path and the method (openapi-generator's
    # javascript client).
    "web/src/client/DefaultApi.js": (
        "export default class DefaultApi {\n"
        "  listPets(callback) {\n"
        "    return this.apiClient.callApi(\n"
        "      '/pets', 'GET', {}, {}, {}, {}, null, [], [], [], null, callback\n"
        "    );\n"
        "  }\n"
        "}\n"
    ),
    # An options object, the path filled in by replace (typescript-fetch).
    "web/src/fetch/PetApi.ts": (
        "export class PetApi extends BaseAPI {\n"
        "  async deletePetRaw(id: string) {\n"
        "    const response = await this.request({\n"
        "      path: `/pets/{petId}`.replace(`{${'petId'}}`, encodeURIComponent(id)),\n"
        "      method: 'DELETE',\n"
        "    });\n"
        "    return response;\n"
        "  }\n"
        "}\n"
    ),
    # The path in a variable beside the options (typescript-axios).
    "web/src/axios/api.ts": (
        "export const StoreApiAxiosParamCreator = function () {\n"
        "  return {\n"
        "    placeOrder: async (order: Order) => {\n"
        "      const localVarPath = `/store/order`;\n"
        "      const localVarRequestOptions = { method: 'POST', ...options };\n"
        "      return { url: toPathString(localVarPath), options: localVarRequestOptions };\n"
        "    },\n"
        "  };\n"
        "};\n"
    ),
    # The parameter interpolated (swagger-typescript-api).
    "web/src/sta/Api.ts": (
        "export class Api extends HttpClient {\n"
        "  showPet = (petId: string) =>\n"
        '    this.request<Pet>({ path: `/pets/${petId}`, method: "GET" });\n'
        "}\n"
    ),
    # GET left out, the client's default, in a file with other requests
    # (oazapfts); a query string appended to the path.
    "web/src/oazapfts.ts": (
        "export function listPets(limit?: number, opts?: RequestOpts) {\n"
        "  return oazapfts.fetchJson(`/pets${QS.query({ limit })}`, { ...opts });\n"
        "}\n"
        "export function addPet(pet: Pet, opts?: RequestOpts) {\n"
        "  return oazapfts.fetchJson('/pets', { ...opts, method: 'POST' });\n"
        "}\n"
    ),
    # No method written beside the path, a path the document does not
    # declare, and a method the path does not have.
    "web/src/other.ts": (
        "export const label = () => '/pets';\n"
        "export const unknown = () => ({ path: '/owners', method: 'GET' });\n"
        "export const wrong = () => ({ path: '/store/order', method: 'GET' });\n"
    ),
    # A request another reader reads is not read twice.
    "web/src/hand.ts": (
        "export const add = () => fetch('/pets', { method: 'POST' });\n"
    ),
    "server/src/app.ts": (
        "import express from 'express';\n"
        "const app = express();\n"
        "app.get('/v1/pets/:petId', (req, res) => res.json({}));\n"
        "app.delete('/v1/pets/:petId', (req, res) => res.json({}));\n"
    ),
}


class PathKeyTests(unittest.TestCase):
    def test_path_key(self):
        self.assertEqual(openapi_specs.path_key("/pets/{petId}"), ("pets", "{}"))
        self.assertEqual(openapi_specs.path_key("/pets/" + PLACEHOLDER), ("pets", "{}"))
        self.assertIsNone(openapi_specs.path_key("/{id}"))
        self.assertIsNone(openapi_specs.path_key("/"))
        self.assertEqual(
            openapi_specs.path_keys("/pets" + PLACEHOLDER),
            [("pets",)],
        )

    def test_base_path(self):
        self.assertEqual(openapi_specs.base_path({"basePath": "/v2/"}), "/v2")
        self.assertEqual(
            openapi_specs.base_path({"servers": [{"url": "https://h/api"}]}), "/api"
        )
        self.assertEqual(
            openapi_specs.base_path({"servers": [{"url": "/{version}"}]}), ""
        )
        self.assertEqual(
            openapi_specs.base_path({"servers": [{"url": "/a"}, {"url": "/b"}]}), ""
        )


@unittest.skipUnless(READY, "tree-sitter grammars or PyYAML are not installed")
@needs_typescript
class SpecClientTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        root = Path(self.directory.name)
        for name, text in FILES.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        self.tool = ServiceContractTool(root)
        self.output = asyncio.run(self.tool.analyze("r"))

    def tearDown(self):
        self.directory.cleanup()

    def test_requests(self):
        _, _, requests, _, _ = self.tool.last_facts
        found = sorted(
            (q.file, q.line, q.client, q.method, q.url.replace(PLACEHOLDER, "{?}"))
            for q in requests
        )
        self.assertEqual(
            found,
            [
                ("web/src/axios/api.ts", 4, "openapi-spec", "POST", "/v1/store/order"),
                ("web/src/client/DefaultApi.js", 4, "openapi-spec", "GET", "/v1/pets"),
                (
                    "web/src/fetch/PetApi.ts",
                    4,
                    "openapi-spec",
                    "DELETE",
                    "/v1/pets/{?}",
                ),
                ("web/src/hand.ts", 1, "fetch", "POST", "/pets"),
                ("web/src/oazapfts.ts", 2, "openapi-spec", "GET", "/v1/pets"),
                ("web/src/oazapfts.ts", 5, "openapi-spec", "POST", "/v1/pets"),
                ("web/src/sta/Api.ts", 3, "openapi-spec", "GET", "/v1/pets/{?}"),
            ],
        )

    def test_links_carry_the_spec_rule(self):
        linked = sorted(
            (r.properties["request"], r.properties["rule_id"])
            for r in self.output.relationships
            if r.type == "REQUESTS"
        )
        self.assertEqual(
            linked,
            [
                ("DELETE /v1/pets/{?}", "service-contracts.openapi-spec-client-path"),
                ("GET /v1/pets/{?}", "service-contracts.openapi-spec-client-path"),
            ],
        )
        self.assertEqual(
            get_rule("service-contracts.openapi-spec-client-path").evidence_type,
            "pattern_matched",
        )


if __name__ == "__main__":
    unittest.main()
