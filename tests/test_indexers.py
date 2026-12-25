import importlib.util
from contextlib import closing
import json
import os
import shutil
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from unittest import mock

from deepthought.analysis.tools.scip import indexers
from deepthought.analysis.tools.scip.proto import scip_pb2

SRC = Path(__file__).resolve().parents[1] / "src"

# Stands in for a pinned indexer: writes a SCIP index naming FAKE_NAME and
# FAKE_VERSION with one document per path in FAKE_DOCUMENTS.
FAKE = textwrap.dedent(
    """\
    #!{python}
    import json, os, sys, time
    sys.path.insert(0, {src!r})
    from deepthought.analysis.tools.scip.proto import scip_pb2
    argv = sys.argv[1:]
    with open(os.environ.get("FAKE_CALLS", os.devnull), "a") as calls:
        calls.write(" ".join(argv) + "\\n")
    time.sleep(float(os.environ.get("FAKE_SLEEP", "0")))
    if "--target-only" not in argv:
        # A workspace-wide run slower than its parts.
        time.sleep(float(os.environ.get("FAKE_SLEEP_WHOLE", "0")))
    if os.environ.get("FAKE_ADJUST"):
        with open("/proc/self/oom_score_adj") as adjust, open(os.environ["FAKE_ADJUST"], "a") as log:
            log.write(adjust.read().strip() + "\\n")
    if os.environ.get("FAKE_KILLED_ONCE") and not os.path.exists(os.environ["FAKE_KILLED_ONCE"]):
        # As the kernel stops a process when memory runs out.
        open(os.environ["FAKE_KILLED_ONCE"], "w").close()
        import signal
        os.kill(os.getpid(), signal.SIGKILL)
    if os.environ.get("FAKE_HEAP_WHOLE") and "--target-only" not in argv:
        # A workspace-wide run too large for any heap this machine has,
        # stopped after writing FAKE_HEAP_WRITTEN documents.
        output = argv[argv.index("--output") + 1]
        with open(output, "wb") as written:
            for n in range(int(os.environ.get("FAKE_HEAP_WRITTEN", "0"))):
                one = scip_pb2.Index()
                one.documents.add().relative_path = "written%d.py" % n
                written.write(one.SerializeToString())
        sys.stderr.write("FATAL ERROR: Reached heap limit Allocation failed - JavaScript heap out of memory\\n")
        sys.exit(134)
    if os.environ.get("FAKE_HEAP_MB") and "--max-old-space-size" not in os.environ.get("NODE_OPTIONS", ""):
        # As Node stops when the workspace needs more than V8's own heap limit.
        sys.stderr.write("FATAL ERROR: Reached heap limit Allocation failed - JavaScript heap out of memory\\n")
        sys.exit(134)
    for crash in filter(None, os.environ.get("FAKE_CRASH", "").split(",")):
        # As scip-python stops on a file it checks, inside the part or not.
        if os.path.isfile(crash) and os.path.getsize(crash):
            with open(os.environ.get("FAKE_CRASH_LOG", os.devnull), "a") as log:
                log.write(crash + "\\n")
            sys.stderr.write("Experienced Fatal Error While Indexing\\n")
            sys.stderr.write("currentFilepath: '" + os.path.abspath(crash) + "'\\n")
            sys.exit(1)
    if os.environ.get("FAKE_HEAP_LOG"):
        with open(os.environ["FAKE_HEAP_LOG"], "a") as log:
            log.write(os.environ.get("NODE_OPTIONS", "") + "\\n")
    output = argv[argv.index("--output") + 1]
    if "--infer-tsconfig" in argv:
        # As scip-typescript does: the inferred config lands in the workspace.
        with open("tsconfig.json", "w") as config:
            config.write("{{}}")
    index = scip_pb2.Index()
    index.metadata.tool_info.name = os.environ["FAKE_NAME"]
    index.metadata.tool_info.version = os.environ["FAKE_VERSION"]
    documents = os.environ["FAKE_DOCUMENTS"].split(",")
    if argv[-1].endswith("tsconfig.json"):
        # A pass over chosen files: its project names them, absolute.
        with open(argv[-1]) as config:
            project = json.load(config)
        documents = [os.path.relpath(f) for f in project.get("files", [])] + documents
    if os.environ.get("FAKE_SKIP_HIDDEN"):
        # As pyright: no file under a directory whose name starts with a dot.
        documents = [p for p in documents if not any(c.startswith(".") for c in p.split("/")[:-1])]
    # Only files under the directory it runs in, as a real indexer.
    documents = [path for path in documents if os.path.isfile(path)]
    if "--target-only" in argv:
        # As scip-python: only files whose path starts with the target
        # (as a string), relative to it.
        target = os.path.normpath(argv[argv.index("--target-only") + 1])
        documents = [
            os.path.relpath(path, target) if path != target else ""
            for path in documents
            if path.startswith(target)
        ]
    # As scip-go: a file for another platform builds only there.
    documents = [
        path
        for path in documents
        if not path.endswith("_windows.go") or os.environ.get("GOOS") == "windows"
    ]
    # ... and a file behind a build tag only with that tag.
    def tagged(path):
        if not path.endswith(".go"):
            return True
        with open(path) as handle:
            head = handle.readline()
        tags = os.environ.get("GOFLAGS", "").partition("-tags=")[2].split(",")
        return not head.startswith("//go:build ") or all(
            (t[1:] not in tags) if t.startswith("!") else (t in tags)
            for t in (x.strip() for x in head[11:].split("&&"))
        )
    documents = [path for path in documents if tagged(path)]
    for path in reversed(documents):
        document = index.documents.add()
        document.relative_path = path
        for line in (0,):
            occurrence = document.occurrences.add()
            occurrence.range.extend([line, 0, 1])
            occurrence.symbol = "local " + str(line)
    with open(os.environ.get("FAKE_ARGS", os.devnull), "w") as log:
        log.write(" ".join(argv) + "\\n" + os.environ.get("PYTHONPATH", ""))
        if os.environ.get("FAKE_RUN"):
            # As scip-typescript runs `pnpm ls` or `yarn workspaces info`.
            import subprocess
            ran = subprocess.run(os.environ["FAKE_RUN"].split(), capture_output=True, text=True)
            log.write("\\n" + ran.stdout.strip())
    with open(output, "wb") as stream:
        stream.write(index.SerializeToString())
    sys.exit(int(os.environ.get("FAKE_EXIT", "0")))
    """
)

# Stands in for the go command: two platforms, and files whose name ends in
# _windows.go build only for windows/amd64; ignore.go builds nowhere.
FAKE_GO = textwrap.dedent(
    """\
    #!{python}
    import json, os, sys
    argv = sys.argv[1:]
    platform = os.environ["GOOS"] + "/" + os.environ["GOARCH"]
    if argv[:2] == ["tool", "dist"]:
        print(json.dumps([
            {{"GOOS": "linux", "GOARCH": "amd64", "FirstClass": True}},
            {{"GOOS": "windows", "GOARCH": "amd64", "FirstClass": True}},
        ]))
    elif argv[:2] == ["env", "GOVERSION"]:
        print("go1.24.7")
    elif argv[0] == "list":
        flags = os.environ.get("GOFLAGS", "")
        tags = flags[len("-tags="):].split(",") if flags.startswith("-tags=") else []
        def builds(directory, name):
            if name == "ignore.go":
                return False
            with open(os.path.join(directory, name)) as handle:
                head = handle.readline()
            if head.startswith("//go:build "):
                return all(
                    (t[1:] not in tags) if t.startswith("!") else (t in tags)
                    for t in (x.strip() for x in head[11:].split("&&"))
                )
            return name.endswith("_windows.go") == (platform == "windows/amd64")
        for directory, _, files in sorted(os.walk(".")):
            names = sorted(n for n in files if n.endswith(".go"))
            built = [n for n in names if builds(directory, n)]
            # ./... skips a package whose every file is excluded.
            if not built:
                continue
            print(os.path.abspath(directory) + "\\t" + " ".join(built)
                  + "\\t" + " ".join(n for n in names if n not in built))
    """
)


class IndexersTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name) / "workspace"
        self.root.mkdir()
        (self.root / "src" / "pkg").mkdir(parents=True)
        (self.root / "src" / "pkg" / "a.py").write_text("def f():\n    pass\n")
        (self.root / "src" / "pkg" / "b.py").write_text("def g():\n    pass\n")
        (self.root / "pyproject.toml").write_text("[project]\nname = 'pkg'\n")
        venv = self.root / "env"
        venv.mkdir()
        (venv / "pyvenv.cfg").write_text("home = /usr\n")
        (venv / "site.py").write_text("x = 1\n")
        self.bin = Path(scratch.name) / "bin"
        self.bin.mkdir()
        self.out = Path(scratch.name) / "out"
        self.args_log = Path(scratch.name) / "args.txt"
        # Kept indexes go to this test's own cache.
        cache = mock.patch.dict(
            os.environ, {"DEEPTHOUGHT_CACHE": str(Path(scratch.name) / "cache")}
        )
        cache.start()
        self.addCleanup(cache.stop)

    def fake(self, name):
        path = self.bin / name
        path.write_text(FAKE.format(python=sys.executable, src=str(SRC)))
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
        return path

    def environ(self, **values):
        return {
            "PATH": str(self.bin),
            "FAKE_NAME": "scip-python",
            "FAKE_VERSION": "0.6.8",
            "FAKE_DOCUMENTS": "src/pkg/a.py",
            "FAKE_ARGS": str(self.args_log),
            **values,
        }

    def test_missing_indexer_leaves_every_file_uncovered_with_a_reason(self):
        report = indexers.index_workspace(
            self.root, self.out, languages=("python",), environ={"PATH": ""}
        )
        self.assertEqual(report["uncovered"], 2)
        self.assertEqual(report["runs"][0]["reason"], "indexer_not_installed")
        self.assertEqual(
            {c["reason"] for c in report["coverage"].values()},
            {"indexer_not_installed"},
        )
        # Files inside a virtual environment are not workspace sources.
        self.assertNotIn("env/site.py", report["coverage"])

    def test_only_the_files_the_analysis_reads_are_indexed(self):
        for name, text in {
            "app/tsconfig.json": "{}",
            "app/main.ts": "export {};\n",
            "old/tsconfig.json": "{}",
            "old/main.ts": "export {};\n",
            "old/loose.js": "\n",
            # A git worktree: a second copy of the same code.
            "trees/fix/.git": "gitdir: elsewhere\n",
            "trees/fix/tsconfig.json": "{}",
            "trees/fix/main.ts": "export {};\n",
        }.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        languages = ("typescript", "javascript")
        report = indexers.index_workspace(
            self.root, self.out, languages=languages, environ={"PATH": ""}
        )
        self.assertEqual(
            sorted(report["coverage"]), ["app/main.ts", "old/loose.js", "old/main.ts"]
        )
        self.assertEqual(
            [r.get("module") for r in report["runs"]], [None, "app", "old"]
        )
        report = indexers.index_workspace(
            self.root,
            self.out,
            languages=languages,
            environ={"PATH": ""},
            exclude=("old/*",),
        )
        self.assertEqual(sorted(report["coverage"]), ["app/main.ts"])
        self.assertEqual([r.get("module") for r in report["runs"]], [None, "app"])
        self.assertEqual(report["uncovered"], 1)

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_scip_python_runs_without_its_second_whole_program_check(self):
        # The pinned bundle's statement that marks every project file dirty
        # and checks the program again; the preload drops it as Node loads
        # the bundle, and leaves every other file as it is.
        bundle = Path(self.out) / "scip-python" / "dist" / "scip-python.js"
        bundle.parent.mkdir(parents=True)
        bundle.write_text(
            'const o=[{markDirty(){console.log("dirty")}}],'
            "w={withStatus(n){console.log(n)}},s=0;let x;x=1,"
            "o.forEach((e=>{e.markDirty(!0)})),"
            '(0,w.withStatus)("Analyze project and dependencies",s);'
            'console.log("indexed");'
        )
        other = Path(self.out) / "other.js"
        other.write_text(bundle.read_text())
        env = indexers._environment(
            indexers.INDEXERS["scip-python"], Path(self.root), dict(os.environ)
        )

        def output(path):
            return subprocess.run(
                ["node", str(path)], env=env, capture_output=True, text=True, check=True
            ).stdout.splitlines()

        self.assertEqual(output(bundle), ["indexed"])
        self.assertEqual(
            output(other), ["dirty", "Analyze project and dependencies", "indexed"]
        )

    def test_a_rerun_with_more_heap_waits_for_other_heavy_programs(self):
        # Another tool's Node helper, sized to the memory free, runs in a
        # process sharing the heavy programs' directory: the rerun, sized to
        # the memory free too, starts once it has ended.
        from deepthought.common import memory

        self.fake("scip-python")
        heavy = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, heavy, True)
        helper = subprocess.Popen(["sleep", "10"])
        self.addCleanup(helper.kill)
        threading.Thread(target=helper.wait, daemon=True).start()
        (heavy / f"{helper.pid}-0").write_text("0")
        with (
            mock.patch.dict(os.environ, {memory.HEAVY_PROGRAMS_VARIABLE: str(heavy)}),
            mock.patch.object(indexers, "_node_heap_limit_mb", return_value=4096),
            mock.patch.object(indexers, "_indexer_heap_mb", return_value=9000),
        ):
            report = indexers.index_workspace(
                self.root,
                self.out,
                languages=("python",),
                environ=self.environ(FAKE_HEAP_MB="1"),
            )
            ended = helper.returncode
        run = report["runs"][0]
        self.assertEqual(run["status"], "indexed", run)
        self.assertEqual(run["dependencies"]["rerun_with_heap_mb"], 9000)
        self.assertIsNotNone(ended)

    def test_an_indexer_out_of_node_heap_runs_again_alone_with_more(self):
        self.fake("scip-python")
        log = Path(self.out) / "heap"
        with (
            mock.patch.object(indexers, "_node_heap_limit_mb", return_value=4096),
            mock.patch.object(indexers, "_indexer_heap_mb", return_value=9000),
        ):
            report = indexers.index_workspace(
                self.root,
                self.out,
                languages=("python",),
                environ=self.environ(
                    FAKE_HEAP_MB="1", FAKE_HEAP_LOG=str(log), NODE_OPTIONS="--x"
                ),
            )
        run = report["runs"][0]
        self.assertEqual(run["status"], "indexed", run)
        self.assertEqual(run["dependencies"]["rerun_with_heap_mb"], 9000)
        self.assertEqual(
            log.read_text().split("\n")[0],
            f'--x --require "{indexers.SCIP_PYTHON_PRELOAD}" --max-old-space-size=9000',
        )
        # No more memory free than the heap it had: it fails, saying so.
        (Path(self.out) / "again").mkdir()
        with (
            mock.patch.object(indexers, "_node_heap_limit_mb", return_value=8192),
            mock.patch.object(indexers, "_indexer_heap_mb", return_value=6000),
        ):
            report = indexers.index_workspace(
                self.root,
                Path(self.out) / "again",
                languages=("python",),
                environ=self.environ(FAKE_HEAP_MB="1"),
            )
        run = report["runs"][0]
        self.assertEqual(run["reason"], "indexer_failed", run)
        self.assertIn("heap limit (8192 MB) was too small", run["detail"])

    def test_a_run_far_from_done_when_its_heap_ran_out_goes_to_parts(self):
        # A tenth of the files written when 4 GB ran out: 9 GB would run out
        # too, so the workspace is indexed in parts without that rerun.
        self.fake("scip-python")
        paths = [f"src/pkg/m{n}.py" for n in range(10)]
        for path in paths:
            (self.root / path).parent.mkdir(parents=True, exist_ok=True)
            (self.root / path).write_text("x = 1\n")
        calls = Path(self.out) / "calls"
        with (
            mock.patch.object(indexers, "_node_heap_limit_mb", return_value=4096),
            mock.patch.object(indexers, "_indexer_heap_mb", return_value=9000),
            mock.patch.object(indexers, "PART_FLOOR", 1),
        ):
            report = indexers.index_workspace(
                self.root,
                self.out,
                languages=("python",),
                environ=self.environ(
                    FAKE_HEAP_WHOLE="1",
                    FAKE_HEAP_WRITTEN="1",
                    FAKE_CALLS=str(calls),
                    FAKE_DOCUMENTS=",".join(paths),
                ),
            )
        whole, *parts = report["runs"]
        self.assertNotIn("rerun_with_heap_mb", whole.get("dependencies", {}))
        self.assertIn("more than the 9000 MB", whole["detail"])
        runs = calls.read_text().splitlines()
        self.assertEqual(sum("--target-only" not in run for run in runs), 1, runs)
        self.assertTrue(parts)
        for path in paths:
            self.assertEqual(report["coverage"][path]["status"], "covered", path)

    def test_parts_are_the_shortest_prefixes_that_fit(self):
        files = [f"a/x/{n}.py" for n in range(3)] + ["a/y/1.py", "a/1.py", "b/1.py"]
        files += ["top.py", ".hidden/1.py", ".hidden/2.py"]
        parts = indexers._parts(files, 3, True)
        self.assertEqual(
            parts,
            [
                (".hidden/", [".hidden/1.py", ".hidden/2.py"]),
                ("a/1", ["a/1.py"]),
                ("a/x", ["a/x/0.py", "a/x/1.py", "a/x/2.py"]),
                ("a/y", ["a/y/1.py"]),
                ("b", ["b/1.py"]),
                ("t", ["top.py"]),
            ],
        )
        # Each part holds exactly the files that start with it.
        for prefix, chosen in parts:
            self.assertEqual(chosen, [f for f in sorted(files) if f.startswith(prefix)])
        # Chosen files need no prefix: even groups of the sorted files.
        self.assertEqual(
            [len(chosen) for _, chosen in indexers._parts(files, 3, False)],
            [3, 3, 3],
        )

    def test_small_neighbouring_parts_run_together(self):
        parts = [
            ("a/1", ["a/1.py"]),
            ("a/x", ["a/x/0.py", "a/x/1.py", "a/x/2.py"]),
            ("a/y", ["a/y/1.py"]),
            ("b", ["b/1.py"]),
        ]
        self.assertEqual(
            indexers._gathered(parts, 3),
            [
                ("a/1", ["a/1.py"]),
                ("a/x", ["a/x/0.py", "a/x/1.py", "a/x/2.py"]),
                (("a/y", "b"), ["a/y/1.py", "b/1.py"]),
            ],
        )
        self.assertEqual(indexers._common_directory(("a/y", "a/z")), "a")
        self.assertEqual(indexers._common_directory(("a/sub/y", "a/sub/z")), "a/sub")
        self.assertEqual(indexers._common_directory(("a/y", "b")), ".")

    def test_a_workspace_package_part_compiles_with_its_own_tsconfig(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            (root / "pkg/a/src").mkdir(parents=True)
            (root / "pkg/a/tsconfig.json").write_text("{}")
            (root / "tsconfig.json").write_text("{}")
            files = ["pkg/a/src/x.ts", "pkg/b/y.ts", "z.ts"]
            # Not a workspace: the root project compiles everything.
            self.assertEqual(
                set(indexers._project_directories(root, files).values()), {"."}
            )
            (root / "pnpm-workspace.yaml").write_text("packages:\n  - pkg/*\n")
            self.assertEqual(
                indexers._project_directories(root, files),
                {"pkg/a/src/x.ts": "pkg/a", "pkg/b/y.ts": ".", "z.ts": "."},
            )
            self.assertEqual(
                indexers._part_project(root, ["pkg/a/src/x.ts"], "pkg/a"),
                {
                    "extends": "pkg/a/tsconfig.json",
                    "files": ["pkg/a/src/x.ts"],
                    "include": [],
                },
            )
            (root / "tsconfig.json").unlink()
            project = indexers._part_project(root, ["z.ts"])
            self.assertTrue(project["compilerOptions"]["allowJs"])
            self.assertEqual(project["include"], [])

    def test_a_workspace_run_no_heap_holds_is_indexed_in_parts(self):
        from deepthought.analysis.adapters.languages.python import (
            dependencies as python_dependencies,
        )

        self.fake("scip-python")
        (self.root / "top.py").write_text("x = 1\n")
        install = mock.Mock(wraps=python_dependencies.install)
        with (
            mock.patch.object(python_dependencies, "install", install),
            mock.patch.object(indexers, "_node_heap_limit_mb", return_value=8192),
            mock.patch.object(indexers, "_indexer_heap_mb", return_value=6000),
            mock.patch.object(indexers, "PART_FLOOR", 1),
        ):
            report = indexers.index_workspace(
                self.root,
                self.out,
                languages=("python",),
                environ=self.environ(
                    FAKE_HEAP_WHOLE="1",
                    FAKE_DOCUMENTS="src/pkg/a.py,src/pkg/b.py,top.py",
                ),
            )
        first = report["runs"][0]
        self.assertTrue(first["heap_exhausted"], first)
        parts = [r for r in report["runs"][1:] if r["status"] == "indexed"]
        self.assertGreater(len(parts), 1)
        for path in ("src/pkg/a.py", "src/pkg/b.py", "top.py"):
            entry = report["coverage"][path]
            self.assertEqual(entry["status"], "covered", (path, entry))
            self.assertEqual(entry["pass"], "part")
        self.assertEqual(indexers.failed_files(report), {})
        # The workspace-wide run and its parts share one install.
        self.assertEqual(install.call_count, 1)

    def test_parts_run_inside_the_passes_shared_context(self):
        from contextlib import contextmanager

        from deepthought.analysis.tools.scip.contributions import IndexPass

        entered = []
        inside = []

        @contextmanager
        def share(files):
            entered.append(sorted(files))
            inside.append(True)
            try:
                yield
            finally:
                inside.pop()

        def run(spec, root, out, *, files, **options):
            self.assertEqual(inside, [True])
            self.assertNotIn("shared_passes", options)
            return indexers.IndexRun(spec.name, "1", ("typescript",), "indexed")

        files = [f"src/f{n}.ts" for n in range(6)]
        with (
            mock.patch.object(
                indexers,
                "index_passes",
                return_value=[IndexPass("p", "scip-typescript", None, 1, share=share)],
            ),
            mock.patch.object(indexers, "run_indexer", side_effect=run),
            mock.patch.object(indexers, "PART_FLOOR", 1),
        ):
            runs = indexers._index_in_parts(
                indexers.INDEXERS["scip-typescript"], self.root, self.out, files
            )
        self.assertGreater(len(runs), 1)
        self.assertEqual(entered, [files])
        self.assertEqual(inside, [])

    def test_the_projects_of_a_workspace_in_parts_share_one_pass_context(self):
        # Each project's parts would otherwise run the shared pass over
        # nearly the whole program again.
        from contextlib import contextmanager

        from deepthought.analysis.tools.scip.contributions import IndexPass

        entered = []

        @contextmanager
        def share(files):
            entered.append(sorted(files))
            yield

        files = ["a/src/x.ts", "a/src/y.ts", "b/src/z.ts"]
        (self.root / "pnpm-workspace.yaml").write_text("packages: ['*']\n")
        for path in files + ["a/tsconfig.json", "b/tsconfig.json"]:
            (self.root / path).parent.mkdir(parents=True, exist_ok=True)
            (self.root / path).write_text("{}" if path.endswith(".json") else "")
        self.fake("scip-typescript")
        with (
            mock.patch.object(
                indexers,
                "index_passes",
                return_value=[IndexPass("p", "scip-typescript", None, 1, share=share)],
            ),
            mock.patch.object(indexers, "_node_heap_limit_mb", return_value=8192),
            mock.patch.object(indexers, "_indexer_heap_mb", return_value=6000),
            mock.patch.object(indexers, "PART_FLOOR", 1),
        ):
            report = indexers.index_workspace(
                self.root,
                self.out,
                languages=("typescript",),
                environ=self.environ(
                    FAKE_NAME="scip-typescript",
                    FAKE_VERSION="0.6.2",
                    FAKE_HEAP_WHOLE="1",
                    FAKE_DOCUMENTS=",".join(files),
                ),
            )
        self.assertGreater(len(report["runs"]), 2)
        self.assertEqual(entered, [files])

    def test_a_file_one_part_crashes_on_is_left_out_of_every_later_part(self):
        self.fake("scip-python")
        (self.root / "top.py").write_text("x = 1\n")
        crashes = self.out.parent / "crashes.log"
        with (
            mock.patch.object(indexers, "_node_heap_limit_mb", return_value=8192),
            mock.patch.object(indexers, "_indexer_heap_mb", return_value=6000),
            mock.patch.object(indexers, "PART_FLOOR", 1),
        ):
            report = indexers.index_workspace(
                self.root,
                self.out,
                languages=("python",),
                environ=self.environ(
                    FAKE_HEAP_WHOLE="1",
                    FAKE_DOCUMENTS="src/pkg/a.py,src/pkg/b.py,top.py",
                    FAKE_CRASH="src/pkg/b.py",
                    FAKE_CRASH_LOG=str(crashes),
                ),
            )
        parts = report["runs"][1:]
        self.assertGreater(len(parts), 1)
        self.assertTrue(all(r["status"] == "indexed" for r in parts), parts)
        # Found by the first part, checked by none after it.
        self.assertEqual(crashes.read_text().split(), ["src/pkg/b.py"])
        self.assertEqual(
            report["coverage"]["src/pkg/b.py"]["reason"], "indexer_crashed"
        )
        for path in ("src/pkg/a.py", "top.py"):
            self.assertEqual(report["coverage"][path]["status"], "covered", path)
        self.assertEqual(indexers.failed_files(report), {})

    def test_a_workspace_that_ran_out_of_heap_goes_straight_to_parts(self):
        self.fake("scip-python")
        calls = self.out.parent / "calls.log"
        environ = self.environ(
            FAKE_HEAP_WHOLE="1",
            FAKE_DOCUMENTS="src/pkg/a.py,src/pkg/b.py",
            FAKE_CALLS=str(calls),
        )

        def index(heap_mb):
            calls.write_text("")
            with (
                mock.patch.object(indexers, "_node_heap_limit_mb", return_value=8192),
                mock.patch.object(indexers, "_indexer_heap_mb", return_value=heap_mb),
                mock.patch.object(indexers, "PART_FLOOR", 1),
            ):
                report = indexers.index_workspace(
                    self.root, self.out, languages=("python",), environ=environ
                )
            whole = [
                c for c in calls.read_text().splitlines() if "--target-only" not in c
            ]
            return report, len(whole)

        report, whole = index(6000)
        self.assertEqual(whole, 1)
        # Remembered: the next index skips the workspace-wide run.
        report, whole = index(6000)
        self.assertEqual(whole, 0)
        self.assertTrue(report["runs"][0]["heap_exhausted"])
        for path in ("src/pkg/a.py", "src/pkg/b.py"):
            self.assertEqual(report["coverage"][path]["status"], "covered", path)
        # A machine with room for a larger heap tries it again.
        report, whole = index(12000)
        self.assertEqual(whole, 2)

    def test_a_workspace_run_the_kernel_stops_is_indexed_in_parts(self):
        self.fake("scip-python")
        calls = self.out.parent / "calls.log"
        environ = self.environ(
            FAKE_KILLED_ONCE=str(self.out.parent / "killed"),
            FAKE_DOCUMENTS="src/pkg/a.py,src/pkg/b.py",
            FAKE_CALLS=str(calls),
        )
        with (
            mock.patch.object(indexers, "_node_heap_limit_mb", return_value=8192),
            mock.patch.object(indexers, "_indexer_heap_mb", return_value=6000),
            mock.patch.object(indexers, "PART_FLOOR", 1),
        ):
            report = indexers.index_workspace(
                self.root, self.out, languages=("python",), environ=environ
            )
            self.assertTrue(report["runs"][0]["heap_exhausted"])
            for path in ("src/pkg/a.py", "src/pkg/b.py"):
                self.assertEqual(report["coverage"][path]["pass"], "part", path)
            # The kernel stopped this process too during the next run's
            # workspace-wide run: the run after it goes straight to parts.
            slot = indexers._heap_slot(indexers.INDEXERS["scip-python"], self.root)
            gone = subprocess.run(
                [sys.executable, "-c", "import os; print(os.getpid())"],
                capture_output=True,
                text=True,
                check=True,
            )
            slot.write_text(
                json.dumps({"heap_mb": 8192, "files": 99, "running": int(gone.stdout)})
            )
            self.assertEqual(
                indexers._heap_exhausted_before(
                    indexers.INDEXERS["scip-python"], self.root, ["x"] * 99
                ),
                8192,
            )
            # ... but not while the process that wrote it still runs.
            slot.write_text(
                json.dumps({"heap_mb": 8192, "files": 99, "running": os.getpid()})
            )
            self.assertIsNone(
                indexers._heap_exhausted_before(
                    indexers.INDEXERS["scip-python"], self.root, ["x"] * 99
                )
            )

    def test_a_file_every_part_leaves_out_is_not_a_failure_of_the_whole_run(self):
        self.fake("scip-python")
        (self.root / ".github").mkdir()
        (self.root / ".github" / "script.py").write_text("x = 1\n")
        with (
            mock.patch.object(indexers, "_node_heap_limit_mb", return_value=8192),
            mock.patch.object(indexers, "_indexer_heap_mb", return_value=6000),
            mock.patch.object(indexers, "PART_FLOOR", 1),
        ):
            report = indexers.index_workspace(
                self.root,
                self.out,
                languages=("python",),
                environ=self.environ(
                    FAKE_HEAP_WHOLE="1",
                    FAKE_SKIP_HIDDEN="1",
                    FAKE_DOCUMENTS="src/pkg/a.py,src/pkg/b.py,.github/script.py",
                ),
            )
        self.assertTrue(report["runs"][0]["heap_exhausted"])
        # Left out by its part, as the whole run would have: not the heap.
        self.assertEqual(
            report["coverage"][".github/script.py"]["reason"], "not_in_index"
        )
        self.assertEqual(indexers.failed_files(report), {})

    def test_heap_limit_set_replaces_one_already_given(self):
        env = indexers._with_heap({"NODE_OPTIONS": "--a --max-old-space-size=100"}, 7)
        self.assertEqual(env["NODE_OPTIONS"], "--a --max-old-space-size=7")
        self.assertEqual(indexers._node_heap_limit_mb(env), 7)

    def test_a_run_alone_waits_for_the_others_and_holds_them_off(self):
        order = []
        beside = threading.Event()
        done = threading.Event()

        def other():
            with indexers._running_beside_others():
                beside.set()
                time.sleep(0.3)
                order.append("other")
            done.wait()
            with indexers._running_beside_others():
                order.append("later")

        thread = threading.Thread(target=other)
        thread.start()
        beside.wait()
        with indexers._running_alone():
            order.append("alone")
            done.set()
            time.sleep(0.2)
            order.append("alone end")
        thread.join()
        self.assertEqual(order, ["other", "alone", "alone end", "later"])

    def test_an_indexer_killed_beside_the_call_graph_runs_again_after_it(self):
        from deepthought.analysis.adapters.languages.go import callgraph as go_callgraph

        self.fake("scip-python")
        killed = Path(self.out) / "killed"
        adjust = Path(self.out) / "adjust"
        # A call graph started early for this workspace, still running.
        program = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(2)"])
        self.addCleanup(program.wait)
        key = str(Path(self.root).resolve())
        go_callgraph._EARLY[key] = (os.getpid(), program, {}, os.devnull)
        self.addCleanup(go_callgraph._EARLY.pop, key, None)
        report = indexers.index_workspace(
            self.root,
            self.out,
            languages=("python",),
            environ=self.environ(FAKE_KILLED_ONCE=str(killed), FAKE_ADJUST=str(adjust)),
        )
        run = report["runs"][0]
        self.assertEqual(run["status"], "indexed", run)
        self.assertTrue(killed.exists())
        self.assertIsNotNone(program.poll())
        # Both runs: below the call graph's programs, above the analysis.
        self.assertEqual(adjust.read_text().split(), ["500", "500"])
        # Without a call graph to wait for, a killed indexer fails.
        killed.unlink()
        (Path(self.out) / "again").mkdir()
        report = indexers.index_workspace(
            self.root,
            Path(self.out) / "again",
            languages=("python",),
            environ=self.environ(
                FAKE_KILLED_ONCE=str(killed), FAKE_DOCUMENTS="src/pkg/b.py"
            ),
        )
        self.assertEqual(report["runs"][0]["reason"], "indexer_failed")

    def test_indexed_files_are_covered_and_others_say_why_not(self):
        self.fake("scip-python")
        report = indexers.index_workspace(
            self.root, self.out, languages=("python",), environ=self.environ()
        )
        run = report["runs"][0]
        self.assertEqual(run["status"], "indexed")
        self.assertEqual(run["position_encoding"], "utf-16")
        self.assertEqual(report["coverage"]["src/pkg/a.py"]["status"], "covered")
        self.assertEqual(report["coverage"]["src/pkg/b.py"]["reason"], "not_in_index")
        # Source roots go on PYTHONPATH so src-layout imports resolve.
        argv, python_path = self.args_log.read_text().split("\n")
        self.assertIn("--project-version 0", argv)
        # The source roots, then the scratch directory the project's
        # declared dependencies are installed into.
        *roots, site = python_path.split(os.pathsep)
        self.assertEqual(
            roots, [str(self.root.resolve()), str((self.root / "src").resolve())]
        )
        self.assertTrue(site.endswith("site-packages"), site)
        receipt = indexers.validate_receipt(self.root, run["index"])
        self.assertEqual(receipt["profile"], "scip-python-v2")
        self.assertEqual(receipt["producer"]["python_path"], [".", "src"])
        self.assertNotIn(str(self.root), json.dumps(receipt["producer"]))
        (self.root / "src" / "pkg" / "b.py").write_text("def g():\n    return 1\n")
        with self.assertRaisesRegex(ValueError, "inputs changed"):
            indexers.validate_receipt(self.root, run["index"])

    def test_wrong_version_is_a_failure_not_an_index(self):
        self.fake("scip-python")
        report = indexers.index_workspace(
            self.root,
            self.out,
            languages=("python",),
            environ=self.environ(FAKE_VERSION="0.6.7"),
        )
        self.assertEqual(report["runs"][0]["reason"], "indexer_version_mismatch")
        self.assertEqual(report["uncovered"], 2)
        self.assertFalse((self.out / "scip-python.scip").exists())

    def test_failing_indexer_is_reported(self):
        self.fake("scip-python")
        report = indexers.index_workspace(
            self.root,
            self.out,
            languages=("python",),
            environ=self.environ(FAKE_EXIT="2"),
        )
        self.assertEqual(report["runs"][0]["reason"], "indexer_failed")
        # The error alone names the run that failed and why.
        failure = indexers.IndexerFailure(report, indexers.failed_files(report))
        self.assertIn("failed: scip-python: indexer_failed", str(failure))

    def test_time_budget_grows_with_the_workspace_and_can_be_set(self):
        self.assertEqual(indexers.indexer_timeout(0, {}), 600)
        self.assertEqual(indexers.indexer_timeout(4000, {}), 2600)
        variable = indexers.TIMEOUT_VARIABLE
        self.assertEqual(indexers.indexer_timeout(4000, {variable: "90"}), 90)
        for bad in ("0", "-5", "ten"):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, variable):
                indexers.indexer_timeout(10, {variable: bad})

    def test_an_indexer_out_of_time_fails_loudly_naming_its_limit(self):
        self.fake("scip-python")
        environ = self.environ(FAKE_SLEEP="30", **{indexers.TIMEOUT_VARIABLE: "2"})
        report = indexers.index_workspace(
            self.root, self.out, languages=("python",), environ=environ
        )
        run = report["runs"][0]
        self.assertEqual((run["status"], run["reason"]), ("failed", "indexer_timeout"))
        self.assertIn("stopped after 2 s", run["detail"])
        self.assertIn(indexers.TIMEOUT_VARIABLE, run["detail"])
        # Every file of the run is uncovered for that reason: no partial index.
        self.assertEqual(
            {entry["reason"] for entry in report["coverage"].values()},
            {"indexer_timeout"},
        )
        failure = indexers.IndexerFailure(report, indexers.failed_files(report))
        self.assertIn("timed out: scip-python", str(failure))
        self.assertIn("stopped after 2 s", str(failure))

    def test_a_workspace_run_out_of_time_is_indexed_in_parts(self):
        self.fake("scip-python")
        environ = self.environ(
            FAKE_SLEEP_WHOLE="30",
            FAKE_DOCUMENTS="src/pkg/a.py,src/pkg/b.py",
            **{indexers.TIMEOUT_VARIABLE: "2"},
        )
        with mock.patch.object(indexers, "PART_FLOOR", 1):
            report = indexers.index_workspace(
                self.root, self.out, languages=("python",), environ=environ
            )
        whole, *parts = report["runs"]
        self.assertEqual(whole["reason"], "indexer_timeout")
        self.assertTrue(parts)
        self.assertTrue(all(r["status"] == "indexed" for r in parts), parts)
        for path in ("src/pkg/a.py", "src/pkg/b.py"):
            self.assertEqual(report["coverage"][path]["status"], "covered", path)
        self.assertEqual(indexers.failed_files(report), {})

    def test_go_without_a_module_is_unavailable(self):
        (self.root / "main.go").write_text("package main\n")
        self.fake("scip-go")
        report = indexers.index_workspace(
            self.root, self.out, languages=("go",), environ=self.environ()
        )
        self.assertEqual(report["coverage"]["main.go"]["reason"], "no_go_module")

    def test_a_workspace_without_tsconfig_is_never_written_to(self):
        (self.root / "web.ts").write_text("export const a = 1;\n")
        (self.root / "lib").mkdir()
        (self.root / "lib" / "b.js").write_text("module.exports = 1;\n")
        self.fake("scip-typescript")
        report = indexers.index_workspace(
            self.root,
            self.out,
            languages=("typescript", "javascript"),
            environ=self.environ(
                FAKE_NAME="scip-typescript",
                FAKE_VERSION="0.6.2",
                FAKE_DOCUMENTS="",
            ),
        )
        self.assertEqual(report["runs"][0]["status"], "indexed")
        self.assertEqual(
            {path: entry["status"] for path, entry in report["coverage"].items()},
            {"lib/b.js": "covered", "web.ts": "covered"},
        )
        # The project is written outside the workspace, which may be
        # read-only, rather than inferred into it.
        self.assertFalse((self.root / "tsconfig.json").exists())
        argv = self.args_log.read_text().split("\n")[0].split(" ")
        self.assertNotIn("--infer-tsconfig", argv)
        self.assertTrue(argv[-1].endswith("tsconfig.json"), argv)
        self.assertFalse(Path(argv[-1]).is_relative_to(self.root.resolve()))

    def test_a_root_tsconfig_selecting_no_file_lends_only_its_options(self):
        # "files": [] with no include or references: the compiler stops with
        # TS18002, so every file is indexed with the config's options.
        (self.root / "tsconfig.json").write_text(
            '{\n  // options only\n  "compilerOptions": {"strict": true},\n'
            '  "files": [],\n}\n'
        )
        (self.root / "server.js").write_text("module.exports = 1;\n")
        self.fake("scip-typescript")
        indexers.index_workspace(
            self.root,
            self.out,
            languages=("typescript", "javascript"),
            environ=self.environ(
                FAKE_NAME="scip-typescript",
                FAKE_VERSION="0.6.2",
                FAKE_DOCUMENTS="",
            ),
        )
        argv = self.args_log.read_text().split("\n")[0].split(" ")
        # The project written outside the workspace, not the root config.
        self.assertTrue(argv[-1].endswith("tsconfig.json"), argv)
        self.assertFalse(Path(argv[-1]).is_relative_to(self.root.resolve()))
        # A config naming its files, or another's, is the project.
        for config in (
            {"files": ["a.ts"]},
            {"files": [], "references": [{"path": "web"}]},
            {"files": [], "extends": "./base.json"},
        ):
            (self.root / "tsconfig.json").write_text(json.dumps(config))
            self.assertFalse(
                indexers._selects_nothing(self.root / "tsconfig.json"), config
            )

    def test_the_pnpm_release_engines_names_lists_the_workspaces(self):
        # scip-typescript runs `pnpm ls`, which a pnpm release that
        # engines.pnpm does not name refuses.
        (self.root / "pnpm-workspace.yaml").write_text("packages:\n  - web\n")
        (self.root / "package.json").write_text(
            json.dumps({"name": "mono", "engines": {"pnpm": "12.3.4"}})
        )
        (self.root / "web").mkdir()
        (self.root / "web" / "a.ts").write_text("export const a = 1;\n")
        corepack = self.bin / "corepack"
        corepack.write_text('#!/bin/sh\necho "corepack $* $COREPACK_NPM_REGISTRY"\n')
        corepack.chmod(0o755)
        self.fake("scip-typescript")
        indexers.index_workspace(
            self.root,
            self.out,
            languages=("typescript",),
            environ=self.environ(
                FAKE_NAME="scip-typescript",
                FAKE_VERSION="0.6.2",
                FAKE_DOCUMENTS="web/a.ts",
                FAKE_RUN="pnpm ls -r",
                PATH=f"{self.bin}{os.pathsep}/bin",
                npm_config_registry="http://mirror.example/",
            ),
        )
        argv, _, listed = self.args_log.read_text().split("\n")
        self.assertIn("--pnpm-workspaces", argv)
        self.assertEqual(listed, "corepack pnpm@12.3.4 ls -r http://mirror.example/")

    def test_a_root_tsconfig_over_every_file_is_the_workspaces_project(self):
        # The packages have no tsconfig.json of their own: the root one,
        # which compiles every file below it, is theirs, as for the
        # compiler. Listed as workspaces, each package would be a project
        # without a configuration.
        for manifest in (
            {"name": "mono", "private": True, "workspaces": ["apps/*"]},
            {"name": "mono"},
        ):
            with self.subTest(manifest=manifest):
                (self.root / "package.json").write_text(json.dumps(manifest))
                if "workspaces" not in manifest:
                    (self.root / "pnpm-workspace.yaml").write_text(
                        "packages:\n  - apps/*\n"
                    )
                (self.root / "tsconfig.json").write_text(
                    '{"compilerOptions": {"paths": {"@lib/*": ["./libs/*"]}}}'
                )
                (self.root / "apps" / "api").mkdir(parents=True, exist_ok=True)
                (self.root / "apps" / "api" / "package.json").write_text(
                    '{"name": "api"}'
                )
                (self.root / "apps" / "api" / "tsconfig.app.json").write_text(
                    '{"extends": "../../tsconfig.json"}'
                )
                (self.root / "apps" / "api" / "main.ts").write_text(
                    "export const a = 1;\n"
                )
                argv, _ = indexers._arguments(
                    indexers.INDEXERS["scip-typescript"], self.root, self.out, "r"
                )
                self.assertNotIn("--yarn-workspaces", argv)
                self.assertNotIn("--pnpm-workspaces", argv)
                self.assertNotIn("--infer-tsconfig", argv)

    def test_files_outside_every_tsconfig_get_a_second_pass(self):
        (self.root / "tsconfig.json").write_text("{}")
        (self.root / "web.ts").write_text("export const a = 1;\n")
        (self.root / "scripts").mkdir()
        (self.root / "scripts" / "deno.ts").write_text("export const b = 1;\n")
        self.fake("scip-typescript")
        report = indexers.index_workspace(
            self.root,
            self.out,
            languages=("typescript",),
            environ=self.environ(
                FAKE_NAME="scip-typescript",
                FAKE_VERSION="0.6.2",
                FAKE_DOCUMENTS="web.ts",
            ),
        )
        self.assertEqual(report["uncovered"], 0)
        self.assertEqual(
            report["coverage"]["scripts/deno.ts"],
            {
                "language": "typescript",
                "status": "covered",
                "indexer": "scip-typescript",
                "pass": "outside_tsconfig",
            },
        )
        self.assertNotIn("pass", report["coverage"]["web.ts"])
        first, second = report["runs"]
        self.assertEqual((first["documents"], second["documents"]), (1, 1))
        receipt = indexers.validate_receipt(self.root, second["index"])
        self.assertEqual(receipt["documents"], ["scripts/deno.ts"])
        self.assertEqual(
            receipt["producer"]["project"],
            {
                "compilerOptions": {
                    "allowImportingTsExtensions": True,
                    "allowJs": True,
                    "noEmit": True,
                },
                "extends": "tsconfig.json",
                "files": ["scripts/deno.ts"],
            },
        )
        # The passes cover disjoint files, so the scip tool reads both.
        import asyncio

        from deepthought.analysis.tools.scip.tool import ScipAnalysisTool

        tool = ScipAnalysisTool(
            self.root, index_paths=[first["index"], second["index"]]
        )
        self.assertEqual(asyncio.run(tool.analyze("repo")).metadata.files_processed, 2)
        with self.assertRaisesRegex(ValueError, "scip-typescript"):
            indexers.run_indexer(
                indexers.INDEXERS["scip-python"], self.root, self.out / "p", files=[]
            )

    def test_each_go_module_is_indexed_from_its_own_directory(self):
        for module in ("lib", "svc"):
            (self.root / module).mkdir()
            (self.root / module / "go.mod").write_text(f"module example.com/{module}\n")
        (self.root / "lib" / "lib.go").write_text("package lib\n")
        (self.root / "svc" / "main.go").write_text("package main\n")
        (self.root / "svc" / "testdata").mkdir()
        (self.root / "svc" / "testdata" / "go.mod").write_text("module fixture\n")
        (self.root / "tools").mkdir()
        (self.root / "tools" / "gen.go").write_text("package tools\n")
        # The testdata module holds no Go file, so it gets no run.
        self.assertEqual(indexers.go_modules(self.root), ["lib", "svc", "svc/testdata"])
        self.fake("scip-go")
        report = indexers.index_workspace(
            self.root,
            self.out,
            languages=("go",),
            environ=self.environ(
                FAKE_NAME="scip-go",
                FAKE_VERSION="0.2.7",
                FAKE_DOCUMENTS="lib.go,main.go",
            ),
        )
        self.assertEqual(
            [
                (run["module"], run["status"], run["documents"])
                for run in report["runs"]
            ],
            [("lib", "indexed", 1), ("svc", "indexed", 1)],
        )
        self.assertEqual(report["coverage"]["lib/lib.go"]["status"], "covered")
        self.assertEqual(report["coverage"]["svc/main.go"]["status"], "covered")
        self.assertEqual(report["coverage"]["tools/gen.go"]["reason"], "no_go_module")
        receipt = indexers.validate_receipt(self.root, self.out / "scip-go-svc.scip")
        self.assertEqual(receipt["documents"], ["svc/main.go"])
        self.assertEqual(receipt["producer"]["module"], "svc")

    def test_an_unchanged_run_reads_the_index_kept_from_the_last(self):
        (self.root / "go.mod").write_text("module example.com/app\n")
        (self.root / "main.go").write_text("package main\n")
        self.fake("scip-go")
        environ = self.environ(
            FAKE_NAME="scip-go", FAKE_VERSION="0.2.7", FAKE_DOCUMENTS="main.go"
        )

        # Its module's dependencies were all downloaded.
        prepared = {
            "modcache": str(self.out / "modcache"),
            "modules": {".": {"status": "downloaded"}},
        }

        def index(out):
            self.args_log.unlink(missing_ok=True)
            with mock.patch.object(
                indexers, "_prepared_go_modules", return_value=prepared
            ):
                report = indexers.index_workspace(
                    self.root, out, languages=("go",), environ=environ
                )
            run = report["runs"][0]
            return run, Path(run["index"]).read_bytes(), self.args_log.exists()

        first, data, ran = index(self.out / "1")
        self.assertTrue(ran)
        again, kept, ran = index(self.out / "2")
        self.assertFalse(ran)
        self.assertEqual((kept, again["status"]), (data, "indexed"))
        self.assertEqual(again["receipt_sha256"], first["receipt_sha256"])
        indexers.validate_receipt(self.root, again["index"])
        # A changed input, or another indexer build, runs the indexer again.
        (self.root / "main.go").write_text("package main\n\nfunc main() {}\n")
        changed, _, ran = index(self.out / "3")
        self.assertTrue(ran)
        self.assertNotEqual(changed["receipt_sha256"], first["receipt_sha256"])
        indexers.validate_receipt(self.root, changed["index"])
        # The facts' stamp names the run, not its inputs: a changed source
        # file leaves the facts it does not change as they were.
        self.assertEqual(changed["stamp_sha256"], first["stamp_sha256"])
        with (self.bin / "scip-go").open("a") as stream:
            stream.write("# another build\n")
        rebuilt, _, ran = index(self.out / "4")
        self.assertNotEqual(rebuilt["stamp_sha256"], first["stamp_sha256"])
        self.assertTrue(ran)

    def test_an_index_built_while_dependencies_failed_is_never_reused(self):
        (self.root / "tsconfig.json").write_text("{}")
        (self.root / "web.ts").write_text("export const a = 1;\n")
        self.fake("scip-typescript")
        environ = self.environ(
            FAKE_NAME="scip-typescript", FAKE_VERSION="0.6.2", FAKE_DOCUMENTS="web.ts"
        )
        keep = indexers._keep

        def index(out, status, kept=keep):
            self.args_log.unlink(missing_ok=True)
            prepared = {"root": str(self.root), "status": status}
            with (
                mock.patch.object(
                    indexers, "_prepared_packages", return_value=prepared
                ),
                mock.patch.object(indexers, "_keep", kept),
            ):
                report = indexers.index_workspace(
                    self.root, out, languages=("typescript",), environ=environ
                )
            run = report["runs"][0]
            self.assertEqual(run["status"], "indexed")
            return self.args_log.exists()

        # An install that failed leaves nothing for the next run to reuse,
        # so that run installs and indexes again.
        self.assertTrue(index(self.out / "1", "failed"))
        self.assertTrue(index(self.out / "2", "installed"))
        self.assertFalse(index(self.out / "3", "installed"))
        # Nor is one kept before this rule (by an older engine) reused.
        (self.root / "web.ts").write_text("export const b = 2;\n")
        self.assertTrue(
            index(
                self.out / "4",
                "partial",
                kept=lambda slot, output, receipt, *_: keep(slot, output, receipt),
            )
        )
        self.assertTrue(index(self.out / "5", "installed"))
        self.assertFalse(index(self.out / "6", "installed"))
        # Nor one kept by an engine that installed the packages another way.
        with mock.patch.object(
            indexers, "_dependency_steps", return_value="another install step"
        ):
            self.assertTrue(index(self.out / "7", "installed"))

    def test_go_files_for_another_platform_get_a_pass_for_it(self):
        (self.root / "go.mod").write_text("module example.com/m\n")
        for name in ("main.go", "term_windows.go", "ignore.go"):
            (self.root / name).write_text("package main\n")
        self.fake("scip-go")
        go = self.bin / "go"
        go.write_text(FAKE_GO.format(python=sys.executable))
        go.chmod(go.stat().st_mode | stat.S_IXUSR)
        report = indexers.index_workspace(
            self.root,
            self.out,
            languages=("go",),
            environ=self.environ(
                FAKE_NAME="scip-go",
                FAKE_VERSION="0.2.7",
                FAKE_DOCUMENTS="main.go,term_windows.go",
            ),
        )
        coverage = report["coverage"]
        self.assertEqual(coverage["main.go"]["status"], "covered")
        self.assertEqual(
            coverage["term_windows.go"],
            {
                "language": "go",
                "status": "covered",
                "indexer": "scip-go",
                "pass": "platform",
                "platform": "windows/amd64",
            },
        )
        self.assertEqual(coverage["ignore.go"]["reason"], "build_constraints")
        receipt = indexers.validate_receipt(
            self.root, self.out / "scip-go-windows-amd64.scip"
        )
        self.assertEqual(receipt["documents"], ["term_windows.go"])
        self.assertEqual(receipt["producer"]["platform"], "windows/amd64")
        self.assertEqual(receipt["producer"]["go_version"], "go1.24.7")

    def test_platform_listings_come_in_order_and_stop_with_the_caller(self):
        started = []
        lock = threading.Lock()

        def listed(root, module, platform, environ=None, tags=(), workfile=None):
            with lock:
                started.append(platform)
            time.sleep(0.05 if platform == "a/1" else 0.01)
            return {platform}, set()

        platforms = [f"p/{n}" for n in range(200)]
        platforms[0] = "a/1"
        with mock.patch.object(indexers, "go_package_files", side_effect=listed):
            with closing(
                indexers._files_by_platform(self.root, ".", platforms)
            ) as listings:
                seen = [next(listings), next(listings)]
        self.assertEqual(seen, [("a/1", ({"a/1"}, set())), ("p/1", ({"p/1"}, set()))])
        # The rest were not all listed once the caller stopped.
        self.assertLess(len(started), len(platforms))

    def test_go_files_behind_a_custom_build_tag_get_a_pass_with_it(self):
        (self.root / "go.mod").write_text("module example.com/m\n")
        (self.root / "main.go").write_text("package main\n")
        (self.root / "main_e2e_test.go").write_text("//go:build e2e\n\npackage main\n")
        # Built only without e2e: a pass of its own wanted tags.
        (self.root / "off_test.go").write_text(
            "//go:build authdisabled && !e2e\n\npackage main\n"
        )
        # Every file of this package needs the tag: ./... does not list it.
        (self.root / "e2e").mkdir()
        (self.root / "e2e" / "run_test.go").write_text(
            "//go:build integration && !windows\n\npackage e2e\n"
        )
        self.fake("scip-go")
        go = self.bin / "go"
        go.write_text(FAKE_GO.format(python=sys.executable))
        go.chmod(go.stat().st_mode | stat.S_IXUSR)
        self.assertEqual(
            indexers.go_build_tags(self.root / "e2e" / "run_test.go"), {"integration"}
        )
        report = indexers.index_workspace(
            self.root,
            self.out,
            languages=("go",),
            environ=self.environ(
                FAKE_NAME="scip-go",
                FAKE_VERSION="0.2.7",
                FAKE_DOCUMENTS="main.go,main_e2e_test.go,e2e/run_test.go,off_test.go",
            ),
        )
        coverage = report["coverage"]
        self.assertEqual(coverage["main.go"]["status"], "covered")
        for path in ("main_e2e_test.go", "e2e/run_test.go"):
            self.assertEqual(
                coverage[path],
                {
                    "language": "go",
                    "status": "covered",
                    "indexer": "scip-go",
                    "pass": "build_tags",
                    "tags": ["authdisabled", "e2e", "integration"],
                },
            )
        self.assertEqual(coverage["off_test.go"]["tags"], ["authdisabled"])
        receipt = indexers.validate_receipt(
            self.root, self.out / "scip-go-build-tags.scip"
        )
        self.assertEqual(
            receipt["producer"]["tags"], ["authdisabled", "e2e", "integration"]
        )
        receipt = indexers.validate_receipt(
            self.root, self.out / "scip-go-build-tags2.scip"
        )
        self.assertEqual(receipt["documents"], ["off_test.go"])

    def test_own_indexes_are_read_whole_and_checked_against_their_receipts(self):
        from unittest import mock

        from deepthought.analysis.tools.scip import ingest as scip

        self.fake("scip-python")
        report = indexers.index_workspace(
            self.root, self.out, languages=("python",), environ=self.environ()
        )
        index = Path(report["runs"][0]["index"])
        with mock.patch.object(scip, "ingest_scip", wraps=scip.ingest_scip) as ingest:
            [(source, receipt)] = indexers.ingest_indexed(report, "repo", self.root)
        # No cap below the index's own size, however large the repository.
        self.assertEqual(
            ingest.call_args.kwargs["max_index_bytes"], index.stat().st_size
        )
        self.assertEqual(receipt, report["runs"][0]["stamp_sha256"])
        self.assertEqual([c.file for c in source.coverage], ["src/pkg/a.py"])
        (self.root / "src" / "pkg" / "a.py").write_text("def f():\n    return 2\n")
        with self.assertRaisesRegex(ValueError, "inputs changed"):
            indexers.ingest_indexed(report, "repo", self.root)
        # An index that cannot be read stops the run instead of reading as
        # an index without facts.
        index.write_bytes(b"not an index")
        with self.assertRaisesRegex(ValueError, "could not be read: invalid_index"):
            indexers.ingest_indexed(report, "repo")

    def test_canonical_bytes_do_not_depend_on_emission_order(self):
        def build(order):
            index = scip_pb2.Index()
            for path in order:
                document = index.documents.add()
                document.relative_path = path
                for line in (2, 1) if order[0] == "a.go" else (1, 2):
                    document.occurrences.add(range=[line, 0, 1], symbol="s")
                info = document.symbols.add(symbol="t")
                for related in order:
                    info.relationships.add(symbol=related, is_implementation=True)
            return indexers.canonical_bytes(index)

        self.assertEqual(build(["a.go", "b.go"]), build(["b.go", "a.go"]))

    def test_canonical_bytes_do_not_depend_on_the_indexer_arguments(self):
        # scip-go 0.2 records its arguments, with the scratch output path.
        def build(output):
            index = scip_pb2.Index()
            index.metadata.tool_info.name = "scip-go"
            index.metadata.tool_info.arguments.extend(["index", "--output", output])
            return indexers.canonical_bytes(index)

        self.assertEqual(build("/tmp/one/index.scip"), build("/tmp/two/index.scip"))

    def test_scip_tool_composes_indexes_of_several_languages(self):
        import asyncio

        from deepthought.analysis.tools.scip.tool import ScipAnalysisTool

        (self.root / "go.mod").write_text("module example.com/m\n")
        (self.root / "main.go").write_text("package main\n\nfunc main() {}\n")
        self.fake("scip-python")
        self.fake("scip-go")
        self.out.mkdir()
        python = indexers.run_indexer(
            indexers.INDEXERS["scip-python"],
            self.root,
            self.out / "py.scip",
            environ=self.environ(FAKE_DOCUMENTS="src/pkg/a.py,src/pkg/b.py"),
        )
        go = indexers.run_indexer(
            indexers.INDEXERS["scip-go"],
            self.root,
            self.out / "go.scip",
            environ=self.environ(
                FAKE_NAME="scip-go", FAKE_VERSION="0.2.7", FAKE_DOCUMENTS="main.go"
            ),
        )
        self.assertEqual((python.status, go.status), ("indexed", "indexed"))
        tool = ScipAnalysisTool(self.root, index_paths=[python.index, go.index])
        output = asyncio.run(tool.analyze("repo"))
        self.assertEqual(output.metadata.languages_processed, ["go", "python"])
        languages = {
            n.properties["path"]: n.properties["language"]
            for n in output.nodes
            if "File" in n.labels
        }
        self.assertEqual(
            languages,
            {"main.go": "go", "src/pkg/a.py": "python", "src/pkg/b.py": "python"},
        )
        producers = [
            item["producer"]["name"]
            for item in output.metadata.custom_metrics["indexes"]
        ]
        self.assertEqual(producers, ["scip-python", "scip-go"])
        only_go = asyncio.run(tool.analyze("repo", languages={"go"}))
        self.assertEqual(only_go.metadata.files_processed, 1)

    def test_scip_tool_reads_a_whole_index_and_names_an_unreadable_one(self):
        import asyncio
        from unittest import mock

        from deepthought.analysis.tools.scip import ingest as scip
        from deepthought.analysis.tools.scip import tool as tool_module
        from deepthought.analysis.tools.scip.tool import ScipAnalysisTool

        self.fake("scip-python")
        self.out.mkdir()
        python = indexers.run_indexer(
            indexers.INDEXERS["scip-python"],
            self.root,
            self.out / "py.scip",
            environ=self.environ(FAKE_DOCUMENTS="src/pkg/a.py"),
        )
        tool = ScipAnalysisTool(self.root, index_paths=[python.index])

        # An index bigger than ingest_scip's default cap (lobe-chat's 80 MB
        # against 50 MB): the default is shrunk so this small index exceeds it.
        def capped(path, max_index_bytes=10, **kwargs):
            return scip.ingest_scip(path, max_index_bytes=max_index_bytes, **kwargs)

        with mock.patch.object(tool_module, "ingest_scip", capped):
            output = asyncio.run(tool.analyze("repo"))
        self.assertEqual(output.metadata.files_processed, 1)

        def unreadable(path, **kwargs):
            return scip.ingest_scip(path, **{**kwargs, "max_index_bytes": 1})

        with mock.patch.object(tool_module, "ingest_scip", unreadable):
            with self.assertRaisesRegex(ValueError, "exceeds max_index_bytes"):
                asyncio.run(tool.analyze("repo"))

    def test_cli_exits_nonzero_when_files_are_uncovered(self):
        env = {**os.environ, "PYTHONPATH": str(SRC), "PATH": ""}
        env.pop("DEEPTHOUGHT_SCIP_PYTHON", None)
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "deepthought",
                "index-scip",
                str(self.root),
                "--output-dir",
                str(self.out),
                "--language",
                "python",
            ],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertIn("indexer_not_installed", result.stderr)
        self.assertEqual(json.loads(result.stdout)["uncovered"], 2)

    def index_args(self, **values):
        from argparse import Namespace

        return Namespace(
            **{
                "workspace": self.root,
                "language": ["python"],
                "include": None,
                "exclude": None,
                "repository_id": "repo",
                **values,
            }
        )

    def test_default_index_fails_only_when_an_indexer_fails(self):
        from contextlib import redirect_stderr
        from io import StringIO

        from deepthought.apps.graph_cli import index_scip

        old = os.environ.copy()
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(old)))
        os.environ.update({"PATH": ""})
        os.environ.pop("DEEPTHOUGHT_SCIP_PYTHON", None)
        stderr = StringIO()
        with (
            redirect_stderr(stderr),
            self.assertRaisesRegex(ValueError, "2 source files have no SCIP index"),
        ):
            index_scip(self.index_args(), self.out)
        self.assertIn("indexer_not_installed", stderr.getvalue())
        # A file the installed indexer leaves out is named and parser-bound.
        self.fake("scip-python")
        os.environ.update(self.environ())
        stderr = StringIO()
        with redirect_stderr(stderr):
            report, indexes = index_scip(self.index_args(), self.out)
        self.assertIn("src/pkg/b.py: no SCIP index (not_in_index)", stderr.getvalue())
        self.assertEqual(report["uncovered"], 1)
        self.assertEqual([i.coverage[0].file for i, _ in indexes], ["src/pkg/a.py"])
        # Files the run does not analyze are not counted.
        with redirect_stderr(StringIO()):
            report, _ = index_scip(self.index_args(include=["src/pkg/a.py"]), self.out)
        self.assertEqual(report["uncovered"], 0)
        # A run over languages no indexer serves indexes nothing.
        self.assertEqual(
            index_scip(self.index_args(language=["rust"]), self.out), (None, [])
        )


