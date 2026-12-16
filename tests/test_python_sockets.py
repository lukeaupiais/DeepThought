"""Socket.IO events of Python servers and clients (python-socketio,
Flask-SocketIO), as scip-python resolves the libraries' methods."""

import unittest

from deepthought.analysis.tools.service_contracts.brokers import python_sockets
from test_python_jobs import READY, _Index

SOURCE = b"""import socketio
from flask_socketio import Namespace, emit

sio = socketio.AsyncServer()


@sio.event
async def chat(sid, data):
    await sio.emit("chat.message", data)


@sio.on("typing")
async def typing(sid):
    pass


@sio.event
async def connect(sid, environ):
    pass


class Room(Namespace):
    def on_join(self, data):
        emit("joined", data)

    def helper(self):
        pass


def notify(event):
    sio.emit(event)
    sio.send("hello")
"""
SIO = "scip-python python python-socketio 5.11.0 `socketio.{}`/{}"
FLASK = "scip-python python Flask-SocketIO 5.4.1 flask_socketio/{}"


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
class PythonSocketTests(unittest.TestCase):
    def test_emits_and_handlers_name_their_events(self):
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        tree = make_parser("python", ".py").parse(SOURCE)
        references = {
            ("s.py", "sio.event", 0, 4): SIO.format(
                "base_server", "BaseServer#event()."
            ),
            ("s.py", "sio.event", 1, 4): SIO.format(
                "base_server", "BaseServer#event()."
            ),
            ("s.py", "sio.emit", 0, 4): SIO.format(
                "async_server", "AsyncServer#emit()."
            ),
            ("s.py", "sio.on", 0, 4): SIO.format("base_server", "BaseServer#on()."),
            ("s.py", "(Namespace)", 0, 1): FLASK.format("Namespace#"),
            ("s.py", "emit(", 1, 0): FLASK.format("emit()."),
            ("s.py", "sio.emit", 1, 4): SIO.format(
                "async_server", "AsyncServer#emit()."
            ),
            ("s.py", "sio.send", 0, 4): SIO.format(
                "async_server", "AsyncServer#send()."
            ),
        }
        index = _Index({"s.py": SOURCE}, references, {})
        found, unread = python_sockets.endpoints("s.py", tree, SOURCE, index, "r", ())
        self.assertEqual(
            sorted((e.role, e.broker, e.destination, e.line) for e in found),
            [
                ("consume", "socket.io", "chat", 7),
                ("consume", "socket.io", "join", 23),
                ("consume", "socket.io", "typing", 12),
                ("publish", "socket.io", "chat.message", 9),
                ("publish", "socket.io", "joined", 24),
                ("publish", "socket.io", "message", 32),
            ],
        )
        # connect is Socket.IO's own; an event the caller passes is unread.
        self.assertEqual(
            [(u.line, u.role, u.reason) for u in unread],
            [(31, "publish", "destination_not_literal")],
        )

    def test_a_helper_takes_the_events_its_callers_pass(self):
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        tree = make_parser("python", ".py").parse(SOURCE)
        references = {
            ("s.py", "sio.emit", 1, 4): SIO.format(
                "async_server", "AsyncServer#emit()."
            ),
        }
        index = _Index({"s.py": SOURCE}, references, {})

        def calls_of(function):
            name = function.child_by_field_name("name").text.decode()
            return [({0: "alert"}, "s.py:40")] if name == "notify" else []

        found, unread = python_sockets.endpoints(
            "s.py", tree, SOURCE, index, "r", (), calls_of=calls_of
        )
        self.assertEqual(
            [(e.destination, e.line, e.argument_from) for e in found],
            [("alert", 31, ("s.py:40",))],
        )
        self.assertEqual(unread, [])


if __name__ == "__main__":
    unittest.main()
