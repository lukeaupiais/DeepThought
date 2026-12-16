import unittest

from deepthought.analysis.engine.post_processing import wire_values as W

_GO_MODEL = b"""package model

type EventType string

const (
\tEventPosted  EventType = "posted"
\tEventUpdated EventType = "channel_updated"
\tKindNote = "note"
)

type Event struct {
\tEvent EventType `json:"event"`
\tKind  string    `json:"kind,omitempty"`
\tBody  string    `json:"body"`
}

func NewEvent(event EventType) *Event { return &Event{Event: event} }

func Note() *Event { return &Event{Kind: KindNote, Body: "x"} }
"""

_GO_APP = b"""package app

import "example.com/m/model"

func Publish() {
\tsend(model.NewEvent(model.EventUpdated))
\tsend(model.NewEvent(model.EventPosted))
}
"""

_TS_EVENTS = b"""export enum Events {
    Posted = 'posted',
    ChannelUpdated = 'channel_updated',
    Typing = 'typing',
}
"""

_TS_CLIENT = b"""import {Events} from './events';

export function handleEvent(msg) {
    switch (msg.event) {
    case Events.Posted:
        handlePosted(msg);
        break;
    case Events.ChannelUpdated:
        handleChannelUpdated(msg);
        break;
    }
}

export function onlyTyping(msg) {
    if (msg.event === Events.Typing) {
        show(msg);
    }
}

export function isNote(item) {
    return item.kind === 'note';
}
"""

_PY_SERVER = b"""KIND_NOTE = "note"

def note():
    return {"kind": KIND_NOTE, "body": "x"}
"""


class ReadTest(unittest.TestCase):
    def test_go_facts(self):
        facts = W.read_go(_GO_MODEL)
        self.assertIn(("EventPosted", "EventType", "posted"), facts["consts"])
        self.assertIn(("Event", "Event", "EventType", "event"), facts["fields"])
        self.assertIn(("Event", "Kind", "string", "kind"), facts["fields"])
        literals = {(t, f, d, p) for _l, t, f, d, p, _fl in facts["literals"]}
        self.assertIn(("Event", "Event", ("name", "event"), 0), literals)
        self.assertIn(("Event", "Kind", ("name", "KindNote"), None), literals)

    def test_script_facts(self):
        facts = W.read_script(_TS_CLIENT, "typescript", ".ts")
        consumers = {(k, d) for _l, k, d, _b in facts["consumers"]}
        self.assertIn(("event", ("member", "Events", "Posted")), consumers)
        self.assertIn(("event", ("member", "Events", "Typing")), consumers)
        self.assertIn(("kind", ("str", "note")), consumers)
        case = next(
            b
            for _l, k, d, b in facts["consumers"]
            if d == ("member", "Events", "Posted")
        )
        self.assertEqual(case[2], "msg")
        members = W.read_script(_TS_EVENTS, "typescript", ".ts")["members"]
        self.assertIn(("Events", "ChannelUpdated", "channel_updated"), members)

    def test_python_facts(self):
        facts = W.read_python(_PY_SERVER)
        self.assertIn(("KIND_NOTE", "note"), facts["names"])
        self.assertEqual(
            [(k, d) for _l, k, d in facts["producers"]][0],
            ("kind", ("name", "KIND_NOTE")),
        )


class GoTestedReferenceTest(unittest.TestCase):
    def test_branch_bodies(self):
        facts = W.read_script(
            b"function h(msg) {\n"
            b"  switch (msg.event) {\n"
            b"  case 'a':\n"
            b"  case 'b':\n"
            b"    onAB(msg);\n"
            b"    break;\n"
            b"  }\n"
            b"  if (msg.event !== 'c') { notC(msg); }\n"
            b"  if (msg.event === 'd' || x) { dx(msg); }\n"
            b"  if (msg.event === 'e' && y) { ey(msg); }\n"
            b"}\n",
            "typescript",
        )
        bodies = {d[1]: b for _l, _k, d, b in facts["consumers"]}
        # 'a' falls through to the statements of 'b'.
        self.assertEqual(bodies["a"], (3, 6, "msg"))
        self.assertEqual(bodies["b"], (4, 6, "msg"))
        self.assertIsNone(bodies["c"])
        self.assertIsNone(bodies["d"])
        self.assertEqual(bodies["e"], (10, 10, "msg"))
        python = W.read_python(
            b"def h(msg):\n"
            b"    if msg['event'] != 'a':\n"
            b"        x(msg)\n"
            b"    if not msg['event'] == 'b':\n"
            b"        y(msg)\n"
            b"    if msg['event'] == 'c':\n"
            b"        z(msg)\n"
        )
        bodies = {d[1]: b for _l, _k, d, b in python["consumers"]}
        self.assertEqual(bodies, {"a": None, "b": None, "c": (7, 7, "msg")})

    def test_a_constant_only_compared_is_not_produced(self):
        source = (
            b"package app\n\n"
            b'import "example.com/m/model"\n\n'
            b"func Is(e *model.Event) bool {\n"
            b"\tswitch e.Kind {\n"
            b"\tcase model.EventPosted:\n"
            b"\t\treturn true\n"
            b"\t}\n"
            b"\treturn e.Event == model.EventUpdated\n"
            b"}\n"
        )
        refs = [d for _l, d in W.read_go(source)["refs"]]
        self.assertNotIn(("member", "model", "EventPosted"), refs)
        self.assertNotIn(("member", "model", "EventUpdated"), refs)


