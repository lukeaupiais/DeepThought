"""Classes satisfying a typing.Protocol structurally get the
is_implementation relationships a nominal subclass has, as pyright checks
them: a matching class does, one with a wrong signature or a missing
method does not, and an unresolved type never counts as satisfying."""

from pathlib import Path
import os
import sys
import tempfile
import unittest

from deepthought.analysis.tools.scip.proto import scip_pb2
from deepthought.analysis.adapters.languages.python.protocols import (
    candidates,
    check_source,
    link_protocols,
    satisfied,
)
from deepthought.analysis.adapters.languages.python.toolchain.pyright_calls import (
    PyrightUnavailable,
    locate_pyright,
)

PREFIX = "scip-python python app 0 "
PROTOCOL = "scip-python python python-stdlib 3.11 typing/Protocol#"
SOURCES = {
    "app/__init__.py": "",
    "app/ports.py": (
        "from typing import Protocol\n\n"
        "class Sender(Protocol):\n"
        "    def send(self, topic: str) -> None: ...\n"
    ),
    "app/impl.py": (
        "class Mqtt:\n"
        "    def send(self, topic: str) -> None:\n"
        "        pass\n\n"
        "class Wrong:\n"
        "    def send(self) -> None:\n"
        "        pass\n\n"
        "class Missing:\n"
        "    def close(self) -> None:\n"
        "        pass\n"
    ),
}


def _index():
    index = scip_pb2.Index()
    index.metadata.tool_info.name = "scip-python"
    ports = index.documents.add(relative_path="app/ports.py", language="python")
    sender = ports.symbols.add(symbol=PREFIX + "`app.ports`/Sender#")
    sender.relationships.add(symbol=PROTOCOL, is_implementation=True)
    ports.symbols.add(symbol=PREFIX + "`app.ports`/Sender#send().")
    impl = index.documents.add(relative_path="app/impl.py", language="python")
    for name, method in (("Mqtt", "send"), ("Wrong", "send"), ("Missing", "close")):
        impl.symbols.add(symbol=PREFIX + f"`app.impl`/{name}#")
        impl.symbols.add(symbol=PREFIX + f"`app.impl`/{name}#{method}().")
    return index


def _relationships(index):
    return {
        info.symbol.split(" ", 4)[-1]: [
            r.symbol.split(" ", 4)[-1] for r in info.relationships
        ]
        for document in index.documents
        for info in document.symbols
        if info.relationships
    }


def _pyright():
    try:
        return locate_pyright().with_name("pyright")
    except PyrightUnavailable:
        return None


class ProtocolCandidateTests(unittest.TestCase):
    def test_classes_defining_every_protocol_method_are_candidates(self):
        pairs = candidates(_index())
        self.assertEqual(
            [(p.path, c.path) for p, c, _ in pairs],
            [(("Sender",), ("Mqtt",)), (("Sender",), ("Wrong",))],
        )

    def test_a_pair_counts_only_when_both_types_are_known(self):
        pairs = candidates(_index())
        _, questions = check_source(pairs)
        lines = {v: k for k, v in questions.items()}
        resolved = {lines[(0, "class known")], lines[(0, "protocol known")]}
        self.assertEqual(satisfied(pairs, resolved, questions), {0})
        # An unknown class is assignable everywhere, int included.
        self.assertEqual(
            satisfied(pairs, {lines[(0, "protocol known")]}, questions), set()
        )


@unittest.skipIf(_pyright() is None, "pinned pyright is not installed")
class ProtocolPyrightTests(unittest.TestCase):
    def test_pyright_links_the_matching_class_only(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            tempfile.TemporaryDirectory() as scratch,
        ):
            root = Path(directory)
            for path, text in SOURCES.items():
                (root / path).parent.mkdir(parents=True, exist_ok=True)
                (root / path).write_text(text)
            index = _index()
            outcome = link_protocols(
                index,
                [str(_pyright())],
                root,
                {**os.environ, "PYTHONPATH": str(root)},
                Path(scratch),
                120,
            )
        self.assertEqual(outcome["satisfied"], 1)
        relationships = _relationships(index)
        self.assertEqual(relationships["`app.impl`/Mqtt#"], ["`app.ports`/Sender#"])
        self.assertEqual(
            relationships["`app.impl`/Mqtt#send()."], ["`app.ports`/Sender#send()."]
        )
        self.assertNotIn("`app.impl`/Wrong#", relationships)

    def test_pyright_links_an_installed_class_the_index_references(self):
        client = "scip-python python broker 1.0 `broker.client`/Client#"
        other = "scip-python python broker 1.0 `broker.client`/Admin#"
        with (
            tempfile.TemporaryDirectory() as directory,
            tempfile.TemporaryDirectory() as installed,
            tempfile.TemporaryDirectory() as scratch,
        ):
            root = Path(directory)
            for path, text in SOURCES.items():
                (root / path).parent.mkdir(parents=True, exist_ok=True)
                (root / path).write_text(text)
            package = Path(installed) / "broker"
            package.mkdir()
            (package / "__init__.py").write_text("")
            (package / "client.py").write_text(
                "class Client:\n"
                "    def send(self, topic: str) -> None: ...\n\n"
                "class Admin:\n"
                "    def create(self, topic: str) -> None: ...\n"
            )
            index = _index()
            uses = index.documents.add(relative_path="app/main.py", language="python")
            for symbol in (client, other):
                uses.occurrences.add(symbol=symbol, range=[0, 0, 6])
            link_protocols(
                index,
                [str(_pyright())],
                root,
                {**os.environ, "PYTHONPATH": f"{root}{os.pathsep}{installed}"},
                Path(scratch),
                120,
            )
        installed_relationships = {
            info.symbol: [r.symbol for r in info.relationships]
            for info in index.external_symbols
        }
        self.assertEqual(
            installed_relationships, {client: [PREFIX + "`app.ports`/Sender#"]}
        )


if __name__ == "__main__":
    unittest.main()


class RangelessDiagnosticTests(unittest.TestCase):
    """pyright can report an error with no range (of a whole file or of the
    configuration): the check stops with a reason instead of failing."""

    def test_an_error_without_a_line_fails_the_check(self):
        report = (
            '{"generalDiagnostics": [{"file": "/x/deepthought_protocols.py",'
            ' "severity": "error", "message": "Import cycle\\nmore"}]}'
        )
        with tempfile.TemporaryDirectory() as scratch:
            script = Path(scratch) / "fake_pyright.py"
            script.write_text(f"import sys\nprint({report!r})\n")
            index = _index()
            outcome = link_protocols(
                index,
                [sys.executable, str(script)],
                Path(scratch),
                dict(os.environ),
                Path(scratch),
                60,
            )
        self.assertEqual(outcome["status"], "failed")
        self.assertEqual(
            outcome["reason"], "pyright error without a line: Import cycle"
        )
        self.assertEqual(
            _relationships(index), {"`app.ports`/Sender#": [PROTOCOL.split(" ", 4)[-1]]}
        )
