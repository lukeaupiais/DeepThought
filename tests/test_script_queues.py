"""pg-boss, graphile-worker and Agenda jobs in TypeScript, as scip-typescript
resolves their calls and option properties to the libraries' declarations."""

import importlib.util
import unittest

from deepthought.analysis.tools.service_contracts.jobs import script_queues
from test_python_jobs import READY, _Index

SOURCE = b"""import { boss } from './boss';
import { run, quickAddJob } from 'graphile-worker';
import { agenda } from './agenda';
const QUEUE = 'email-send';
export async function go(name: string) {
  await boss.send(QUEUE, {});
  await boss.work(QUEUE, async () => {});
  await boss.insert([{ name: 'bulk' }]);
  await boss.send(name, {});
  await run({ taskList: { hello, ['follow' + 'up']: async () => {} } });
  await quickAddJob({}, 'hello', {});
  agenda.define('report', async () => {});
  await agenda.every('1 hour', ['report', 'cleanup']);
  await other.send('not-a-queue');
  await boss.work<Job>('typed', async () => {});
  await boss.insert('bulk-v10', []);
}
"""
BOSS = "scip-typescript npm pg-boss 10.1.5 `types.d.ts`/PgBoss"
WORKER = "scip-typescript npm graphile-worker 0.16.6 dist/"
AGENDA = "scip-typescript npm agenda 5.0.0 dist/agenda/`index.d.ts`/Agenda#"
SCRIPT_READY = READY and importlib.util.find_spec("tree_sitter_typescript")


class ScriptQueueTests(unittest.TestCase):
    @unittest.skipUnless(SCRIPT_READY, "tree-sitter grammars are not installed")
    def test_library_calls_and_properties_name_their_jobs(self):
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        tree = make_parser("typescript", ".ts").parse(SOURCE)
        references = {
            ("q.ts", "send(", 0, 0): BOSS + "#send().",
            ("q.ts", "work(", 0, 0): BOSS + "#work().",
            ("q.ts", "insert(", 0, 0): BOSS + "#insert().",
            ("q.ts", "name: 'bulk'", 0, 0): BOSS + "/JobInsert#name.",
            ("q.ts", "send(", 1, 0): BOSS + "#send().",
            ("q.ts", "taskList", 0, 0): WORKER
            + "`interfaces.d.ts`/RunnerOptions#taskList.",
            ("q.ts", "quickAddJob(", 0, 0): WORKER
            + "`workerUtils.d.ts`/quickAddJob().",
            ("q.ts", "define(", 0, 0): AGENDA + "define.",
            ("q.ts", "every(", 0, 0): AGENDA + "every.",
            # A method of a type the library does not use for jobs.
            ("q.ts", "send(", 2, 0): BOSS + "/SendOptions#send.",
            ("q.ts", "work<", 0, 0): BOSS + "#work().",
            ("q.ts", "insert(", 1, 0): BOSS + "#insert().",
        }
        index = _Index({"q.ts": SOURCE}, references, {})
        found, unread = script_queues.endpoints(
            "q.ts", tree, SOURCE, index, "r", (), "typescript", None
        )
        self.assertEqual(
            sorted((e.role, e.broker, e.destination, e.line) for e in found),
            [
                ("consume", "agenda", "report", 12),
                ("consume", "graphile-worker", "followup", 10),
                ("consume", "graphile-worker", "hello", 10),
                ("consume", "pg-boss", "email-send", 7),
                ("consume", "pg-boss", "typed", 15),
                ("publish", "agenda", "cleanup", 13),
                ("publish", "agenda", "report", 13),
                ("publish", "graphile-worker", "hello", 11),
                ("publish", "pg-boss", "bulk", 8),
                ("publish", "pg-boss", "bulk-v10", 16),
                ("publish", "pg-boss", "email-send", 6),
            ],
        )
        # A queue name passed in by the caller is not read.
        self.assertEqual(
            [(u.line, u.role, u.reason) for u in unread],
            [(9, "publish", "destination_not_literal")],
        )


INNGEST = b"""import { inngest } from './client';
export const welcome = inngest.createFunction(
  { id: 'welcome' },
  { event: 'user/created' },
  async ({ event, step: tools }) => {
    await tools.sendEvent('fan-out', [{ name: 'mail/send' }]);
    await tools.waitForEvent('wait', { event: 'user/verified' });
  }
);
export const other = inngest.createFunction(
  { id: 'other', triggers: [{ event: 'mail/send' }, { cron: '0 * * * *' }] },
  async () => {}
);
export async function signup(payload) {
  await inngest.send({ name: 'user/created' });
  await inngest.send(payload);
}
"""
CLIENT = "scip-typescript npm inngest 3.27.0 components/`Inngest.d.ts`/Inngest#"


