"""Records-API hooks registered by @WorkspaceQueryHook('object.operation')
(service_contracts.query_hooks)."""

import asyncio
import importlib.util
from pathlib import Path
import tempfile
import unittest

from deepthought.analysis_tools import ServiceContractTool
from typescript_ready import needs_typescript

READY = all(
    importlib.util.find_spec(name) for name in ("tree_sitter", "tree_sitter_typescript")
)

DECORATOR = """export function WorkspaceQueryHook(key: unknown): ClassDecorator {
  return () => undefined;
}
export function WorkspaceEntity(options: unknown): ClassDecorator {
  return () => undefined;
}
export enum WorkspaceQueryHookType {
  PRE_HOOK = 'PRE_HOOK',
  POST_HOOK = 'POST_HOOK',
}
"""

ENTITIES = """import { WorkspaceEntity } from './decorators';

@WorkspaceEntity({ standardId: 'x', nameSingular: 'workflowVersion' })
export class VersionRecord {
  name: string;
}

export class TaskWorkspaceEntity {
  title: string;
}
"""

HOOKS = """import { WorkspaceQueryHook, WorkspaceQueryHookType } from './decorators';

@WorkspaceQueryHook('workflowVersion.destroyOne')
export class VersionDestroyOnePreQueryHook {
  async execute(): Promise<void> {}
}

@WorkspaceQueryHook({
  key: `task.deleteOne`,
  type: WorkspaceQueryHookType.POST_HOOK,
})
export class TaskDeleteOnePostQueryHook {
  async execute(): Promise<void> {}
}

@WorkspaceQueryHook('nothing.createOne')
export class OrphanHook {
  async execute(): Promise<void> {}
}
"""


@needs_typescript
@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
class QueryHookTests(unittest.TestCase):
    def test_hooks_link_to_the_entity_of_their_object(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, text in {
                "server/decorators.ts": DECORATOR,
                "server/entities.ts": ENTITIES,
                "server/hooks.ts": HOOKS,
            }.items():
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text(text, encoding="utf-8")
            output = asyncio.run(ServiceContractTool(root).analyze("r"))
        hooks = sorted(
            (
                r.source_match["qualified_name"].split("::")[-2],
                r.target_match["qualified_name"].split("::")[-2],
                r.properties["operation"],
                r.properties["phase"],
            )
            for r in output.relationships
            if r.type == "HOOKS"
        )
        self.assertEqual(
            hooks,
            [
                (
                    "TaskDeleteOnePostQueryHook.execute",
                    "TaskWorkspaceEntity",
                    "deleteOne",
                    "post",
                ),
                (
                    "VersionDestroyOnePreQueryHook.execute",
                    "VersionRecord",
                    "destroyOne",
                    "pre",
                ),
            ],
        )
        self.assertEqual(
            output.metadata.custom_metrics["query_hooks"],
            {"entity_unknown": 1, "linked": 2, "objects": 2},
        )
        # Each object is a records-API contract its entity class defines.
        self.assertEqual(
            sorted(
                (
                    r.source_match["qualified_name"].split("::")[-2],
                    r.target_match["qualified_name"].split("::")[-1],
                )
                for r in output.relationships
                if r.type == "DEFINES_OBJECT"
            ),
            [("TaskWorkspaceEntity", "task"), ("VersionRecord", "workflowVersion")],
        )


if __name__ == "__main__":
    unittest.main()