@unittest.skipUnless(
    indexers.locate(indexers.INDEXERS["scip-python"])
    and importlib.util.find_spec("tree_sitter_python"),
    "Install scip-python and the python extra",
)
class DefaultIndexTest(unittest.TestCase):
    def test_tree_sitter_calls_come_from_the_pinned_indexer(self):
        import asyncio
        from argparse import Namespace

        from deepthought.analysis.tools.tree_sitter.tool import TreeSitterTool
        from deepthought.apps.graph_cli import index_scip

        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch) / "work"
            (root / "pkg").mkdir(parents=True)
            (root / "pkg" / "__init__.py").write_text("")
            (root / "pkg" / "a.py").write_text("def helper():\n    return 1\n")
            (root / "pkg" / "b.py").write_text(
                "from pkg.a import helper as h\n\n\ndef run():\n    return h()\n"
            )
            args = Namespace(
                workspace=root,
                language=["python"],
                include=None,
                exclude=None,
                repository_id="repo",
            )
            report, scip_indexes = index_scip(args, Path(scratch) / "out")
            self.assertEqual(report["uncovered"], 0)
            stamp = report["runs"][0]["stamp_sha256"]
            output = asyncio.run(
                TreeSitterTool(root).analyze(
                    "repo", languages={"python"}, scip_indexes=scip_indexes
                )
            )
        calls = [r for r in output.relationships if r.type == "CALLS"]
        self.assertEqual(len(calls), 1)
        self.assertTrue(
            calls[0]
            .target_match["qualified_name"]
            .startswith("repo::pkg/a.py::helper::")
        )
        self.assertEqual(calls[0].properties["producer"], "scip-python@0.6.8")
        self.assertEqual(calls[0].properties["receipt"], stamp)

    def test_a_file_scip_python_crashes_on_is_left_out_of_the_index(self):
        # scip-python 0.6.8 stops on a multi-line f-string that nests the
        # same quotes (Python 3.12), and writes no index at all.
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch) / "work"
            (root / "pkg").mkdir(parents=True)
            (root / "pkg" / "__init__.py").write_text("")
            (root / "pkg" / "a.py").write_text("def helper():\n    return 1\n")
            (root / "pkg" / "crash.py").write_text(
                "from urllib.parse import urlencode\n\n\n"
                "class T:\n"
                '    url = f"https://x/?{urlencode({\n'
                '        "a": ",".join(["b", "c"])\n'
                '    })}"\n'
            )
            report = indexers.index_workspace(
                root, Path(scratch) / "out", languages=("python",)
            )
        self.assertEqual(report["runs"][0]["status"], "indexed")
        self.assertEqual(report["runs"][0]["crashed"], ["pkg/crash.py"])
        self.assertEqual(
            {path: entry.get("reason") for path, entry in report["coverage"].items()},
            {
                "pkg/__init__.py": None,
                "pkg/a.py": None,
                "pkg/crash.py": "indexer_crashed",
            },
        )
        self.assertEqual(indexers.failed_files(report), {})

    def test_every_file_scip_python_crashes_on_is_left_out_in_turn(self):
        # After the first crash the run is on a copy of the workspace: the
        # second crash is found, and its copy made, from there.
        crash = (
            "from urllib.parse import urlencode\n\n\n"
            "class T:\n"
            '    url = f"https://x/?{urlencode({\n'
            '        "a": ",".join(["b", "c"])\n'
            '    })}"\n'
        )
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch) / "work"
            (root / "pkg").mkdir(parents=True)
            (root / "pkg" / "__init__.py").write_text("")
            (root / "pkg" / "a.py").write_text("def helper():\n    return 1\n")
            (root / "pkg" / "crash.py").write_text(crash)
            (root / "pkg" / "crash_too.py").write_text(crash)
            report = indexers.index_workspace(
                root, Path(scratch) / "out", languages=("python",)
            )
        self.assertEqual(report["runs"][0]["status"], "indexed")
        self.assertEqual(
            sorted(report["runs"][0]["crashed"]),
            ["pkg/crash.py", "pkg/crash_too.py"],
        )
        self.assertEqual(report["coverage"]["pkg/a.py"].get("reason"), None)
        self.assertEqual(indexers.failed_files(report), {})