class InngestTests(unittest.TestCase):
    @unittest.skipUnless(SCRIPT_READY, "tree-sitter grammars are not installed")
    def test_functions_consume_their_events_and_sends_publish_them(self):
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        tree = make_parser("typescript", ".ts").parse(INNGEST)
        references = {
            ("f.ts", "createFunction", 0, 0): CLIENT + "createFunction.",
            ("f.ts", "createFunction", 1, 0): CLIENT + "createFunction.",
            ("f.ts", "step:", 0, 0): "scip-typescript npm inngest 3.27.0 "
            "`types.d.ts`/BaseContext#typeLiteral5:step.",
            ("f.ts", "send(", 0, 0): CLIENT + "send().",
            ("f.ts", "send(", 1, 0): CLIENT + "send().",
        }
        index = _Index({"f.ts": INNGEST}, references, {})
        found, unread = script_queues.endpoints(
            "f.ts", tree, INNGEST, index, "r", (), "typescript", None
        )
        self.assertEqual(
            sorted((e.role, e.destination, e.line) for e in found),
            [
                ("consume", "mail/send", 10),
                ("consume", "user/created", 2),
                ("consume", "user/verified", 7),
                ("publish", "mail/send", 6),
                ("publish", "user/created", 15),
            ],
        )
        self.assertEqual({e.broker for e in found}, {"inngest"})
        # A payload passed in by the caller is not read.
        self.assertEqual(
            [(u.line, u.role, u.reason) for u in unread],
            [(16, "publish", "destination_not_literal")],
        )


GRAPHILE = b"""import path from 'path';
import { run } from 'graphile-worker';
export async function main(client, name) {
  await client.query(`select graphile_worker.add_job('send_email', '{}')`);
  await client.query('select graphile_worker.add_job($1, $2)', ['digest', {}]);
  await client.query('select graphile_worker.add_job(?, ?)', [name, {}]);
}
"""


class GraphileSqlTests(unittest.TestCase):
    @unittest.skipUnless(SCRIPT_READY, "tree-sitter grammars are not installed")
    def test_sql_add_job_names_its_task(self):
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        tree = make_parser("typescript", ".ts").parse(GRAPHILE)
        index = _Index({"worker.ts": GRAPHILE}, {}, {})
        found, unread = script_queues.endpoints(
            "worker.ts", tree, GRAPHILE, index, "r", (), "typescript", None
        )
        self.assertEqual(
            sorted((e.role, e.broker, e.destination, e.line) for e in found),
            [
                ("publish", "graphile-worker", "digest", 5),
                ("publish", "graphile-worker", "send_email", 4),
            ],
        )
        # A name bound from the caller's parameter is not read.
        self.assertEqual(
            [(u.line, u.role, u.reason) for u in unread],
            [(6, "publish", "destination_not_literal")],
        )


EVENTS = b"""import { EventEmitter2, OnEvent } from '@nestjs/event-emitter';
export class Orders {
  constructor(private readonly events: EventEmitter2) {}
  create() {
    this.events.emit('order.created', {});
    this.events.emit(['order', 'paid'], {});
  }
}
export class Mailer {
  @OnEvent('order.created')
  onCreated() {}
  @OnEvent('order.*')
  onAny() {}
}
"""
EE2 = "scip-typescript npm eventemitter2 6.4.9 `eventemitter2.d.ts`/EventEmitter2#"
ON_EVENT = (
    "scip-typescript npm @nestjs/event-emitter 2.1.1 "
    "dist/decorators/`on-event.decorator.d.ts`/OnEvent."
)


