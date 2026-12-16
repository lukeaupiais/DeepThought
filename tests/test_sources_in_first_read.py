import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from deepthought.analysis.tools.tree_sitter.tool import _declaration_sources
from deepthought.analysis.engine import orchestrator as engine
from deepthought.analysis.tools.scip import signature_types
from deepthought.analysis.engine.orchestrator import analyze_repository

FILES = {
    "app/main.py": (
        "import os\n\n\n@decorator\ndef handler(request, *, user=None):\n"
        "    value = request.body\n    self_store = {'a': value}\n"
        "    return value\n\n\nclass Store:\n    items = []\n\n"
        "    def put(self, item):\n        self.items = item\n        return self\n"
    ),
    "web/client.ts": (
        "export interface User { id: string }\n"
        "export class Client {\n  constructor(private base: string) {}\n"
        "  async get<T>(path: string): Promise<T> {\n"
        "    const res = await fetch(this.base + path);\n    return res.json();\n  }\n}\n"
        "export const make = (base: string) => new Client(base);\n"
    ),
    "web/view.tsx": "export function View(props: { name: string }) {\n  return <b>{props.name}</b>;\n}\n",
    "svc/go.mod": "module example.com/svc\n\ngo 1.22\n",
    "svc/server.go": (
        "package svc\n\ntype Server struct{ name string }\n\n"
        "func (s *Server) Name(prefix string) string {\n\treturn prefix + s.name\n}\n\n"
        "func New(name string) *Server { return &Server{name: name} }\n"
    ),
    "broken/bad.py": "def ok():\n    return 1\n\ndef broken(:\n    pass\n",
    # Enough files that worker processes read some of them.
    **{
        f"many/m{n}.py": f"def f{n}(x):\n    return x + {n}\n\n\nclass C{n}:\n    pass\n"
        for n in range(80)
    },
}


class SourcesInFirstReadTests(unittest.TestCase):
    def test_sources_read_with_the_facts_equal_reading_again(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, text in FILES.items():
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text(text)
            for workers in ("1", "2"):
                with (
                    self.subTest(workers=workers),
                    # Each round reads the tree itself: an analysis kept on disk
                    # by the round before would stand in for the read.
                    patch.dict(
                        os.environ,
                        {
                            "DEEPTHOUGHT_PARSE_WORKERS": workers,
                            "DEEPTHOUGHT_REUSE_TOOL_OUTPUTS": "0",
                        },
                    ),
                ):
                    engine._LAST_ANALYSIS.clear()
                    read, signatures = {}, {}
                    result = analyze_repository(
                        root,
                        repository_id="repo",
                        languages=("go", "python", "typescript"),
                        sources=read,
                        signatures=signatures,
                    )
                    by_file = {}
                    for d in result.definitions:
                        by_file.setdefault(d.file, []).append(d)
                    self.assertEqual(set(signatures), set(read))
                    for file, (key, spans) in signatures.items():
                        wanted = signature_types.wanted_signatures(by_file[file])
                        self.assertEqual(key, signature_types.signature_key(wanted))
                        self.assertEqual(
                            spans,
                            signature_types.signature_spans(root, file, by_file[file]),
                        )
                    self.assertTrue(read)
                    self.assertNotIn("svc/go.mod", read)
                    self.assertEqual(
                        _declaration_sources(root, result, read),
                        _declaration_sources(root, result),
                    )
                    sources, changed = _declaration_sources(root, result, read)
                    self.assertEqual(changed, [])
                    self.assertEqual(set(sources), {d.id for d in result.definitions})
                    # Facts reused from the analysis before keep its sources.
                    again = {}
                    analyze_repository(
                        root,
                        repository_id="repo",
                        languages=("go", "python", "typescript"),
                        sources=again,
                    )
                    self.assertEqual(again, read)
                    # Without them, those files are read again, to the same
                    # sources.
                    engine._LAST_SOURCES.clear()
                    none = {}
                    reused = analyze_repository(
                        root,
                        repository_id="repo",
                        languages=("go", "python", "typescript"),
                        sources=none,
                    )
                    self.assertEqual(none, {})
                    self.assertEqual(
                        _declaration_sources(root, reused, none),
                        (sources, changed),
                    )


if __name__ == "__main__":
    unittest.main()
