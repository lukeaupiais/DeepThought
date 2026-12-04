"""Job queues of JavaScript and TypeScript (service_contracts.script_jobs):
Bull and BullMQ, directly and through NestJS's modules for them."""

import importlib.util
import unittest

from deepthought.service_contracts import script_jobs

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_typescript"
)

BULLMQ = b"""import { Queue, Worker } from 'bullmq';

const QUEUE = 'emails';
const emails = new Queue(QUEUE, { connection });

export async function send(to: string) {
  await emails.add('welcome', { to });
  await emails.addBulk([{ name: 'a', data: {} }]);
}

new Worker(QUEUE, async (job) => deliver(job.data));
new Worker(queueName(), async () => {});
"""

BULL = b"""const Queue = require('bull');

class Thumbnails {
  constructor() {
    this.queue = new Queue('thumbnails');
  }
  request(id) {
    return this.queue.add({ id });
  }
  start() {
    this.queue.process(4, resize);
  }
}
"""

NEST = b"""import { InjectQueue, Processor, WorkerHost } from '@nestjs/bullmq';
import { Queue } from 'bullmq';
import { Injectable } from '@nestjs/common';

@Injectable()
export class ReportService {
  constructor(@InjectQueue('reports') private readonly reports: Queue) {}

  schedule(day: string) {
    return this.reports.add('daily', { day });
  }
}

@Processor({ name: 'reports' })
export class ReportProcessor extends WorkerHost {
  async process(job) {}
}

@Processor('audit')
export class AuditProcessor extends WorkerHost {}
"""

OTHER = b"""import { Queue } from './my-queue';

const q = new Queue('not-bull');
q.add('x');
"""


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
class ScriptJobTests(unittest.TestCase):
    def endpoints(self, content, language="typescript", suffix=".ts"):
        from deepthought.syntax import make_parser

        tree = make_parser(language, suffix).parse(content)
        found, unread = script_jobs.endpoints(
            tree, content, "r", "f" + suffix, [], language, None
        )
        return [(e.role, e.broker, e.destination, e.line) for e in found], [
            (u.role, u.reason) for u in unread
        ]

    def test_bullmq(self):
        found, unread = self.endpoints(BULLMQ)
        self.assertEqual(
            found,
            [
                ("publish", "bullmq", "emails", 7),
                ("publish", "bullmq", "emails", 8),
                ("consume", "bullmq", "emails", 11),
            ],
        )
        self.assertEqual(unread, [("consume", "destination_not_literal")])

    def test_bull(self):
        found, unread = self.endpoints(BULL, "javascript", ".js")
        self.assertEqual(
            found,
            [
                ("publish", "bull", "thumbnails", 8),
                ("consume", "bull", "thumbnails", 11),
            ],
        )
        self.assertEqual(unread, [])

    def test_nest(self):
        found, unread = self.endpoints(NEST)
        self.assertEqual(
            found,
            [
                ("publish", "bullmq", "reports", 10),
                ("consume", "bullmq", "reports", 15),
                ("consume", "bullmq", "audit", 20),
            ],
        )
        self.assertEqual(unread, [])

    def test_a_queue_of_another_library_is_not_read(self):
        self.assertEqual(self.endpoints(OTHER), ([], []))


if __name__ == "__main__":
    unittest.main()
