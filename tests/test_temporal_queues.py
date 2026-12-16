"""Temporal task queues in Python and TypeScript: the worker polling a task
queue and the calls putting workflows and activities on it, as scip-python
names the task_queue keyword and scip-typescript the taskQueue property
(service_contracts.temporal_queues)."""

import importlib.util
import unittest

from deepthought.analysis.adapters.frameworks.temporal import queues as temporal_queues
from test_python_jobs import READY, _Index

SOURCE = b"""from temporalio import workflow
from temporalio.client import Client, ScheduleActionStartWorkflow
from temporalio.worker import Worker

QUEUE = "orders"

class Fulfil:
    async def run(self, x):
        await workflow.execute_activity(bill, x, task_queue="billing")
        await workflow.start_child_workflow(Fulfil.run, x)
        return x

async def main(client, queue):
    await client.start_workflow(Fulfil.run, "a", id="1", task_queue=QUEUE)
    ScheduleActionStartWorkflow(Fulfil.run, id="2", task_queue=QUEUE + "-cron")
    Worker(client, task_queue=QUEUE, workflows=[Fulfil])
    Worker(client, task_queue=queue, workflows=[Fulfil])
    other.start(task_queue="not-temporal")
"""

SDK = "scip-python python temporalio 1.37.0 "

SCRIPT = b"""import { Client } from '@temporalio/client';
import { Worker } from '@temporalio/worker';
import { proxyActivities } from '@temporalio/workflow';

const QUEUE = 'orders';

export async function start(client: Client, taskQueue: string) {
  await client.workflow.start(fulfil, { taskQueue: QUEUE, workflowId: '1' });
  const { bill } = proxyActivities({ taskQueue: `${QUEUE}-billing` });
  await Worker.create({ taskQueue: QUEUE, workflowsPath: '' });
  await Worker.create({ taskQueue, workflowsPath: '' });
  const own = { taskQueue: 'not-temporal' };
}
"""

SCRIPT_SDK = "scip-typescript npm @temporalio/{} 1.27.0 lib/`{}.d.ts`/{}#taskQueue."
SCRIPT_READY = READY and importlib.util.find_spec("tree_sitter_typescript")


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
class TemporalQueueTests(unittest.TestCase):
    def test_workers_consume_and_starts_publish_their_task_queue(self):
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        sources = {"app.py": SOURCE}
        tree = make_parser("python", ".py").parse(SOURCE)
        activity = SDK + "`temporalio.workflow._activities`/execute_activity()."
        start = SDK + "`temporalio.client._client`/Client#start_workflow()."
        worker = SDK + "`temporalio.worker._worker`/Worker#__init__()."
        # (file, text, occurrence, offset of the name in the text): symbol.
        references = {
            ("app.py", "task_queue=", 0, 0): activity + "(task_queue)",
            ("app.py", "task_queue=", 1, 0): start + "(task_queue)",
            # An overloaded constructor whose keyword scip-python leaves
            # unnamed: the class the call resolves to names it.
            ("app.py", "ScheduleActionStartWorkflow(", 0, 0): SDK
            + "`temporalio.client`/ScheduleActionStartWorkflow#",
            ("app.py", "task_queue=", 3, 0): worker + "(task_queue)",
            ("app.py", "task_queue=", 4, 0): worker + "(task_queue)",
            ("app.py", "task_queue=", 5, 0): "scip-python python workspace 0 "
            "lib/start().(task_queue)",
        }
        index = _Index(sources, references, {})
        found, unread = temporal_queues.endpoints(
            "app.py", tree, SOURCE, index, "r", ()
        )
        self.assertEqual(
            [(e.role, e.broker, e.destination, e.line) for e in found],
            [
                ("publish", "temporal", "billing", 9),
                ("publish", "temporal", "orders", 14),
                ("publish", "temporal", "orders-cron", 15),
                ("consume", "temporal", "orders", 16),
            ],
        )
        # A queue passed in by the caller is not read.
        self.assertEqual(
            [(u.line, u.role, u.reason) for u in unread],
            [(17, "consume", "destination_not_literal")],
        )

    @unittest.skipUnless(SCRIPT_READY, "tree-sitter grammars are not installed")
    def test_script_options_name_their_task_queue(self):
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        sources = {"start.ts": SCRIPT}
        tree = make_parser("typescript", ".ts").parse(SCRIPT)
        workflow = SCRIPT_SDK.format("client", "workflow-options", "WorkflowOptions")
        activity = SCRIPT_SDK.format("common", "activity-options", "ActivityOptions")
        worker = SCRIPT_SDK.format("worker", "worker-options", "WorkerOptions")
        references = {
            ("start.ts", "{ taskQueue:", 0, 2): workflow,
            ("start.ts", "{ taskQueue:", 1, 2): activity,
            ("start.ts", "{ taskQueue:", 2, 2): worker,
            ("start.ts", "{ taskQueue,", 0, 2): worker,
        }
        index = _Index(sources, references, {})
        found, unread = temporal_queues.endpoints(
            "start.ts", tree, SCRIPT, index, "r", (), "typescript"
        )
        self.assertEqual(
            [(e.role, e.broker, e.destination, e.line) for e in found],
            [
                ("publish", "temporal", "orders", 8),
                ("publish", "temporal", "orders-billing", 9),
                ("consume", "temporal", "orders", 10),
            ],
        )
        # A queue passed in by the caller is not read; a taskQueue the SDK
        # does not declare is no task queue.
        self.assertEqual(
            [(u.line, u.role, u.reason) for u in unread],
            [(11, "consume", "destination_not_literal")],
        )


if __name__ == "__main__":
    unittest.main()