class EventEmitterTests(unittest.TestCase):
    @unittest.skipUnless(SCRIPT_READY, "tree-sitter grammars are not installed")
    def test_emits_and_listeners_name_their_events(self):
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        tree = make_parser("typescript", ".ts").parse(EVENTS)
        references = {
            ("e.ts", "emit(", 0, 0): EE2 + "emit().",
            ("e.ts", "emit(", 1, 0): EE2 + "emit().",
            ("e.ts", "OnEvent('", 0, 0): ON_EVENT,
            ("e.ts", "OnEvent('", 1, 0): ON_EVENT,
        }
        index = _Index({"e.ts": EVENTS}, references, {})
        found, unread = script_queues.endpoints(
            "e.ts", tree, EVENTS, index, "r", (), "typescript", None
        )
        self.assertEqual(
            sorted((e.role, e.broker, e.destination, e.line) for e in found),
            [
                ("consume", "eventemitter2", "order.created", 10),
                ("publish", "eventemitter2", "order.created", 5),
            ],
        )
        # A namespaced array and a wildcard listener are not read.
        self.assertEqual(
            sorted((u.line, u.role, u.reason) for u in unread),
            [
                (6, "publish", "destination_not_literal"),
                (12, "consume", "topic_pattern"),
            ],
        )


SOCKETS = b"""import { Server } from 'socket.io';
import { io as connect } from 'socket.io-client';
const io = new Server();
io.on('connection', (socket) => {
  socket.on('chat.send', () => {});
  io.to('room').emit('chat.message', {});
  socket.on('disconnect', () => {});
});
const client = connect();
client.emit('chat.send', 'hi');
client.on('chat.message', () => {});
client.on('connect', () => {});
"""
SIO_SERVER = "scip-typescript npm socket.io 4.8.1 dist/"
SIO_CLIENT = "scip-typescript npm socket.io-client 4.8.1 build/esm/"
SIO_EMITTER = "scip-typescript npm @socket.io/component-emitter 3.1.2 lib/esm/"


class SocketIoTests(unittest.TestCase):
    @unittest.skipUnless(SCRIPT_READY, "tree-sitter grammars are not installed")
    def test_emits_meet_listeners_across_server_and_client(self):
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        tree = make_parser("typescript", ".ts").parse(SOCKETS)
        on = SIO_SERVER + "`typed-events.d.ts`/StrictEventEmitter#on()."
        references = {
            ("s.ts", "on('connection'", 0, 0): on,
            ("s.ts", "on('chat.send'", 0, 0): on,
            ("s.ts", "emit('chat.message'", 0, 0): SIO_SERVER
            + "`broadcast-operator.d.ts`/BroadcastOperator#emit().",
            ("s.ts", "on('disconnect'", 0, 0): on,
            ("s.ts", "emit('chat.send'", 0, 0): SIO_CLIENT
            + "`socket.d.ts`/Socket#emit().",
            ("s.ts", "on('chat.message'", 0, 0): SIO_EMITTER
            + "`index.d.ts`/Emitter#on().",
            ("s.ts", "on('connect'", 0, 0): SIO_EMITTER + "`index.d.ts`/Emitter#on().",
        }
        index = _Index({"s.ts": SOCKETS}, references, {})
        found, unread = script_queues.endpoints(
            "s.ts", tree, SOCKETS, index, "r", (), "typescript", None
        )
        self.assertEqual(
            sorted((e.role, e.broker, e.destination, e.line) for e in found),
            [
                ("consume", "socket.io", "chat.message", 11),
                ("consume", "socket.io", "chat.send", 5),
                ("publish", "socket.io", "chat.message", 6),
                ("publish", "socket.io", "chat.send", 10),
            ],
        )
        # Socket.IO's own lifecycle events are not messages.
        self.assertEqual(unread, [])


CHOSEN = b"""import { io as connect } from 'socket.io-client';
const client = connect();
client.emit(joining ? 'room.join' : 'room.leave', 'hi');
"""


class AlternativeNameTests(unittest.TestCase):
    @unittest.skipUnless(SCRIPT_READY, "tree-sitter grammars are not installed")
    def test_an_event_named_by_a_conditional_is_each_branch(self):
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        tree = make_parser("typescript", ".ts").parse(CHOSEN)
        references = {
            ("c.ts", "emit(", 0, 0): SIO_CLIENT + "`socket.d.ts`/Socket#emit().",
        }
        index = _Index({"c.ts": CHOSEN}, references, {})
        found, unread = script_queues.endpoints(
            "c.ts", tree, CHOSEN, index, "r", (), "typescript", None
        )
        self.assertEqual(
            sorted((e.role, e.destination, e.line) for e in found),
            [("publish", "room.join", 3), ("publish", "room.leave", 3)],
        )
        self.assertEqual(unread, [])


if __name__ == "__main__":
    unittest.main()