class LinkTest(unittest.TestCase):
    def _files(self, extra=()):
        files = {
            "server/model/event.go": ("go", W.read_go(_GO_MODEL)),
            "server/app/publish.go": ("go", W.read_go(_GO_APP)),
            "web/events.ts": (
                "typescript",
                W.read_script(_TS_EVENTS, "typescript", ".ts"),
            ),
            "web/client.ts": (
                "typescript",
                W.read_script(_TS_CLIENT, "typescript", ".ts"),
            ),
        }
        files.update(extra)
        return files

    def test_typed_constants_reach_the_client_handler(self):
        consumed, produced = W.link(self._files())
        linked = W.agree(consumed, produced, lambda path, line: path)
        self.assertIn(("event", "channel_updated"), linked)
        self.assertIn(("event", "posted"), linked)
        published = {p for p, _l in linked[("event", "channel_updated")]["publish"]}
        self.assertIn("server/app/publish.go", published)
        # A text no other language produces is not linked.
        self.assertNotIn(("event", "typing"), linked)

    def test_a_lone_test_of_a_produced_text_is_linked(self):
        consumed, produced = W.link(self._files())
        linked = W.agree(consumed, produced, lambda path, line: (path, line > 20))
        self.assertIn(("kind", "note"), linked)

    def test_a_function_testing_mostly_unproduced_texts_is_not_linked(self):
        # onlyTyping tests one text, nothing produces it; handleEvent tests two
        # that are produced: only those link.
        consumed, produced = W.link(self._files())
        linked = W.agree(consumed, produced, lambda path, line: path)
        consumers = {p for v in linked.values() for p, _l in v["consume"]}
        self.assertEqual(consumers, {"web/client.ts"})

    def test_same_language_values_do_not_link(self):
        client = b"export const msg = {kind: 'note'};\n"
        files = {
            "web/a.ts": ("typescript", W.read_script(client, "typescript", ".ts")),
            "web/client.ts": (
                "typescript",
                W.read_script(_TS_CLIENT, "typescript", ".ts"),
            ),
        }
        consumed, produced = W.link(files)
        self.assertEqual(W.agree(consumed, produced, lambda p, ln: p), {})

    def test_python_producer_links_to_script_consumer(self):
        files = {
            "api/notes.py": ("python", W.read_python(_PY_SERVER)),
            "web/client.ts": (
                "typescript",
                W.read_script(_TS_CLIENT, "typescript", ".ts"),
            ),
        }
        consumed, produced = W.link(files)
        linked = W.agree(consumed, produced, lambda p, ln: (p, ln))
        self.assertEqual(linked[("kind", "note")]["publish"], {("api/notes.py", 4)})

    def test_go_parameters_follow_their_calls(self):
        def calls_into(path, function_line, index):
            self.assertEqual((path, index), ("server/model/event.go", 0))
            return [("server/app/publish.go", 6, ("member", "model", "EventUpdated"))]

        consumed, produced = W.link(self._files(), calls_into)
        self.assertIn(
            ("server/app/publish.go", 6, "go"), produced[("event", "channel_updated")]
        )

    def test_test_files_are_not_read(self):
        self.assertIsNone(W.read_file("web/client.test.ts", _TS_CLIENT))
        self.assertIsNone(W.read_file("server/app/publish_test.go", _GO_APP))


if __name__ == "__main__":
    unittest.main()


_DB_GO = (
    "package model\n\n"
    'type Event struct {\n\tEvent string `json:"event"`\n}\n\n'
    "func Posted() *Event {\n"
    '\treturn &Event{Event: "posted"}\n'
    "}\n\n"
    "func Updated() *Event {\n"
    '\treturn &Event{Event: "updated"}\n'
    "}\n"
)
_DB_TS = (
    "export function handle(msg) {\n"
    "    switch (msg.event) {\n"
    "    case 'posted':\n"
    "        onPosted(msg);\n"
    "        break;\n"
    "    case 'updated':\n"
    "        refresh();\n"
    "        log();\n"
    "        break;\n"
    "    }\n"
    "}\n"
)

