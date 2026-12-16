"""Job queues of JavaScript and TypeScript (service_contracts.script_jobs):
Bull and BullMQ, directly and through NestJS's modules for them."""

import importlib.util
import unittest

from deepthought.analysis.tools.service_contracts.jobs import script_jobs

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
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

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


# A queue another file makes: a singleton's field, an exported queue, and
# a queue another library's ``add`` is not.
QUEUE_FILE = """import { Queue } from 'bullmq';

export class Emails {
  private static instance: Queue | null = null;

  static getInstance(): Queue | null {
    if (Emails.instance) return Emails.instance;
    Emails.instance = ready() ? new Queue('emails') : null;
    return Emails.instance;
  }
}

export const audits = new Queue(AUDIT);

export function pick(name: string) {
  switch (name) {
    case "audit":
      return audits;
    default:
      return Emails.getInstance();
  }
}
"""

USE_FILE = """import { Emails, audits } from './queue';

export async function send() {
  const q = Emails.getInstance();
  await q?.add('welcome', {});
  await audits.add('entry', {});
  await Emails.getInstance()?.addBulk([]);
  await other.add(1);
  await pick(kind).add('chosen', {});
}
"""

QUEUE_SYMBOL = "scip-typescript npm bullmq 5.7.0 dist/esm/classes/`queue.d.ts`/Queue#"


class _Index:
    """symbols and definition_sites of a few names, by position."""

    def __init__(self, files):
        self.files = files
        self.at_symbols, self.at_sites = {}, {}

    def position(self, file, needle, nth=0, offset=0):
        text = self.files[file]
        index = -1
        for _ in range(nth + 1):
            index = text.index(needle, index + 1)
        index += offset
        line = text.count("\n", 0, index) + 1
        return line, index - (text.rfind("\n", 0, index) + 1)

    def symbol(self, file, needle, symbol, nth=0, offset=0):
        self.at_symbols[(file, *self.position(file, needle, nth, offset))] = [symbol]

    def site(self, file, needle, target, target_needle, nth=0, offset=0, at=0):
        self.at_sites[(file, *self.position(file, needle, nth, offset))] = (
            (target, *self.position(target, target_needle, at)),
        )

    def symbols(self, file, line, column):
        return self.at_symbols.get((file, line, column), [])

    def definition_sites(self, file, line, column):
        return self.at_sites.get((file, line, column), ())


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
class IndexedQueueTests(unittest.TestCase):
    def test_queues_another_file_makes(self):
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        files = {"queue.ts": QUEUE_FILE, "use.ts": USE_FILE}
        index = _Index(files)
        index.symbol("use.ts", "add(", QUEUE_SYMBOL + "add().")
        index.symbol("use.ts", "add(", QUEUE_SYMBOL + "add().", nth=1)
        index.symbol("use.ts", "addBulk(", QUEUE_SYMBOL + "addBulk().")
        index.symbol(
            "use.ts", "add(", "scip-typescript npm other 1.0 `o.d.ts`/O#add().", nth=2
        )
        for nth in (0, 1):
            index.symbol("queue.ts", "Queue(", QUEUE_SYMBOL, nth=nth)
        index.site("use.ts", "q?.add", "use.ts", "q =")
        index.site("use.ts", "getInstance", "queue.ts", "getInstance")
        index.site("use.ts", "getInstance", "queue.ts", "getInstance", nth=1)
        index.site("use.ts", "audits.add", "queue.ts", "audits")
        index.symbol("use.ts", "add(", QUEUE_SYMBOL + "add().", nth=3)
        index.site("use.ts", "pick(", "queue.ts", "pick")
        index.site("queue.ts", "audits;", "queue.ts", "audits")
        index.site("queue.ts", "getInstance();", "queue.ts", "getInstance", offset=0)
        for nth in range(4):
            index.site(
                "queue.ts", "Emails.instance", "queue.ts", "instance", nth=nth, offset=7
            )
        parser = make_parser("typescript", ".ts")
        trees = {
            f: (parser.parse(text.encode()), text.encode()) for f, text in files.items()
        }
        queues = script_jobs.IndexedQueues(
            trees,
            index,
            {f: "typescript" for f in files},
            lambda file: {"AUDIT": "audit"} if file == "queue.ts" else None,
        )
        tree, content = trees["use.ts"]
        found, unread = script_jobs.endpoints(
            tree, content, "r", "use.ts", [], "typescript", None, queues=queues
        )
        self.assertEqual(
            sorted((e.role, e.broker, e.destination, e.line) for e in found),
            [
                ("publish", "bullmq", "audit", 6),
                ("publish", "bullmq", "emails", 5),
                ("publish", "bullmq", "emails", 7),
            ],
        )
        # pick() chooses the queue by its argument: not read.
        self.assertIn((9, "publish"), [(u.line, u.role) for u in unread])
