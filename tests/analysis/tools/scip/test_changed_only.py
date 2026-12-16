"""A live save indexes only the source files it changed and takes the rest
from the kept index (``indexers._index_changed``)."""

import json
import tempfile
import unittest
from hashlib import sha256
from pathlib import Path

from deepthought.analysis.tools.scip import indexers
from deepthought.analysis.tools.scip.indexers import (
    INDEXERS,
    IndexRun,
    _changed_files,
    _index_changed,
    canonical_bytes,
)
from deepthought.analysis.tools.scip.proto import scip_pb2

SPEC = INDEXERS["scip-python"]


def index_of(*documents):
    index = scip_pb2.Index()
    index.metadata.tool_info.name = SPEC.name
    index.metadata.tool_info.version = SPEC.version
    for path, symbol in documents:
        document = index.documents.add()
        document.relative_path = path
        document.symbols.add().symbol = symbol
    return index


class ChangedFilesTests(unittest.TestCase):
    def test_only_a_few_source_files(self):
        kept = {"a.py": "1", "b.py": "2", "pyproject.toml": "3"}
        self.assertEqual(
            _changed_files(SPEC, kept, {**kept, "a.py": "9", "c.py": "4"}),
            ["a.py", "c.py"],
        )
        # Nothing changed, a configuration file changed, or too many did:
        # the run is indexed whole.
        self.assertIsNone(_changed_files(SPEC, kept, kept))
        self.assertIsNone(_changed_files(SPEC, kept, {**kept, "pyproject.toml": "x"}))
        many = {f"m{i}.py": "1" for i in range(indexers.CHANGED_ONLY_MOST + 1)}
        self.assertIsNone(_changed_files(SPEC, {}, many))


class IndexChangedTests(unittest.TestCase):
    def test_changed_documents_replace_the_kept_ones(self):
        with tempfile.TemporaryDirectory() as directory:
            directory = Path(directory)
            kept_data = canonical_bytes(
                index_of(("a.py", "old a"), ("b.py", "b"), ("gone.py", "g"))
            )
            kept = (
                kept_data,
                {
                    "files": {"a.py": "1", "b.py": "2", "gone.py": "3"},
                    "index_sha256": sha256(kept_data).hexdigest(),
                    "documents": ["a.py", "b.py", "gone.py"],
                    "producer": {"name": SPEC.name, "version": SPEC.version},
                },
            )
            before = {"a.py": "9", "b.py": "2", "new.py": "4"}
            asked = []

            def index_part(path):
                asked.append(path)
                out = directory / f"{path}.scip"
                # A part's indexer checks the files it imports too.
                out.write_bytes(
                    canonical_bytes(index_of((path, "fresh " + path), ("b.py", "x")))
                )
                return IndexRun(
                    SPEC.name, SPEC.version, SPEC.languages, "indexed", index=str(out)
                )

            run = IndexRun(SPEC.name, SPEC.version, SPEC.languages, "failed")
            output = directory / "out.scip"
            receipt_path = directory / "out.scip.sources.json"
            self.assertTrue(
                _index_changed(
                    kept, before, output, receipt_path, run, SPEC, index_part
                )
            )
            self.assertEqual(asked, ["a.py", "new.py"])
            merged = scip_pb2.Index()
            merged.ParseFromString(output.read_bytes())
            self.assertEqual(
                {d.relative_path: d.symbols[0].symbol for d in merged.documents},
                {"a.py": "fresh a.py", "b.py": "b", "new.py": "fresh new.py"},
            )
            receipt = json.loads(receipt_path.read_text())
            self.assertEqual(receipt["files"], before)
            self.assertEqual(receipt["documents"], ["a.py", "b.py", "new.py"])
            self.assertEqual(
                receipt["changed_only"],
                {
                    "kept_index_sha256": kept[1]["index_sha256"],
                    "files": ["a.py", "gone.py", "new.py"],
                },
            )
            # The facts of unchanged files keep the kept index's stamp.
            self.assertEqual(run.stamp_sha256, indexers._stamp(kept[1]))
            self.assertEqual(run.status, "indexed")
            self.assertEqual(run.changed_only, ("a.py", "gone.py", "new.py"))
            self.assertEqual(run.to_dict()["changed_only"], list(run.changed_only))

    def test_a_failed_part_leaves_the_run_to_be_indexed_whole(self):
        data = canonical_bytes(index_of(("a.py", "a")))
        kept = (
            data,
            {
                "files": {"a.py": "1"},
                "index_sha256": sha256(data).hexdigest(),
                "producer": {},
            },
        )
        run = IndexRun(SPEC.name, SPEC.version, SPEC.languages, "failed")
        with tempfile.TemporaryDirectory() as directory:
            self.assertFalse(
                _index_changed(
                    kept,
                    {"a.py": "2"},
                    Path(directory) / "o.scip",
                    Path(directory) / "o.json",
                    run,
                    SPEC,
                    lambda path: IndexRun(
                        SPEC.name, SPEC.version, SPEC.languages, "failed"
                    ),
                )
            )
        self.assertEqual(run.status, "failed")


if __name__ == "__main__":
    unittest.main()
