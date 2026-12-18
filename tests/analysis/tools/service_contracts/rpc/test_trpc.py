"""tRPC routers composed across modules, the adapter's endpoint, and the
client calls that reach each procedure."""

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

FILES = {
    "packages/api/package.json": '{"dependencies": {"@trpc/server": "^11.0.0"}}',
    "packages/api/src/trpc.ts": """import { initTRPC } from "@trpc/server";
const t = initTRPC.create();
export const createTRPCRouter = t.router;
export const mergeRouters = t.mergeRouters;
export const publicProcedure = t.procedure;
""",
    "packages/api/src/router/post.ts": """import { z } from "zod";
import { createTRPCRouter, publicProcedure } from "../trpc";

export const postRouter = createTRPCRouter({
  all: publicProcedure.query(({ ctx }) => ctx.db.query.Post.findMany()),
  byId: publicProcedure
    .input(z.object({ id: z.string() }))
    .query(({ input }) => input.id),
  create: publicProcedure.input(z.string()).mutation(({ input }) => input),
  admin: {
    purge: publicProcedure.mutation(() => null),
  },
});
""",
    "packages/api/src/router/health.ts": """import { createTRPCRouter, publicProcedure } from "../trpc";

export const healthRouter = createTRPCRouter({
  ping: publicProcedure.query(() => "pong"),
});
""",
    "packages/api/src/root.ts": """import { createTRPCRouter, mergeRouters } from "./trpc";
import { postRouter } from "./router/post";
import { healthRouter } from "./router/health";

export const appRouter = mergeRouters(
  createTRPCRouter({ post: postRouter }),
  healthRouter,
);
const store = makeStore({ posts: postRouter });
""",
    "apps/web/package.json": '{"dependencies": {"@trpc/client": "^11.0.0"}}',
    "apps/web/tsconfig.json": '{"compilerOptions": {"paths": {"~/*": ["./src/*"]}}}',
    "apps/web/src/app/api/trpc/[trpc]/route.ts": """import { fetchRequestHandler } from "@trpc/server/adapters/fetch";
import { appRouter } from "../../../../../../../packages/api/src/root";

const handler = (req: Request) =>
  fetchRequestHandler({ endpoint: "/api/trpc", req, router: appRouter });
export { handler as GET, handler as POST };
""",
    "apps/web/src/trpc/react.tsx": """import { createTRPCContext } from "@trpc/tanstack-react-query";
import { createTRPCReact } from "@trpc/react-query";

export const { useTRPC, TRPCProvider } = createTRPCContext();
export const api = createTRPCReact();
""",
    "apps/web/src/app/posts.tsx": """import { useQuery, useMutation } from "@tanstack/react-query";
import { useTRPC, api } from "~/trpc/react";

export function Posts() {
  const trpc = useTRPC();
  const posts = useQuery(trpc.post.all.queryOptions());
  const create = useMutation(trpc.post.create.mutationOptions());
  const one = api.post.byId.useQuery({ id: "1" });
  api.post.admin.purge.useMutation();
  api.ping.useQuery();
  const rows = db.post.all.query();
  return null;
}
""",
}


@unittest.skipUnless(READY, "tree-sitter TypeScript grammar is not installed")
@needs_typescript
class TrpcTest(unittest.TestCase):
    def test_hoisted_server_dependency(self):
        """A workspace package whose manifest lists nothing still imports what
        the workspace root installs, so its routers are still found."""
        files = dict(FILES)
        files["package.json"] = files.pop("packages/api/package.json")
        files["packages/api/package.json"] = '{"name": "api"}'
        with tempfile.TemporaryDirectory() as directory:
            for path, text in files.items():
                (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
                (Path(directory) / path).write_text(text)
            tool = ServiceContractTool(Path(directory))
            asyncio.run(tool.analyze("r", scip_indexes=[]))
        paths = sorted(r.path for r in tool.last_facts[1] if r.framework == "trpc")
        self.assertIn("/api/trpc/post.byId", paths)
        self.assertEqual(len(paths), 5)

    def test_procedures_and_calls(self):
        with tempfile.TemporaryDirectory() as directory:
            for path, text in FILES.items():
                (Path(directory) / path).parent.mkdir(parents=True, exist_ok=True)
                (Path(directory) / path).write_text(text)
            tool = ServiceContractTool(Path(directory))
            output = asyncio.run(tool.analyze("r", scip_indexes=[]))
        routes = tool.last_facts[1]
        self.assertEqual(
            sorted(
                (r.file, r.methods, r.path) for r in routes if r.framework == "trpc"
            ),
            [
                ("packages/api/src/router/health.ts", ("GET",), "/api/trpc/ping"),
                ("packages/api/src/router/post.ts", ("GET",), "/api/trpc/post.all"),
                ("packages/api/src/router/post.ts", ("GET",), "/api/trpc/post.byId"),
                (
                    "packages/api/src/router/post.ts",
                    ("POST",),
                    "/api/trpc/post.admin.purge",
                ),
                ("packages/api/src/router/post.ts", ("POST",), "/api/trpc/post.create"),
            ],
        )
        spans = {r.path: (r.line, r.end_line) for r in routes if r.framework == "trpc"}
        self.assertEqual(spans["/api/trpc/post.byId"], (6, 8))
        handles = {
            r.properties["line"]: r.properties.get("end_line")
            for r in output.relationships
            if r.type == "HANDLES"
            and "trpc-procedure" in r.properties.get("rule_id", "")
        }
        self.assertEqual(handles[6], 8)
        self.assertIsNone(handles[5])
        requests = sorted(
            r.properties["request"]
            for r in output.relationships
            if r.type == "REQUESTS"
            and "trpc-procedure" not in r.properties.get("rule_id", "")
            and "/api/trpc/" in r.properties.get("request", "")
        )
        self.assertEqual(
            requests,
            [
                "GET /api/trpc/ping",
                "GET /api/trpc/post.all",
                "GET /api/trpc/post.byId",
                "POST /api/trpc/post.admin.purge",
                "POST /api/trpc/post.create",
            ],
        )


if __name__ == "__main__":
    unittest.main()
