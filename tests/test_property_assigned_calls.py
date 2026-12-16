"""Calls of a function through the property of an object type it is
assigned to: a hook reads ``callEndpoint`` from a value of the type
(``const { callEndpoint } = useContext(ServerContext)``) and calls it, and
an object of the type elsewhere holds the function (``const value:
ServerContextValue = { callEndpoint }``). The index resolves the read and
the object's property to the type's member; the request the function sends
is folded from the call's arguments, through the hook's own callers."""

import asyncio
import importlib.util
from pathlib import Path
import tempfile
import unittest

from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool
from deepthought.analysis.tools.service_contracts.routes.http import PLACEHOLDER
from typescript_ready import needs_typescript

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_typescript"
)

FILES = {
    "contexts/server.ts": """import { createContext } from 'react'
export type ServerContextValue = {
  callEndpoint: (args: { method: string; path: string; params?: unknown }) => Promise<unknown>
}
export const ServerContext = createContext<ServerContextValue>({
  callEndpoint: () => { throw new Error('not available') },
})
""",
    "contexts/useEndpoint.ts": """import { useCallback, useContext } from 'react'
import { ServerContext } from './server'
export function useEndpoint(method: string, path: string) {
  const { callEndpoint } = useContext(ServerContext)
  return useCallback((params?: unknown) => callEndpoint({ method, path, params }), [callEndpoint])
}
""",
    "client/provider.ts": """import { ServerContext, type ServerContextValue } from '../contexts/server'
const callEndpoint = async ({ method, path, params }: { method: string; path: string; params?: unknown }) => {
  const response = await fetch(`/api${path}`, { method, body: JSON.stringify(params) })
  return response.json()
}
export const value: ServerContextValue = { callEndpoint }
""",
    "client/pages.ts": """import { useEndpoint } from '../contexts/useEndpoint'
export const useCreate = () => useEndpoint('POST', '/v1/channels.create')
export const useList = () => useEndpoint('GET', '/v1/channels.list')
""",
}

OWN = "scip-typescript npm r 1.0.0 "
MEMBER = OWN + "contexts/`server.ts`/ServerContextValue#typeLiteral0:callEndpoint."
FUNCTION = OWN + "client/`provider.ts`/callEndpoint."
DEFINITION = 1

# (0-based line, name, nth occurrence on the line, symbol, roles)
OCCURRENCES = {
    "contexts/server.ts": [
        (2, "callEndpoint", 0, MEMBER, DEFINITION),
        (5, "callEndpoint", 0, MEMBER, 0),
    ],
    "contexts/useEndpoint.ts": [
        (3, "callEndpoint", 0, "local 4", DEFINITION),
        (3, "callEndpoint", 0, MEMBER, 0),
        (4, "callEndpoint", 0, "local 4", 0),
        (4, "callEndpoint", 1, "local 4", 0),
    ],
    "client/provider.ts": [
        (1, "callEndpoint", 0, FUNCTION, DEFINITION),
        (5, "callEndpoint", 0, MEMBER, 0),
        (5, "callEndpoint", 0, FUNCTION, 0),
    ],
}


# The same object with the function written inside it: the index resolves
# the method's name to the type's member.
INLINE = {
    "client/provider.ts": """import { ServerContext, type ServerContextValue } from '../contexts/server'
export const value: ServerContextValue = {
  async callEndpoint({ method, path, params }) {
    const response = await fetch(`/api${path}`, { method, body: JSON.stringify(params) })
    return response.json()
  },
}
""",
}
INLINE_OCCURRENCES = {"client/provider.ts": [(2, "callEndpoint", 0, MEMBER, 0)]}


def scip_index(directory, files=FILES, occurrences=OCCURRENCES):
    import deepthought
    from deepthought.analysis.tools.scip.proto import scip_pb2 as wire

    index = wire.Index()
    index.metadata.tool_info.name = "scip-typescript"
    index.metadata.tool_info.version = "0.6.2"
    for path, found in occurrences.items():
        document = index.documents.add(relative_path=path)
        lines = files[path].split("\n")
        for line, name, nth, symbol, roles in found:
            column = -1
            for _ in range(nth + 1):
                column = lines[line].index(name, column + 1)
            document.occurrences.add(
                symbol=symbol,
                range=[line, column, column + len(name)],
                symbol_roles=roles,
            )
    for path in files:
        if path not in occurrences:
            index.documents.add(relative_path=path)
    path = Path(directory) / "index.scip"
    path.write_bytes(index.SerializeToString())
    return deepthought.ingest_scip(
        path, repository_id="r", default_position_encoding="utf-16"
    ), "sha256:test"


def requests(files=FILES, occurrences=OCCURRENCES):
    with (
        tempfile.TemporaryDirectory() as directory,
        tempfile.TemporaryDirectory() as scratch,
    ):
        for path, text in files.items():
            (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
            (Path(directory) / path).write_text(text)
        tool = ServiceContractTool(Path(directory))
        asyncio.run(
            tool.analyze(
                "r",
                languages={"typescript"},
                scip_indexes=[scip_index(scratch, files, occurrences)],
            )
        )
        _, _, found, _, _ = tool.last_facts
        return sorted(
            (q.file, q.line, q.method, q.url.replace(PLACEHOLDER, "{?}")) for q in found
        )


@unittest.skipUnless(READY, "tree-sitter TypeScript grammar is not installed")
@needs_typescript
class PropertyAssignedCallTest(unittest.TestCase):
    def test_requests_of_each_hook_call(self):
        self.assertEqual(
            requests(),
            [
                ("client/provider.ts", 3, "GET", "/api/v1/channels.list"),
                ("client/provider.ts", 3, "POST", "/api/v1/channels.create"),
            ],
        )

    def test_function_written_in_the_object(self):
        files = {**FILES, **INLINE}
        occurrences = {**OCCURRENCES, **INLINE_OCCURRENCES}
        self.assertEqual(
            requests(files, occurrences),
            [
                ("client/provider.ts", 4, "GET", "/api/v1/channels.list"),
                ("client/provider.ts", 4, "POST", "/api/v1/channels.create"),
            ],
        )


if __name__ == "__main__":
    unittest.main()