_DB_SETUP = """
CREATE (:AnalysisSnapshot {repo_url: $repo, snapshot_id: 's1'})
CREATE (:File {repo_url: $repo, snapshot_id: 's1', path: 'server/event.go', language: 'go',
               file_sha256: $go})
CREATE (:File {repo_url: $repo, snapshot_id: 's1', path: 'web/socket.ts', language: 'typescript',
               file_sha256: $ts})
CREATE (:Symbol:Function {repo_url: $repo, snapshot_id: 's1', qualified_name: 'Posted',
        file_path: 'server/event.go', start_line: 7, end_line: 9})
CREATE (:Symbol:Function {repo_url: $repo, snapshot_id: 's1', qualified_name: 'Updated',
        file_path: 'server/event.go', start_line: 11, end_line: 13})
CREATE (h:Symbol:Function {repo_url: $repo, snapshot_id: 's1', qualified_name: 'handle',
        file_path: 'web/socket.ts', start_line: 1, end_line: 11})
CREATE (p:Symbol:Function {repo_url: $repo, snapshot_id: 's1', qualified_name: 'onPosted',
        file_path: 'web/other.ts', start_line: 1, end_line: 3})
CREATE (r:Symbol:Function {repo_url: $repo, snapshot_id: 's1', qualified_name: 'refresh',
        file_path: 'web/other.ts', start_line: 5, end_line: 7})
CREATE (h)-[:CALLS {line: 4}]->(p)
CREATE (l:Symbol:Function {repo_url: $repo, snapshot_id: 's1', qualified_name: 'log',
        file_path: 'web/other.ts', start_line: 9, end_line: 11})
CREATE (h)-[:CALLS {line: 7}]->(r)
CREATE (h)-[:CALLS {line: 8}]->(l)
CREATE (r)-[:CALLS {line: 6, file_path: 'web/other.ts'}]->(l)
"""

_DB_LINKS = """
MATCH (s {repo_url: $repo})-[r:PUBLISHES|CONSUMES]->(d:MessageDestination)
RETURN d.destination AS destination, type(r) AS kind, s.qualified_name AS source
ORDER BY destination, kind, source
"""


class AddWireValuesTest(unittest.TestCase):
    @unittest.skipUnless(
        __import__("os").environ.get("DEEPTHOUGHT_NEO4J_URI"),
        "Set DEEPTHOUGHT_NEO4J_URI",
    )
    def test_links_are_written_to_the_stored_snapshot(self):
        import asyncio
        import os
        import tempfile
        from hashlib import sha256
        from pathlib import Path
        from uuid import uuid4

        from neo4j import AsyncGraphDatabase

        async def run():
            repo = "wire-" + uuid4().hex
            driver = AsyncGraphDatabase.driver(
                os.environ["DEEPTHOUGHT_NEO4J_URI"],
                auth=(
                    os.environ.get("DEEPTHOUGHT_NEO4J_USER", "neo4j"),
                    os.environ["DEEPTHOUGHT_NEO4J_PASSWORD"],
                ),
            )
            try:
                with tempfile.TemporaryDirectory() as scratch:
                    (Path(scratch) / "server").mkdir()
                    (Path(scratch) / "web").mkdir()
                    (Path(scratch) / "server/event.go").write_text(_DB_GO)
                    (Path(scratch) / "web/socket.ts").write_text(_DB_TS)
                    async with driver.session() as session:
                        await (
                            await session.run(
                                _DB_SETUP,
                                repo=repo,
                                go=sha256(_DB_GO.encode()).hexdigest(),
                                ts=sha256(_DB_TS.encode()).hexdigest(),
                            )
                        ).consume()
                    report = await W.add_wire_values(driver, repo, "s1", scratch)
                    async with driver.session() as session:
                        result = await session.run(_DB_LINKS, repo=repo)
                        links = [tuple(r.values()) async for r in result]
                        await (
                            await session.run(
                                "MATCH (n {repo_url: $repo}) DETACH DELETE n", repo=repo
                            )
                        ).consume()
                return report, links
            finally:
                await driver.close()

        report, links = asyncio.run(run())
        self.assertEqual(report["destinations"], 2)
        self.assertEqual(
            links,
            [
                # The branch calls onPosted with the message: it handles it too.
                ("event=posted", "CONSUMES", "handle"),
                ("event=posted", "CONSUMES", "onPosted"),
                ("event=posted", "PUBLISHES", "Posted"),
                ("event=updated", "CONSUMES", "handle"),
                # refresh() is called without the message, but only from the
                # branch: it runs because the message came. log() is called
                # elsewhere too: not a handler.
                ("event=updated", "CONSUMES", "refresh"),
                ("event=updated", "PUBLISHES", "Updated"),
            ],
        )
