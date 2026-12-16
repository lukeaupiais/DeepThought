"""A type written as a type argument of the repository's generic type
(``ApiResponse<Item>``, ``Page[Item]``) is carried where the generic type's
field written with that type parameter puts it (``ApiResponse.data``,
``Page.items``), not beside the generic type at the top of the document."""

import tempfile
import unittest

from analysis.tools.service_contracts.payloads.test_client_reply_types import (
    TS_FILES,
    _ready,
)
from analysis.tools.service_contracts.payloads.test_payload_field_types import (
    carried,
    index,
)
from typescript_ready import needs_typescript

from go_stubs import needs_go

GO_SERVER = """package main

import "net/http"

func items(w http.ResponseWriter, r *http.Request) {}

func main() {
\thttp.HandleFunc("/items", items)
\thttp.HandleFunc("/page", items)
\thttp.ListenAndServe(":8080", nil)
}
"""

TS_WRAPPED = {
    **{k: v for k, v in TS_FILES.items() if not k.startswith("src/")},
    "server/main.go": GO_SERVER,
    "src/http.ts": (
        'import axios from "axios";\n'
        "export interface ApiResponse<T> { code: number; data: T | null; }\n"
        "export async function get<T>(url: string) {\n"
        "  const res = await axios.get<ApiResponse<T>>(url);\n"
        "  return res.data;\n"
        "}\n"
    ),
    "src/api.ts": (
        'import axios from "axios";\n'
        'import { get } from "./http";\n'
        "export interface Item { name: string; }\n"
        "export interface Page<T> { items: T[]; total: number; }\n"
        "export function loadItem(base: string) {\n"
        "  return get<Item>(base + '/items');\n"
        "}\n"
        "export function loadPage(base: string) {\n"
        "  return axios.get<Page<Item>>(base + '/page');\n"
        "}\n"
    ),
}


@unittest.skipUnless(
    _ready("tree_sitter_go", "tree_sitter_typescript"), "grammars are not installed"
)
@needs_go
@needs_typescript
class ScriptTypeArgumentFieldTests(unittest.TestCase):
    def test_the_argument_sits_in_the_field_written_with_the_parameter(self):
        # The helper wraps its caller's type in ApiResponse; the direct call
        # asks for a Page of items.
        with tempfile.TemporaryDirectory() as directory:
            found, _, _ = carried(directory, TS_WRAPPED)
        self.assertEqual(
            sorted({f[:4] for f in found if f[2] or "client" in f[4]}),
            [
                (
                    "ApiResponse",
                    "response",
                    (),
                    None,
                ),
                ("Item", "response", ("ApiResponse.data",), "ApiResponse.data"),
                ("Item", "response", ("Page.items",), "Page.items"),
                ("Page", "response", (), None),
            ],
        )


    def test_a_helper_handing_on_part_of_the_reply_is_read_as_requested(self):
        # get<T> returns only the envelope's data, but the request is for
        # the whole envelope: that is what travels.
        files = {
            **TS_WRAPPED,
            "src/http.ts": (
                'import axios from "axios";\n'
                "export interface ApiResponse<T> { code: number; data: T | null; }\n"
                "export function get<T>(url: string): Promise<T> {\n"
                "  return axios.get<ApiResponse<T>>(url).then((r) => r.data.data as T);\n"
                "}\n"
            ),
        }
        with tempfile.TemporaryDirectory() as directory:
            found, _, _ = carried(directory, files)
        self.assertIn(
            ("Item", "response", ("ApiResponse.data",), "ApiResponse.data"),
            {f[:4] for f in found},
        )
        self.assertNotIn(("Item", "response", (), None), {f[:4] for f in found})

    def test_an_alias_that_stands_for_its_parameter_adds_no_place(self):
        # type Reply<T> = T: the reply is the argument itself, at the top.
        files = {
            **{k: v for k, v in TS_WRAPPED.items() if not k.startswith("src/")},
            "src/api.ts": (
                'import axios from "axios";\n'
                "export type Reply<T> = T;\n"
                "export type Maybe<T> = (T | null);\n"
                "export interface Item { name: string; }\n"
                "export function loadItem(base: string) {\n"
                "  return axios.get<Reply<Item>>(base + '/items');\n"
                "}\n"
                "export function loadPage(base: string) {\n"
                "  return axios.get<Maybe<Item>>(base + '/page');\n"
                "}\n"
            ),
        }
        with tempfile.TemporaryDirectory() as directory:
            found, _, _ = carried(directory, files)
        self.assertEqual(
            sorted({f[:4] for f in found if "client" in f[4]}),
            [
                ("Item", "response", (), None),
                ("Maybe", "response", (), None),
                ("Reply", "response", (), None),
            ],
        )


SCHEMAS = """from typing import Generic, TypeVar
from pydantic import BaseModel

T = TypeVar("T")

class Item(BaseModel):
    name: str

class Page[DataT: BaseModel](BaseModel):
    items: list[DataT]
    total: int

class Envelope(BaseModel, Generic[T]):
    data: T | None
"""

MAIN = """from fastapi import FastAPI
from .schemas import Envelope, Item, Page

app = FastAPI()

@app.get("/items", response_model=Page[Item])
def items():
    return None

@app.get("/item")
def item() -> Envelope[Item]:
    return None
"""

PY_FILES = {"app/__init__.py": "", "app/schemas.py": SCHEMAS, "app/main.py": MAIN}
STDLIB = "scip-python python python-stdlib 3.11 "
PACKAGE = "scip-python python app 0 `app.schemas`/"
PY_SYMBOLS = {
    "str": STDLIB + "builtins/str#",
    "int": STDLIB + "builtins/int#",
    "list": STDLIB + "builtins/list#",
    "Generic": STDLIB + "typing/Generic#",
    "TypeVar": STDLIB + "typing/TypeVar#",
    "BaseModel": "scip-python python pydantic 2.9.0 `pydantic.main`/BaseModel#",
    **{name: PACKAGE + name + "#" for name in ("Item", "Page", "Envelope")},
}


@unittest.skipUnless(
    _ready("tree_sitter_python"), "tree-sitter grammars are not installed"
)
class PythonTypeArgumentFieldTests(unittest.TestCase):
    def test_pep_695_and_generic_bases_place_the_argument(self):
        with tempfile.TemporaryDirectory() as directory:
            found, _, _ = carried(
                directory,
                PY_FILES,
                languages=["python"],
                scip_indexes=(index(directory, PY_FILES, PY_SYMBOLS),),
            )
        self.assertEqual(
            sorted({f[:4] for f in found}),
            [
                ("Envelope", "response", (), None),
                ("Item", "response", ("Envelope.data",), "Envelope.data"),
                ("Item", "response", ("Page.items",), "Page.items"),
                ("Page", "response", (), None),
            ],
        )


if __name__ == "__main__":
    unittest.main()