HELD_HANDLER = b"""module.exports.handler = (socket) => {
  socket.on('thing.add', () => {});
  notify(socket);
};
function notify(s) {
  s.emit('thing.added', {});
}
"""
HELD_SERVER = b"""const { Server } = require('socket.io');
const { handler } = require('./handler');
const io = new Server();
io.on('connection', (socket) => {
  handler(socket);
});
"""
HELD_CLIENT = b"""const { io } = require('socket.io-client');
let socket = null;
function connect() {
  socket = io('http://localhost');
}
function getSocket() {
  return socket;
}
getSocket().emit('thing.add', {});
other.emit('not.socket', {});
"""


class _Sites(_Index):
    """``_Index`` that also gives definition sites, by token."""

    def __init__(self, sources, references, definitions, sites):
        super().__init__(sources, references, definitions)
        self.sites = {}
        for (file, token, nth, offset), (to, target, tnth, toff) in sites.items():
            line, column = self._position(sources[file], token, nth)
            defined, at = self._position(sources[to], target, tnth)
            self.sites[(file, line, column + offset)] = ((to, defined, at + toff),)

    def definition_sites(self, file, line, column):
        return self.sites.get((file, line, column), ())

    def references_to(self, sites):
        return []


class HeldReceiverTests(unittest.TestCase):
    @unittest.skipUnless(SCRIPT_READY, "tree-sitter grammars are not installed")
    def test_untyped_receivers_take_the_library_of_what_they_hold(self):
        # The socket a connection callback is given reaches the handler of
        # another module only through a CommonJS export (a call edge of the
        # points-to call graph), and from there a helper the index resolves;
        # the client's socket comes back from a getter.
        from deepthought.analysis.adapters.languages.typescript.callgraph import (
            PointsToCall,
        )
        from deepthought.analysis.tools.service_contracts.values.value_origins import (
            ValueOrigins,
        )
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        sources = {
            "handler.js": HELD_HANDLER,
            "server.js": HELD_SERVER,
            "client.js": HELD_CLIENT,
        }
        trees = {
            f: (make_parser("javascript", ".js").parse(c), c)
            for f, c in sources.items()
        }
        references = {
            ("server.js", "on('connection'", 0, 0): SIO_SERVER
            + "`typed-events.d.ts`/StrictEventEmitter#on().",
            ("server.js", "Server()", 0, 0): SIO_SERVER + "`index.d.ts`/Server#",
            ("client.js", "io('http", 0, 0): SIO_CLIENT + "`index.d.ts`/lookup().",
        }
        sites = {
            ("handler.js", "socket.on", 0, 0): ("handler.js", "socket", 0, 0),
            ("handler.js", "notify(socket", 0, 7): ("handler.js", "socket", 0, 0),
            ("handler.js", "notify(socket", 0, 0): ("handler.js", "notify(s)", 0, 0),
            ("handler.js", "s.emit", 0, 0): ("handler.js", "s)", 0, 0),
            ("server.js", "handler(socket", 0, 8): ("server.js", "socket", 1, 0),
            ("client.js", "getSocket().emit", 0, 0): ("client.js", "getSocket()", 0, 0),
            ("client.js", "return socket", 0, 7): ("client.js", "let socket", 0, 4),
            ("client.js", "socket = io", 0, 0): ("client.js", "let socket", 0, 4),
        }
        index = _Sites(sources, references, {}, sites)
        # notify(socket) is a call the index resolves by name.
        notify = HELD_HANDLER.index(b"notify(s)")
        index.references_to = lambda wanted: (
            [("handler.js", 3, 2, wanted[0])]
            if wanted == [("handler.js", 5, notify - HELD_HANDLER.index(b"function"))]
            else []
        )
        origins = ValueOrigins(trees, index)
        call = HELD_SERVER.index(b"handler(socket)")
        line = HELD_SERVER.count(b"\n", 0, call) + 1
        column = call - (HELD_SERVER.rfind(b"\n", 0, call) + 1)
        origins.add_calls(
            [
                PointsToCall(
                    "server.js",
                    line,
                    column,
                    line,
                    column + len("handler(socket)"),
                    "handler.js",
                    1,
                    25,
                    4,
                    1,
                )
            ]
        )
        found = []
        for file in sources:
            found += [
                (file, e.role, e.destination)
                for e in script_queues.endpoints(
                    file,
                    trees[file][0],
                    sources[file],
                    index,
                    "r",
                    (),
                    "javascript",
                    None,
                    origins=origins,
                )[0]
            ]
        self.assertEqual(
            sorted(found),
            [
                ("client.js", "publish", "thing.add"),
                ("handler.js", "consume", "thing.add"),
                ("handler.js", "publish", "thing.added"),
            ],
        )
