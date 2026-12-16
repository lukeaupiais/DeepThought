"""scip-python's is_implementation relationships reach the ingested
definitions, as scip-go's and scip-typescript's do: a method overriding a
base class method names it, so calls through the base reach it."""

from pathlib import Path
import tempfile
import unittest

from deepthought.analysis.tools.scip.proto import scip_pb2
from deepthought.analysis.tools.scip.ingest import ingest_scip

BASE = "scip-python python app 0 m/Publisher#publish()."
OVERRIDE = "scip-python python app 0 m/Mqtt#publish()."


class ScipPythonImplementsTests(unittest.TestCase):
    def test_an_override_names_the_method_it_overrides(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "index.scip"
            index = scip_pb2.Index()
            index.metadata.tool_info.name = "scip-python"
            index.metadata.tool_info.version = "0.6.8"
            document = index.documents.add(relative_path="m.py", language="python")
            for symbol, line in ((BASE, 1), (OVERRIDE, 4)):
                document.occurrences.add(
                    symbol=symbol,
                    range=[line, 8, 15],
                    symbol_roles=scip_pb2.Definition,
                )
            document.symbols.add(symbol=BASE, kind=scip_pb2.SymbolInformation.Method)
            override = document.symbols.add(
                symbol=OVERRIDE, kind=scip_pb2.SymbolInformation.Method
            )
            override.relationships.add(symbol=BASE, is_implementation=True)
            path.write_bytes(index.SerializeToString())
            result = ingest_scip(path, repository_id="r")
        implements = {d.native_id: d.implements for d in result.definitions}
        self.assertEqual(implements[OVERRIDE], (BASE,))
        self.assertIsNone(implements[BASE])


if __name__ == "__main__":
    unittest.main()