if __name__ == "__main__":
    unittest.main()


class ScipGoBuildTest(unittest.TestCase):
    """scip-go built with an x/tools that cannot read Go 1.27's export data
    is replaced by the build ``native/scipgo/go.mod`` pins."""

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.found = Path(scratch.name) / "scip-go"
        self.found.write_text("#!/bin/sh\n")
        self.found.chmod(0o755)
        self.environ = {"PATH": scratch.name}
        self.spec = indexers.INDEXERS["scip-go"]

    def locate(self, tools, install=True):
        from unittest.mock import patch

        with (
            patch.object(indexers, "_tools_version", return_value=tools),
            patch.object(indexers, "_scip_go_build", return_value=Path("/built")),
        ):
            return indexers.locate(self.spec, self.environ, install=install)

    def test_an_old_x_tools_build_is_replaced_by_the_pinned_one(self):
        self.assertEqual(self.locate((0, 45, 0)), Path("/built"))
        self.assertIsNone(self.locate((0, 45, 0), install=False))

    def test_a_current_build_or_a_binary_go_cannot_read_is_used_as_is(self):
        self.assertEqual(self.locate(indexers.SCIP_GO_TOOLS), self.found)
        self.assertEqual(self.locate(None), self.found)

    def test_the_pin_module_builds_scip_go_with_the_required_x_tools(self):
        from importlib import resources

        go_mod = (
            resources.files("deepthought.analysis.tools.scip")
            .joinpath("native", "scipgo", "go.mod")
            .read_text()
        )
        self.assertIn(f"tool {indexers.SCIP_GO_PACKAGE}\n", go_mod)
        self.assertIn(f"github.com/scip-code/scip-go v{self.spec.version} ", go_mod)
        self.assertIn(
            "golang.org/x/tools v{}.{}.{} ".format(*indexers.SCIP_GO_TOOLS), go_mod
        )


class LineBreaksTest(unittest.TestCase):
    def test_each_indexer_counts_lines_as_its_scanner_does(self):
        import re

        # U+2028 inside a string literal, a lone CR, then CRLF.
        source = 'a := "x\u2028y"\rz\r\nnext'
        lines = {
            name: re.split(spec.line_breaks, source)
            for name, spec in indexers.INDEXERS.items()
        }
        # go/token: only LF ends a line.
        self.assertEqual(lines["scip-go"], ['a := "x\u2028y"\rz\r', "next"])
        # The TypeScript scanner: CR, LF, CRLF, U+2028, U+2029.
        self.assertEqual(lines["scip-typescript"], ['a := "x', 'y"', "z", "next"])
        # Pyright: CR, LF, CRLF.
        self.assertEqual(lines["scip-python"], ['a := "x\u2028y"', "z", "next"])
