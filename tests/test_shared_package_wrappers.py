"""Broker helpers of a workspace package run from source
(``"exports": {".": "./src/index.ts"}``, no build, nothing installed) and
re-exported from its index: the services that call them give the topics,
through a wrapper of the wrapper, and a topics list the helper is
passed."""

import asyncio
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool
from deepthought.analysis.adapters.languages.typescript.dependencies import (
    unbuilt_entries,
)
from deepthought.analysis.tools.service_contracts.values.script_constants import (
    _declared_by,
)
from typescript_ready import needs_typescript

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_typescript"
)

PRODUCER = """
import { Kafka } from 'kafkajs';

const producer = new Kafka({ brokers: [] }).producer();

export async function publishJson(topic: string, payload: object) {
  return producer.send({ topic, messages: [{ value: JSON.stringify(payload) }] });
}

export async function publishSafe(topic: string, payload: object) {
  try {
    await publishJson(topic, payload);
  } catch (error) {}
}
"""

CONSUMER = """
import { Kafka } from 'kafkajs';

const consumer = new Kafka({ brokers: [] }).consumer({ groupId: 'g' });

export async function runConsumer(topics: string[]) {
  await consumer.subscribe({ topics, fromBeginning: false });
}
"""

FILES = {
    "package.json": json.dumps(
        {"name": "platform", "private": True, "workspaces": ["apps/*", "packages/*"]}
    ),
    "packages/shared/package.json": json.dumps(
        {"name": "shared", "version": "1.0.0", "exports": {".": "./src/index.ts"}}
    ),
    "packages/shared/src/index.ts": (
        "export { publishJson, publishSafe as publish } from './kafka/producer';\n"
        "export * from './kafka/consumer';\n"
        "export { TOPICS } from './kafka/topics';\n"
    ),
    "packages/shared/src/kafka/producer.ts": PRODUCER,
    "packages/shared/src/kafka/consumer.ts": CONSUMER,
    "packages/shared/src/kafka/topics.ts": (
        "export const TOPICS = { TASKS: 'task.events', MEDIA: 'media.events' } as const;\n"
    ),
    "apps/tasks/package.json": json.dumps(
        {"name": "tasks", "dependencies": {"shared": "^1.0.0"}}
    ),
    "apps/tasks/src/kafka.ts": (
        "import { publish, TOPICS } from 'shared';\n"
        "export async function created() {\n"
        "  await publish(TOPICS.TASKS, {});\n"
        "}\n"
    ),
    "apps/workflow/package.json": json.dumps(
        {"name": "workflow", "dependencies": {"shared": "^1.0.0"}}
    ),
    "apps/workflow/src/start.ts": (
        "import { runConsumer, TOPICS } from 'shared';\n"
        "export async function start() {\n"
        "  await runConsumer([TOPICS.TASKS, TOPICS.MEDIA]);\n"
        "}\n"
    ),
}


def write(root):
    for name, text in FILES.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


class ReexportTests(unittest.TestCase):
    def test_an_import_reaches_the_declaring_module_through_reexports(self):
        reexports = {
            "index.ts": ({"publish": ("producer.ts", "publishSafe")}, ["consumer.ts"]),
        }
        self.assertEqual(
            _declared_by(reexports, "index.ts", "publish"),
            [("index.ts", "publish"), ("producer.ts", "publishSafe")],
        )
        self.assertEqual(
            _declared_by(reexports, "index.ts", "runConsumer"),
            [("index.ts", "runConsumer"), ("consumer.ts", "runConsumer")],
        )

    def test_a_package_run_from_source_names_its_source(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write(root)
            found = unbuilt_entries(root, built_too=True)
            self.assertEqual(
                found["shared"],
                str((root / "packages/shared/src/index.ts").resolve()),
            )
            # Only resolution asks for it: nothing to stub for a source entry.
            self.assertNotIn("shared", unbuilt_entries(root))


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
@needs_typescript
class SharedPackageWrapperTests(unittest.TestCase):
    def test_topics_come_from_the_services_that_call_the_helpers(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write(root)
            output = asyncio.run(ServiceContractTool(root).analyze("r"))
        found = sorted(
            (
                r.type,
                r.target_match["qualified_name"].split("::")[-1],
                tuple(r.properties.get("argument_from", ())),
            )
            for r in output.relationships
            if r.type in ("PUBLISHES", "CONSUMES")
        )
        self.assertEqual(
            found,
            [
                ("CONSUMES", "media.events", ("apps/workflow/src/start.ts:3",)),
                ("CONSUMES", "task.events", ("apps/workflow/src/start.ts:3",)),
                ("PUBLISHES", "task.events", ("apps/tasks/src/kafka.ts:3",)),
            ],
        )


if __name__ == "__main__":
    unittest.main()
