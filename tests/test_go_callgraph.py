import asyncio
import os
from pathlib import Path
import shutil
import signal
import stat
import tempfile
import threading
import time
import unittest
from unittest import mock

from deepthought.analysis.adapters.languages.go import callgraph as go_callgraph
from deepthought.analysis.tools.tree_sitter.tool import TreeSitterTool
from deepthought.analysis.engine.orchestrator import analyze_repository
from deepthought.common.memory import heavy_program
from deepthought.analysis.adapters.languages.go.callgraph import (
    GO_CALL_VTA,
    GO_CALLGRAPH_ENVIRONMENT_VARIABLE,
    DynamicCall,
    GoCallgraphUnavailable,
    bind_dynamic_calls,
    literal_calls,
    dynamic_calls,
    locate_go_callgraph,
)


def _pinned():
    try:
        return locate_go_callgraph()
    except (GoCallgraphUnavailable, OSError):
        return None


GO_READY = shutil.which("go") is not None

# A package in a directory ``./...`` skips, which the go tool still builds.
EXAMPLE = """package main

type T interface{ M() }

type A struct{}

func (A) M() {}

func call(t T) { t.M() }

func main() { call(A{}) }
"""

MAIN = """package main

type Shape interface{ Area() int }

type Square struct{}

func (Square) Area() int { return 1 }

type Circle struct{}

func (Circle) Area() int { return 2 }

type Unused struct{}

func (Unused) Area() int { return 3 }

func total(s Shape) int { return s.Area() }

func run(f func() int) int { return f() }

func one() int { return 1 }

func main() {
	total(Square{})
	total(Circle{})
	run(one)
}

type Dead struct{}

func (Dead) Area() int { return 4 }

// Never called: VTA still follows Dead{} into total, RTA does not.
func dead() int { return total(Dead{}) }
"""

# A library package without tests: nothing to reach it from, so every
# function may be called.
LIB = """package lib

type I interface{ M() }

type A struct{}

func (A) M() {}

func Call(i I) { i.M() }

func Use() { Call(A{}) }
"""


def _write(root, files):
    for name, text in files.items():
        path = Path(root) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


class LocateTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.directory)

    def test_missing_tool_is_an_error(self):
        with self.assertRaisesRegex(GoCallgraphUnavailable, "needs go"):
            locate_go_callgraph(
                {"PATH": self.directory, "DEEPTHOUGHT_CACHE": self.directory}
            )

    @unittest.skipUnless(GO_READY, "Provision Go")
    def test_a_binary_not_built_from_the_pinned_module_is_refused(self):
        fake = Path(self.directory) / "callgraph"
        fake.write_text("#!/bin/sh\n")
        fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
        with self.assertRaisesRegex(GoCallgraphUnavailable, "is not built from"):
            locate_go_callgraph(
                {
                    GO_CALLGRAPH_ENVIRONMENT_VARIABLE: str(fake),
                    "PATH": os.environ.get("PATH", ""),
                }
            )

    def test_a_binary_built_by_an_older_go_than_the_one_it_runs_with_is_refused(self):
        # go/types refuses source newer than the Go it was built with, the
        # standard library's included, so every package would fail.
        for built, running, reads in (
            ("go1.26.9", "go1.27.3", False),
            ("go1.27.3", "go1.27.0", True),
            ("go1.28.0", "go1.27.3", True),
            ("", "go1.27.3", False),
        ):
            answer = mock.Mock(stdout=running + "\n")
            with mock.patch.object(go_callgraph.subprocess, "run", return_value=answer):
                self.assertEqual(
                    go_callgraph._reads_toolchain(built, "go", {}), reads, built
                )

    @unittest.skipUnless(
        os.environ.get(GO_CALLGRAPH_ENVIRONMENT_VARIABLE), "No configured tool"
    )
    def test_the_configured_tool_is_the_pinned_one(self):
        self.assertEqual(
            locate_go_callgraph(),
            Path(os.environ[GO_CALLGRAPH_ENVIRONMENT_VARIABLE]),
        )

    def test_go_without_modules_needs_no_call_graph(self):
        _write(self.directory, {"main.go": MAIN})
        with mock.patch.dict(
            os.environ, {GO_CALLGRAPH_ENVIRONMENT_VARIABLE: "/nonexistent/callgraph"}
        ):
            output = asyncio.run(
                TreeSitterTool(self.directory).analyze("r", languages={"go"})
            )
        self.assertEqual(
            output.metadata.custom_metrics["go_dynamic_calls"],
            {
                "sites": 0,
                "edges": 0,
                "packages": 0,
                "failed_packages": {},
                "without_tests": {},
            },
        )


class FailureTests(unittest.TestCase):
    def test_a_package_the_tool_cannot_load_is_a_failure(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root)
        binary = Path(root) / "gocallgraph"
        # Prints an edge, then fails: a failed program yields no edges.
        binary.write_text(
            "#!/bin/sh\n"
            f'printf "{root}/a.go\\t1\\t2\\t{root}/a.go\\t3\\t4\\tM\\n"\n'
            'echo "gocallgraph: packages contain errors" >&2; exit 1\n'
        )
        binary.chmod(0o755)
        calls, failures = dynamic_calls(root, {"": ["."]}, binary)
        self.assertEqual(
            (calls, failures), ([], {".": "gocallgraph: packages contain errors"})
        )

    def test_a_program_the_kernel_killed_runs_again_alone(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root)
        binary = Path(root) / "gocallgraph"
        # Killed the first time, as the kernel kills for memory; then it runs.
        binary.write_text(
            "#!/bin/sh\n"
            f'if [ ! -e "{root}/ran" ]; then touch "{root}/ran"; kill -9 $$; fi\n'
            f'printf "{root}/a.go\\t1\\t2\\t{root}/b.go\\t3\\t4\\tM\\n"\n'
        )
        binary.chmod(0o755)
        calls, failures = dynamic_calls(root, {"": ["."]}, binary)
        self.assertEqual(failures, {})
        self.assertEqual(calls, [DynamicCall("a.go", 1, 1, "b.go", 3, 3, "M")])

    def test_a_program_killed_alone_runs_again_without_its_tests(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root)
        binary = Path(root) / "gocallgraph"
        # Killed for memory whenever it loads the tests, as a package whose
        # tests import the whole module may be.
        binary.write_text(
            "#!/bin/sh\n"
            'if [ "$GOCALLGRAPH_TESTS" != 0 ]; then kill -9 $$; fi\n'
            f'printf "{root}/a.go\\t1\\t2\\t{root}/b.go\\t3\\t4\\tM\\n"\n'
        )
        binary.chmod(0o755)
        without_tests = {}
        calls, failures = dynamic_calls(
            root, {"": ["."]}, binary, without_tests=without_tests
        )
        self.assertEqual(failures, {})
        self.assertEqual(calls, [DynamicCall("a.go", 1, 1, "b.go", 3, 3, "M")])
        self.assertIn("without its test files", without_tests["."])

    @unittest.skipUnless(GO_READY, "Provision Go")
    def test_a_batch_killed_part_way_runs_its_unfinished_programs_alone(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root)
        _write(
            root,
            {
                "go.mod": "module example.com/m\n\ngo 1.21\n",
                "a/a.go": "package a\n",
                "b/b.go": "package b\n",
            },
        )
        binary = Path(root) / "gocallgraph"
        # Together, a's edges and then the kernel's kill while b's are
        # printed; alone, each program's own edge.
        binary.write_text(
            "#!/bin/sh\n"
            'echo "$@" >> "$0.runs"\n'
            'if [ "$GOCALLGRAPH_EACH" = 1 ]; then\n'
            '  echo "## ./a"\n'
            f'  printf "{root}/a/a.go\\t1\\t2\\t{root}/a/a.go\\t3\\t4\\tA\\n"\n'
            '  echo "## ./b"\n'
            f'  printf "{root}/b/b.go\\t1\\t2\\t{root}/b/b.go\\t9\\t9\\tWrong\\n"\n'
            "  kill -9 $$\n"
            "fi\n"
            'case "$2" in ./b) '
            f'printf "{root}/b/b.go\\t1\\t2\\t{root}/b/b.go\\t3\\t4\\tB\\n";; esac\n'
        )
        binary.chmod(0o755)
        environ = {"DEEPTHOUGHT_CACHE": tempfile.mkdtemp()}
        self.addCleanup(shutil.rmtree, environ["DEEPTHOUGHT_CACHE"])
        with mock.patch.dict(os.environ, environ):
            calls, failures = dynamic_calls(root, {"": ["a", "b"]}, binary)
        self.assertEqual(failures, {})
        self.assertEqual(
            calls,
            [
                DynamicCall("a/a.go", 1, 1, "a/a.go", 3, 3, "A"),
                DynamicCall("b/b.go", 1, 1, "b/b.go", 3, 3, "B"),
            ],
        )
        runs = Path(str(binary) + ".runs").read_text().splitlines()
        self.assertEqual([run.split()[1:] for run in runs], [["./a", "./b"], ["./b"]])

    @unittest.skipUnless(GO_READY, "Provision Go")
    def test_a_program_that_does_not_load_fails_alone_in_its_batch(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root)
        _write(
            root,
            {
                "go.mod": "module example.com/m\n\ngo 1.21\n",
                "a/a.go": "package a\n",
                "b/b.go": "package b\n",
            },
        )
        binary = Path(root) / "gocallgraph"
        # b does not load: the batch prints its errors in its section and
        # analyzes a; nothing runs again alone.
        binary.write_text(
            "#!/bin/sh\n"
            'echo "$@" >> "$0.runs"\n'
            'echo "## ./b"\n'
            'echo "#! b/b.go:1:1: undefined: x"\n'
            'echo "#! gocallgraph: packages contain errors"\n'
            'echo "## ./a"\n'
            f'printf "{root}/a/a.go\\t1\\t2\\t{root}/a/a.go\\t3\\t4\\tA\\n"\n'
        )
        binary.chmod(0o755)
        environ = {"DEEPTHOUGHT_CACHE": tempfile.mkdtemp()}
        self.addCleanup(shutil.rmtree, environ["DEEPTHOUGHT_CACHE"])
        with mock.patch.dict(os.environ, environ):
            calls, failures = dynamic_calls(root, {"": ["a", "b"]}, binary)
        self.assertEqual(calls, [DynamicCall("a/a.go", 1, 1, "a/a.go", 3, 3, "A")])
        self.assertEqual(
            failures,
            {"b": "b/b.go:1:1: undefined: x\ngocallgraph: packages contain errors"},
        )
        runs = Path(str(binary) + ".runs").read_text().splitlines()
        self.assertEqual([run.split()[1:] for run in runs], [["./a", "./b"]])

    def test_batches_do_not_depend_on_the_core_count(self):
        programs = [("", p) for p in "abcd"]
        closures = {program: frozenset({"std", program[1]}) for program in programs}
        for workers in (1, 2, 64):
            self.assertEqual(
                go_callgraph.program_batches(programs, closures, workers), [programs]
            )

    @unittest.skipUnless(GO_READY, "Provision Go")
    def test_a_killed_batch_runs_again_whole_for_its_unfinished_programs(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root)
        _write(
            root,
            {
                "go.mod": "module example.com/m\n\ngo 1.21\n",
                "a/a.go": "package a\n",
                "b/b.go": "package b\n",
                "c/c.go": "package c\n",
            },
        )
        binary = Path(root) / "gocallgraph"
        # Killed while loading the first time, once a's edges are whole the
        # second; the third run ends well. It runs the whole batch again: a
        # program's edges come from the batch it is analyzed in.
        binary.write_text(
            "#!/bin/sh\n"
            'echo "$@" >> "$0.runs"\n'
            'tries=$(wc -l < "$0.runs")\n'
            'if [ "$tries" = 1 ]; then kill -9 $$; fi\n'
            "i=0\n"
            'for p in "$@"; do case $p in ./*)\n'
            '  i=$((i + 1)); echo "## $p"; n=${p#./}\n'
            '  if [ "$tries" = 2 ] && [ "$i" = 2 ]; then kill -9 $$; fi\n'
            f'  printf "{root}/$n/$n.go\\t1\\t2\\t{root}/$n/$n.go\\t3\\t4\\tM\\n";;\n'
            "esac; done\n"
        )
        binary.chmod(0o755)
        environ = {"DEEPTHOUGHT_CACHE": tempfile.mkdtemp()}
        self.addCleanup(shutil.rmtree, environ["DEEPTHOUGHT_CACHE"])
        # One worker: the three programs are one batch.
        with (
            mock.patch.dict(os.environ, environ),
            mock.patch.object(go_callgraph, "callgraph_workers", return_value=1),
        ):
            calls, failures = dynamic_calls(root, {"": ["a", "b", "c"]}, binary)
        self.assertEqual(failures, {})
        self.assertEqual(
            calls,
            [DynamicCall(f"{n}/{n}.go", 1, 1, f"{n}/{n}.go", 3, 3, "M") for n in "abc"],
        )
        runs = Path(str(binary) + ".runs").read_text().splitlines()
        self.assertEqual(
            [run.split()[1:] for run in runs],
            [["./a", "./b", "./c"]] * 3,
        )

    def test_a_program_killed_every_time_says_so(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root)
        binary = Path(root) / "gocallgraph"
        binary.write_text("#!/bin/sh\nkill -9 $$\n")
        binary.chmod(0o755)
        calls, failures = dynamic_calls(root, {"": ["."]}, binary)
        self.assertEqual(calls, [])
        # Never an empty reason: a killed program writes nothing.
        self.assertIn("killed by signal 9", failures["."])

    @unittest.skipUnless(Path("/proc/self/statm").exists(), "Linux only")
    def test_a_killed_program_is_not_run_again_in_no_more_room(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root)
        binary = Path(root) / "gocallgraph"
        # Killed for memory after running a while; run again it would be
        # killed again, and the kernel could take the analysis with it.
        binary.write_text(f'#!/bin/sh\necho x >> "{root}/runs"\nsleep 2\nkill -9 $$\n')
        binary.chmod(0o755)
        with mock.patch.object(go_callgraph, "available_memory", return_value=10**9):
            calls, failures = dynamic_calls(root, {"": ["."]}, binary)
        self.assertEqual(calls, [])
        self.assertIn("stopped for memory", failures["."])
        self.assertEqual((Path(root) / "runs").read_text(), "x\n")

    @unittest.skipUnless(Path("/proc/self/statm").exists(), "Linux only")
    def test_a_program_out_of_room_beside_another_waits_for_it(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root)
        binary = Path(root) / "gocallgraph"
        # Both admitted, then memory runs out beside them: the younger is
        # stopped until the older finishes, then completes.
        binary.write_text(
            f'#!/bin/sh\nsleep 2\necho "$2" >> "{root}/ends"\n'
            f'printf "{root}/a.go\\t1\\t2\\t{root}/b.go\\t3\\t4\\tM\\n"\n'
        )
        binary.chmod(0o755)
        signals = []
        kill = os.kill

        def spy(pid, number):
            signals.append(number)
            kill(pid, number)

        with (
            mock.patch.object(go_callgraph, "admits", return_value=True),
            mock.patch.object(go_callgraph, "available_memory", return_value=0),
            mock.patch.object(go_callgraph, "swap_free", return_value=10**13),
            mock.patch.object(go_callgraph.os, "kill", side_effect=spy),
        ):
            calls, failures = dynamic_calls(root, {"": [".", "b"]}, binary, timeout=60)
        self.assertEqual(failures, {})
        self.assertEqual(len(calls), 1)
        self.assertEqual(signals, [signal.SIGSTOP, signal.SIGCONT])
        self.assertEqual(len((Path(root) / "ends").read_text().split()), 2)

    @unittest.skipUnless(Path("/proc/self/statm").exists(), "Linux only")
    def test_a_stopped_program_continues_beside_another_once_memory_frees(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root)
        binary = Path(root) / "gocallgraph"
        binary.write_text(
            f'#!/bin/sh\nsleep 4\necho "$2" >> "{root}/ends"\n'
            f'printf "{root}/a.go\\t1\\t2\\t{root}/b.go\\t3\\t4\\tM\\n"\n'
        )
        binary.chmod(0o755)
        signals = []
        kill = os.kill
        start = time.monotonic()

        def spy(pid, number):
            signals.append((number, (Path(root) / "ends").exists()))
            kill(pid, number)

        def memory(swap=True):
            # Short for the first second, plenty after.
            return 0 if time.monotonic() - start < 1 else 10**13

        with (
            mock.patch.object(go_callgraph, "admits", return_value=True),
            mock.patch.object(go_callgraph, "available_memory", side_effect=memory),
            mock.patch.object(go_callgraph, "swap_free", return_value=10**13),
            mock.patch.object(go_callgraph.os, "kill", side_effect=spy),
        ):
            calls, failures = dynamic_calls(root, {"": [".", "b"]}, binary, timeout=60)
        self.assertEqual(failures, {})
        # Continued while the other still ran: before either finished.
        self.assertEqual(signals, [(signal.SIGSTOP, False), (signal.SIGCONT, False)])

    @unittest.skipUnless(Path("/proc/self/statm").exists(), "Linux only")
    def test_a_program_out_of_room_beside_a_heavy_program_waits_for_it(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root)
        binary = Path(root) / "gocallgraph"
        # Memory runs out while another heavy program of the process (an
        # indexer) runs beside the only call graph program: it is stopped
        # until the indexer is done, then completes.
        binary.write_text(
            f'#!/bin/sh\nsleep 2\necho "$2" >> "{root}/ends"\n'
            f'printf "{root}/a.go\\t1\\t2\\t{root}/b.go\\t3\\t4\\tM\\n"\n'
        )
        binary.chmod(0o755)
        signals = []
        kill = os.kill
        heavy_done = threading.Event()

        def spy(pid, number):
            signals.append((number, heavy_done.is_set()))
            kill(pid, number)

        def indexer():
            with heavy_program():
                time.sleep(2)
            heavy_done.set()

        beside = threading.Thread(target=indexer)
        beside.start()
        self.addCleanup(beside.join)
        with (
            mock.patch.object(go_callgraph, "admits", return_value=True),
            mock.patch.object(go_callgraph, "available_memory", return_value=0),
            mock.patch.object(go_callgraph, "swap_free", return_value=10**13),
            mock.patch.object(go_callgraph.os, "kill", side_effect=spy),
        ):
            calls, failures = dynamic_calls(root, {"": ["."]}, binary, timeout=60)
        self.assertEqual(failures, {})
        self.assertEqual(len(calls), 1)
        self.assertEqual(signals, [(signal.SIGSTOP, False), (signal.SIGCONT, True)])

    @unittest.skipUnless(GO_READY, "Provision Go")
    def test_a_batch_ended_beside_a_heavy_program_runs_again_whole_after_it(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root)
        _write(
            root,
            {
                "go.mod": "module example.com/m\n\ngo 1.21\n",
                "a/a.go": "package a\n",
                "b/b.go": "package b\n",
                "c/c.go": "package c\n",
            },
        )
        binary = Path(root) / "gocallgraph"
        binary.write_text(
            "#!/bin/sh\n"
            'echo "$@" >> "$0.runs"\n'
            "sleep 2\n"
            'for p in "$@"; do case $p in ./*)\n'
            '  echo "## $p"; n=${p#./}\n'
            f'  printf "{root}/$n/$n.go\\t1\\t2\\t{root}/$n/$n.go\\t3\\t4\\tM\\n";;\n'
            "esac; done\n"
        )
        binary.chmod(0o755)
        environ = {"DEEPTHOUGHT_CACHE": tempfile.mkdtemp()}
        self.addCleanup(shutil.rmtree, environ["DEEPTHOUGHT_CACHE"])
        holding = threading.Event()

        def indexer():
            with heavy_program():
                holding.set()
                time.sleep(3)

        beside = threading.Thread(target=indexer)
        beside.start()
        self.addCleanup(beside.join)
        holding.wait()
        # Memory runs out beside the indexer with no swap: the gate ends the
        # batch, which runs again whole once the indexer is done, neither
        # ended again nor split into runs of one program.
        with (
            mock.patch.dict(os.environ, environ),
            mock.patch.object(go_callgraph, "callgraph_workers", return_value=1),
            mock.patch.object(go_callgraph, "admits", return_value=True),
            mock.patch.object(go_callgraph, "available_memory", return_value=0),
            mock.patch.object(go_callgraph, "swap_free", return_value=0),
        ):
            calls, failures = dynamic_calls(root, {"": ["a", "b", "c"]}, binary)
        self.assertEqual(failures, {})
        self.assertEqual(len(calls), 3)
        runs = Path(str(binary) + ".runs").read_text().splitlines()
        self.assertEqual([run.split()[1:] for run in runs], [["./a", "./b", "./c"]] * 2)

    def test_a_program_waits_to_start_while_a_heavy_program_fills_memory(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root)
        binary = Path(root) / "gocallgraph"
        binary.write_text(f'#!/bin/sh\necho x >> "{root}/starts"\n')
        binary.chmod(0o755)
        heavy_done, holding = threading.Event(), threading.Event()
        started = []

        def indexer():
            with heavy_program():
                holding.set()
                time.sleep(1.5)
                started.append((Path(root) / "starts").exists())
            heavy_done.set()

        beside = threading.Thread(target=indexer)
        beside.start()
        self.addCleanup(beside.join)
        holding.wait()
        # Memory never holds a program beside the indexer: it starts once
        # the indexer is done, as one always may with nothing else running.
        with mock.patch.object(go_callgraph, "admits", return_value=False):
            calls, failures = dynamic_calls(root, {"": ["."]}, binary, timeout=60)
        self.assertTrue(heavy_done.is_set())
        self.assertEqual(started, [False])
        self.assertTrue((Path(root) / "starts").exists())

    @unittest.skipUnless(Path("/proc/self/statm").exists(), "Linux only")
    def test_without_swap_the_younger_program_ends_and_runs_again(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root)
        binary = Path(root) / "gocallgraph"
        # Memory runs out beside two programs and there is no swap to stop
        # one into: the younger is ended at once and runs again once the
        # older is done, instead of the kernel killing whichever has run
        # longest.
        binary.write_text(
            f'#!/bin/sh\necho "$2" >> "{root}/starts"\nsleep 2\n'
            f'printf "{root}/a.go\\t1\\t2\\t{root}/b.go\\t3\\t4\\tM\\n"\n'
        )
        binary.chmod(0o755)
        signals = []
        kill = os.kill
        start = time.monotonic()

        def spy(pid, number):
            signals.append(number)
            kill(pid, number)

        def memory(swap=True):
            # Short while both start, plenty once one has ended.
            return 0 if time.monotonic() - start < 1 else 10**13

        with (
            mock.patch.object(go_callgraph, "admits", return_value=True),
            mock.patch.object(go_callgraph, "available_memory", side_effect=memory),
            mock.patch.object(go_callgraph, "swap_free", return_value=0),
            mock.patch.object(go_callgraph.os, "kill", side_effect=spy),
        ):
            calls, failures = dynamic_calls(root, {"": [".", "b"]}, binary, timeout=60)
        self.assertEqual(failures, {})
        self.assertEqual(len(calls), 1)
        self.assertEqual(signals, [signal.SIGKILL])
        # Two starts, then the ended one again.
        self.assertEqual(len((Path(root) / "starts").read_text().split()), 3)

    @unittest.skipUnless(Path("/proc/self/oom_score_adj").exists(), "Linux only")
    def test_the_kernel_stops_a_program_before_the_analysis(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root)
        binary = Path(root) / "gocallgraph"
        binary.write_text(
            f'#!/bin/sh\ncat /proc/self/oom_score_adj > "{root}/adj"\n'
            f'echo "$GOMEMLIMIT" > "{root}/limit"\n'
        )
        binary.chmod(0o755)
        dynamic_calls(root, {"": ["."]}, binary)
        self.assertEqual((Path(root) / "adj").read_text(), "1000\n")
        self.assertEqual(
            (Path(root) / "limit").read_text(),
            f"{go_callgraph.WORKER_MEMORY_BYTES}\n",
        )

    def test_a_program_past_its_time_is_not_run_again(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root)
        binary = Path(root) / "gocallgraph"
        binary.write_text(f'#!/bin/sh\necho x >> "{root}/runs"\nexec sleep 30\n')
        binary.chmod(0o755)
        calls, failures = dynamic_calls(root, {"": ["."]}, binary, timeout=1)
        self.assertEqual((calls, list(failures)), ([], ["."]))
        self.assertEqual((Path(root) / "runs").read_text(), "x\n")

    def test_a_call_graph_ends_with_the_analysis_that_started_it(self):
        import subprocess
        import sys
        import time

        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root)
        binary = root / "gocallgraph"
        binary.write_text(f'#!/bin/sh\necho $$ > "{root}/pid"\nexec sleep 60\n')
        binary.chmod(0o755)
        # The analysis starts the call graph and is killed while a program
        # runs.
        analysis = (
            "import os, subprocess, sys, time\n"
            "p = subprocess.Popen([sys.executable, '-m', 'deepthought.analysis.adapters.languages.go.callgraph',"
            f" {str(root)!r}, {str(root / 'out')!r}, {str(binary)!r}, str(os.getpid())],"
            " stdin=subprocess.PIPE, text=True)\n"
            'p.stdin.write(\'{"": ["."]}\'); p.stdin.close()\n'
            f"while not os.path.exists({str(root / 'pid')!r}): time.sleep(0.1)\n"
            "print(p.pid, flush=True)\n"
            "os._exit(0)\n"
        )
        started = subprocess.run(
            [sys.executable, "-c", analysis],
            env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
            stdout=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=60,
        )
        call_graph = int(started.stdout.split()[0])
        program = int((root / "pid").read_text())

        def alive(pid):
            try:
                state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1]
            except OSError:
                return False
            return state.split()[0] != "Z"

        deadline = time.monotonic() + 10
        while (alive(call_graph) or alive(program)) and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertFalse(alive(call_graph))
        self.assertFalse(alive(program))

    def test_edges_outside_the_root_are_left_out(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root)
        binary = Path(root) / "gocallgraph"
        binary.write_text(
            "#!/bin/sh\n"
            f'printf "{root}/a.go\\t1\\t2\\t{root}/b.go\\t3\\t4\\tM\\n"\n'
            f'printf "{root}/a.go\\t1\\t2\\t/elsewhere/c.go\\t3\\t4\\tM\\n"\n'
        )
        binary.chmod(0o755)
        calls, failures = dynamic_calls(root, {"": ["."]}, binary)
        self.assertEqual(failures, {})
        self.assertEqual(calls, [DynamicCall("a.go", 1, 1, "b.go", 3, 3, "M")])


class BindTests(unittest.TestCase):
    def test_sites_and_callees_are_matched_by_position_and_name(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root)
        _write(root, {"main.go": MAIN})
        result = analyze_repository(root, repository_id="r", languages=("go",))
        lines = MAIN.splitlines()

        def at(line, text):
            return line, lines[line - 1].index(text)

        area_line, area_column = at(17, "s.Area(")
        square = at(7, "Area")
        circle = at(11, "Area")
        f_line, f_column = at(19, "f()")
        calls = [
            # `s.Area(`: the parenthesis after the name.
            DynamicCall("main.go", 17, area_column + 6, "main.go", *square, "Area"),
            DynamicCall("main.go", 17, area_column + 6, "main.go", *circle, "Area"),
            DynamicCall("main.go", 19, f_column + 1, "main.go", *at(21, "one"), "one"),
            # No call site ends there; a callee of another name; a callee
            # position no declaration of that name holds.
            DynamicCall("main.go", 17, area_column + 5, "main.go", *square, "Area"),
            DynamicCall("main.go", 19, f_column + 1, "main.go", *square, "one"),
            DynamicCall("main.go", 19, f_column + 1, "main.go", 1, 0, "one"),
        ]
        bound = bind_dynamic_calls(result, calls)
        sites = {s.id: s for s in result.call_sites}
        names = {d.id: (d.symbol, d.line) for d in result.definitions}
        self.assertEqual(
            {
                sites[s].callee: sorted(names[t] for t in targets)
                for s, targets in bound.items()
            },
            {"s.Area": [("Circle.Area", 11), ("Square.Area", 7)], "f": [("one", 21)]},
        )


LITERALS = """package main

func update(id int, fn func(int) int) int {
	return fn(id)
}

func handle() int {
	return update(1, func(v int) int {
		return v + 1
	})
}
"""


class LiteralTests(unittest.TestCase):
    def test_a_call_running_a_function_literal_names_the_code_holding_it(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root)
        _write(root, {"main.go": LITERALS})
        result = analyze_repository(root, repository_id="r", languages=("go",))
        lines = LITERALS.splitlines()
        fn_column = lines[3].index("fn(")
        literal_column = lines[7].index("func(v")
        calls = [
            # fn(id) runs the literal handle passes (named handle$1).
            DynamicCall(
                "main.go", 4, fn_column + 2, "main.go", 8, literal_column, "handle$1"
            ),
            # A named callee is not a literal.
            DynamicCall("main.go", 4, fn_column + 2, "main.go", 7, 5, "handle"),
            # A literal outside every declaration holds nothing.
            DynamicCall("main.go", 4, fn_column + 2, "main.go", 1, 0, "init$1"),
        ]
        found = literal_calls(result, calls)
        sites = {s.id: s for s in result.call_sites}
        names = {d.id: d.symbol for d in result.definitions}
        self.assertEqual(
            {
                sites[s].callee: [(names[d], first, last) for d, first, last in held]
                for s, held in found.items()
            },
            {"fn": [("handle", 8, 0)]},
        )


@unittest.skipUnless(GO_READY and _pinned(), "Provision the pinned Go call graph")
class CallgraphToolTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root)
        _write(
            self.root,
            {
                "go.mod": "module example.com/shapes\n\ngo 1.21\n",
                "main.go": MAIN,
                "lib/lib.go": LIB,
                "_examples/ex/main.go": EXAMPLE,
                # Never built: no edges from it.
                "testdata/td/main.go": EXAMPLE.replace("A{}", "B{}")
                .replace("type A struct{}", "type B struct{}")
                .replace("func (A) M", "func (B) M"),
                # A nested module, named from its own directory.
                "sub/go.mod": "module example.com/sub\n\ngo 1.21\n",
                "sub/main.go": EXAMPLE.replace("A{}", "C{}")
                .replace("type A struct{}", "type C struct{}")
                .replace("func (A) M", "func (C) M"),
                # A module with no Go files has no packages to load.
                "empty/go.mod": "module example.com/empty\n\ngo 1.21\n",
                "broken/go.mod": "module example.com/broken\n\ngo 1.21\n",
                "broken/main.go": "package main\n\nfunc main() { undefined() }\n",
            },
        )

    def test_vta_gives_the_implementations_that_reach_each_call(self):
        calls, failures = dynamic_calls(
            self.root, {"": [".", "lib"], "broken": ["."]}, _pinned()
        )
        self.assertEqual(sorted(failures), ["broken"])
        self.assertEqual(
            sorted((c.file, c.line, c.callee_name, c.callee_line) for c in calls),
            # Unused.Area never reaches s.Area(), and Dead.Area only from
            # code nothing calls: both are left out.
            [
                ("lib/lib.go", 9, "M", 7),
                ("main.go", 17, "Area", 7),
                ("main.go", 17, "Area", 11),
                ("main.go", 19, "one", 21),
            ],
        )

    def test_a_module_requiring_a_sibling_is_checked_against_the_sibling(self):
        # app requires a release of shared that was never published, as a
        # repository whose go.work is generated, not committed: its code is
        # the directory beside it.
        _write(
            self.root,
            {
                "shared/go.mod": "module example.com/shared\n\ngo 1.21\n",
                "shared/shared.go": (
                    "package shared\n\n"
                    "type Shape interface{ Area() int }\n\n"
                    "type Square struct{}\n\n"
                    "func (Square) Area() int { return 1 }\n\n"
                    "func New() Shape { return Square{} }\n"
                ),
                "app/go.mod": (
                    "module example.com/app\n\ngo 1.21\n\n"
                    "require example.com/shared v0.1.0\n"
                ),
                "app/main.go": (
                    "package main\n\n"
                    'import "example.com/shared"\n\n'
                    "func main() { _ = shared.New().Area() }\n"
                ),
            },
        )
        calls, failures = dynamic_calls(
            self.root, {"app": ["."], "shared": ["."]}, _pinned()
        )
        self.assertEqual(failures, {})
        self.assertEqual(
            [(c.file, c.line, c.callee_file, c.callee_line) for c in calls],
            [("app/main.go", 5, "shared/shared.go", 7)],
        )
        # The repository's own go.mod is left as it was.
        self.assertNotIn("replace", (Path(self.root) / "app/go.mod").read_text())

    def test_a_module_naming_no_sibling_is_checked_in_the_committed_go_work(self):
        _write(
            self.root,
            {
                "go.work": "go 1.21\n\nuse (\n\t./app\n\t./shared\n)\n",
                "shared/go.mod": "module example.com/shared\n\ngo 1.21\n",
                "shared/shared.go": (
                    "package shared\n\n"
                    "type Shape interface{ Area() int }\n\n"
                    "type Square struct{}\n\n"
                    "func (Square) Area() int { return 1 }\n\n"
                    "func New() Shape { return Square{} }\n"
                ),
                "app/go.mod": "module example.com/app\n\ngo 1.21\n",
                "app/main.go": (
                    "package main\n\n"
                    'import "example.com/shared"\n\n'
                    "func main() { _ = shared.New().Area() }\n"
                ),
            },
        )
        calls, failures = dynamic_calls(
            self.root, {"app": ["."], "shared": ["."]}, _pinned()
        )
        self.assertEqual(failures, {})
        self.assertEqual(
            [(c.file, c.line, c.callee_file, c.callee_line) for c in calls],
            [("app/main.go", 5, "shared/shared.go", 7)],
        )

    def test_a_program_whose_inputs_are_unchanged_is_not_run_again(self):
        binary = _pinned()
        cache = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, cache)
        packages = {"": [".", "lib"], "broken": ["."]}
        environ = {"DEEPTHOUGHT_CACHE": cache, go_callgraph.BATCH_VARIABLE: "0"}
        with mock.patch.dict(os.environ, environ):
            first = dynamic_calls(self.root, packages, binary)
            with mock.patch.object(
                go_callgraph.subprocess, "Popen", wraps=go_callgraph.subprocess.Popen
            ) as runs:
                again = dynamic_calls(self.root, packages, binary)
            # Only the program that failed is analyzed again.
            self.assertEqual(
                [
                    call.kwargs["cwd"]
                    for call in runs.call_args_list
                    if call.args[0][0] == str(binary)
                ],
                [Path(self.root).resolve() / "broken"],
            )
            self.assertEqual(again, first)

            # lib's program reads lib.go; the main package does not import
            # it. A changed file is analyzed again, with what it now says.
            lib = Path(self.root) / "lib" / "lib.go"
            lib.write_text(LIB.replace("package lib\n", "package lib\n\n"))
            with mock.patch.object(
                go_callgraph.subprocess, "Popen", wraps=go_callgraph.subprocess.Popen
            ) as runs:
                changed = dynamic_calls(self.root, packages, binary)
            self.assertEqual(
                sorted(
                    call.args[0][2]
                    for call in runs.call_args_list
                    if call.args[0][0] == str(binary)
                ),
                [".", "./lib"],  # broken's ".", and lib
            )
            self.assertEqual(
                [(c.file, c.line) for c in changed[0] if c.file.startswith("lib/")],
                [("lib/lib.go", 10)],
            )
            self.assertEqual(changed, dynamic_calls(self.root, packages, binary))

    def test_a_modules_programs_share_one_run(self):
        binary = _pinned()
        packages = {"": [".", "lib", "_examples/ex"], "sub": ["."]}
        alone = {
            "DEEPTHOUGHT_CACHE": tempfile.mkdtemp(),
            go_callgraph.BATCH_VARIABLE: "0",
        }
        together = {
            "DEEPTHOUGHT_CACHE": tempfile.mkdtemp(),
            go_callgraph.WORKERS_VARIABLE: "1",
        }
        for environ in (alone, together):
            self.addCleanup(shutil.rmtree, environ["DEEPTHOUGHT_CACHE"])
        with mock.patch.dict(os.environ, alone):
            expected = dynamic_calls(self.root, packages, binary)
        with mock.patch.dict(os.environ, together):
            with mock.patch.object(
                go_callgraph.subprocess, "Popen", wraps=go_callgraph.subprocess.Popen
            ) as runs:
                found = dynamic_calls(self.root, packages, binary)
        self.assertEqual(found, expected)
        self.assertEqual(
            sorted(
                call.args[0][2:]
                for call in runs.call_args_list
                if call.args[0][0] == str(binary)
            ),
            # The root module's three programs in one run; sub's alone.
            [["."], [".", "./lib", "./_examples/ex"]],
        )

    def test_a_run_stopped_part_way_keeps_the_programs_it_finished(self):
        binary = _pinned()
        cache = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, cache)
        packages = {"": [".", "lib"]}
        popen = go_callgraph.subprocess.Popen

        def stopped(*args, **kwargs):
            # The second program never finishes: the run is interrupted.
            if args[0][0] == str(binary) and args[0][2] == "./lib":
                raise KeyboardInterrupt
            return popen(*args, **kwargs)

        environ = {
            "DEEPTHOUGHT_CACHE": cache,
            go_callgraph.WORKERS_VARIABLE: "1",
            go_callgraph.BATCH_VARIABLE: "0",
        }
        with mock.patch.dict(os.environ, environ):
            with mock.patch.object(go_callgraph.subprocess, "Popen", stopped):
                with self.assertRaises(KeyboardInterrupt):
                    dynamic_calls(self.root, packages, binary)
            with mock.patch.object(
                go_callgraph.subprocess, "Popen", wraps=popen
            ) as runs:
                dynamic_calls(self.root, packages, binary)
        # Only the program the interrupted run did not finish runs again.
        self.assertEqual(
            [
                call.args[0][2]
                for call in runs.call_args_list
                if call.args[0][0] == str(binary)
            ],
            ["./lib"],
        )

    def test_a_forked_process_reads_the_early_result_after_the_starter(self):
        from deepthought.common.tool_processes import fork_analysis

        go_callgraph.start_early(self.root)
        self.addCleanup(go_callgraph._EARLY.clear)
        packages = go_callgraph.workspace_packages(self.root)
        read = Path(self.root) / "starter-read"

        async def later():
            # The starter has read (and dropped) its result first.
            while not read.exists():
                await asyncio.sleep(0.05)
            return go_callgraph.early_result(self.root, packages)

        child = fork_analysis(later)
        first = go_callgraph.early_result(self.root, packages)
        read.touch()
        self.assertIsNotNone(first)
        self.assertEqual(child.result(), first)

    def test_graph_edges_carry_the_rule_and_the_producer(self):
        import deepthought.analysis.adapters.languages.go.callgraph as go_callgraph

        returned = []
        early = go_callgraph.early_result

        def recorded(*args):
            returned.append(early(*args))
            return returned[-1]

        with mock.patch.object(
            go_callgraph, "early_result", side_effect=recorded
        ) as spy:
            output = asyncio.run(
                TreeSitterTool(self.root).analyze("r", languages={"go"})
            )
        # The tool would print its usage and succeed for a module with no
        # packages; it is not run for one. The programs started before the
        # parse, for the packages the analysis then found.
        packages = {"": [".", "_examples/ex", "lib"], "broken": ["."], "sub": ["."]}
        self.assertEqual(spy.call_args.args[1], packages)
        self.assertEqual(go_callgraph.workspace_packages(self.root), packages)
        self.assertIsNotNone(returned[0])
        edges = sorted(
            (r.properties["callee"], r.target_match["qualified_name"])
            for r in output.relationships
            if r.type == "CALLS" and r.properties.get("rule_id") == GO_CALL_VTA
        )
        self.assertEqual(
            [(callee, target.split("::")[2]) for callee, target in edges],
            [
                ("f", "one"),
                ("i.M", "A.M"),
                ("s.Area", "Circle.Area"),
                ("s.Area", "Square.Area"),
                ("t.M", "A.M"),
                ("t.M", "C.M"),
            ],
        )
        properties = next(
            r.properties
            for r in output.relationships
            if r.properties.get("rule_id") == GO_CALL_VTA
        )
        self.assertEqual(
            (properties["producer"], properties["dispatch"]),
            ("callgraph@v0.53.0", "vta"),
        )
        metrics = output.metadata.custom_metrics["go_dynamic_calls"]
        self.assertEqual((metrics["sites"], metrics["edges"]), (5, 6))
        self.assertEqual(sorted(metrics["failed_packages"]), ["broken"])
        self.assertTrue(
            any("package broken not loaded" in w for w in output.metadata.warnings)
        )


# Functions kept in a slice and run later, as an HTTP client's response
# middleware: the call f(v) in the loop runs what Use appended.
MIDDLEWARE = """package main

type Client struct{ after []func(int) int }

func (c *Client) Use(f func(int) int) { c.after = append(c.after, f) }

func (c *Client) Do(v int) int {
	for _, f := range c.after {
		v = f(v)
	}
	return v
}

func double(v int) int { return v * 2 }

func inc(v int) int { return v + 1 }

func never(v int) int { return v }

func main() {
	c := &Client{}
	c.Use(double)
	c.Use(inc)
	c.Do(1)
}
"""


@unittest.skipUnless(GO_READY and _pinned(), "Install the pinned callgraph")
class FunctionValueTests(unittest.TestCase):
    def test_a_call_through_a_field_reaches_only_what_that_field_holds(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root)
        _write(
            root,
            {
                "go.mod": "module example.com/cb\n\ngo 1.21\n",
                "main.go": CALLBACK_FIELDS,
            },
        )
        calls, failures = dynamic_calls(root, {"": ["."]}, _pinned())
        self.assertEqual(failures, {})
        self.assertEqual(
            sorted((c.line, c.callee_name) for c in calls),
            [(15, "Remove"), (21, "create"), (21, "main$1"), (25, "only")],
        )

    def test_a_call_through_a_slice_of_functions_reaches_each_appended(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root)
        _write(
            root,
            {"go.mod": "module example.com/mw\n\ngo 1.21\n", "main.go": MIDDLEWARE},
        )
        output = asyncio.run(TreeSitterTool(root).analyze("r", languages={"go"}))
        edges = sorted(
            (
                r.source_match["qualified_name"].split("::")[2],
                r.properties["callee"],
                r.properties["line"],
                r.target_match["qualified_name"].split("::")[2],
            )
            for r in output.relationships
            if r.type == "CALLS" and r.properties.get("rule_id") == GO_CALL_VTA
        )
        # never is not appended, so no call reaches it.
        self.assertEqual(
            edges,
            [("Client.Do", "f", 9, "double"), ("Client.Do", "f", 9, "inc")],
        )


# Two fields holding functions of one type: VTA takes every slice of one
# element type as one value, but each field's calls run only what was
# stored in that field.
CALLBACK_FIELDS = """package main

type Notifier struct {
	deleted []func(int) error
	added   []func(int) error
	single  func(int) error
}

func (n *Notifier) OnDeleted(cb func(int) error) { n.deleted = append(n.deleted, cb) }

func (n *Notifier) OnAdded(cb func(int) error) { n.added = append(n.added, cb) }

func (n *Notifier) fireDeleted(id int) {
	for _, cb := range n.deleted {
		_ = cb(id)
	}
}

func (n *Notifier) fireAdded(id int) {
	for _, cb := range n.added {
		_ = cb(id)
	}
}

func (n *Notifier) fireSingle(id int) { _ = n.single(id) }

type Store struct{}

func (Store) Remove(int) error { return nil }

func create(int) error { return nil }

func only(int) error { return nil }

func main() {
	n := &Notifier{single: only}
	n.OnDeleted(Store{}.Remove)
	n.OnAdded(create)
	n.OnAdded(func(int) error { return nil })
	n.fireDeleted(1)
	n.fireAdded(2)
	n.fireSingle(3)
}
"""


# Wrappers calling each other in a cycle: A and B each embed an interface
# the other implements, and only A's leads on to C. The call in callB can
# reach B only.
WRAPPER_CYCLE = """package main

type P interface {
	M()
	p()
}

type Q interface{ M() }

type R interface {
	M()
	r()
}

type C struct{}

func (C) M() {}

type A struct{ Q }

func (A) p() {}

type B struct{ P }

func (B) r() {}

func callP(p P) { p.M() }

func callB(r R) { r.M() }

func main() {
	callP(A{C{}})
	callB(B{A{C{}}})
}
"""


@unittest.skipUnless(GO_READY and _pinned(), "go and the pinned call graph tool")
class WrapperCycleTests(unittest.TestCase):
    def test_a_call_through_a_cycle_of_wrappers_reaches_what_they_lead_to(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root)
        _write(
            root,
            {
                "go.mod": "module example.com/cycle\n\ngo 1.21\n",
                "main.go": WRAPPER_CYCLE,
            },
        )
        cache = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, cache)
        # Which wrapper was met first depended on map order, and the one met
        # second was kept as reaching nothing: run it a few times.
        for _ in range(4):
            with mock.patch.dict(os.environ, {"DEEPTHOUGHT_CACHE": cache}):
                shutil.rmtree(Path(cache) / "gocallgraph-results", ignore_errors=True)
                calls, failures = dynamic_calls(root, {"": ["."]}, _pinned())
            self.assertEqual(failures, {})
            self.assertEqual(
                sorted((c.line, c.callee_line, c.callee_name) for c in calls),
                [(27, 17, "M"), (29, 17, "M")],
            )


if __name__ == "__main__":
    unittest.main()


class CallgraphWorkersTest(unittest.TestCase):
    GB = go_callgraph.WORKER_MEMORY_BYTES

    def test_one_worker_per_cpu(self):
        self.assertEqual(go_callgraph.callgraph_workers({}, cpus=4), 4)

    def test_a_program_starts_while_memory_holds_it_and_the_others_growth(self):
        admits = go_callgraph.admits
        # Nothing running: its own share.
        self.assertTrue(admits(self.GB, []))
        self.assertFalse(admits(self.GB - 1, []))
        # A running program holding half its share may grow by the other half.
        self.assertTrue(admits(int(1.5 * self.GB), [self.GB // 2]))
        self.assertFalse(admits(int(1.5 * self.GB) - 1, [self.GB // 2]))
        # One at or past its share needs no more room; an unknown one its share.
        self.assertTrue(admits(self.GB, [2 * self.GB]))
        self.assertFalse(admits(int(1.5 * self.GB), [None]))
        # Free memory that cannot be read admits.
        self.assertTrue(admits(None, [None]))

    def test_workers_can_be_set(self):
        variable = go_callgraph.WORKERS_VARIABLE
        workers = go_callgraph.callgraph_workers
        self.assertEqual(workers({variable: "3"}, cpus=1), 3)
        for bad in ("0", "-1", "two"):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, variable):
                workers({variable: bad})


# A generic decorator wrapping two handlers: one declaration of
# logged[C].Handle runs as two instantiations, and each reaches only the
# handler of its own command type.
GENERIC_DECORATOR = """package main

type Handler[C any] interface{ Handle(c C) error }

type logged[C any] struct{ base Handler[C] }

func (d logged[C]) Handle(c C) error { return d.base.Handle(c) }

type Cancel struct{}
type Book struct{}

type cancelHandler struct{}

func (cancelHandler) Handle(Cancel) error { return nil }

type bookHandler struct{}

func (bookHandler) Handle(Book) error { return nil }

func main() {
	var cancel Handler[Cancel] = logged[Cancel]{base: cancelHandler{}}
	var book Handler[Book] = logged[Book]{base: bookHandler{}}
	_ = cancel.Handle(Cancel{})
	_ = book.Handle(Book{})
}
"""


@unittest.skipUnless(GO_READY and _pinned(), "Install the pinned callgraph")
class InstantiationTests(unittest.TestCase):
    def test_each_instantiation_reaches_only_its_own_handler(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root)
        _write(
            root,
            {
                "go.mod": "module example.com/gen\n\ngo 1.21\n",
                "main.go": GENERIC_DECORATOR,
            },
        )
        calls, failures = dynamic_calls(root, {"": ["."]}, _pinned())
        self.assertEqual(failures, {})
        self.assertEqual(
            sorted(
                (c.line, c.callee_line, c.caller_args, c.callee_args) for c in calls
            ),
            [
                (7, 14, "example.com/gen.Cancel", ""),
                (7, 18, "example.com/gen.Book", ""),
                (23, 7, "", "example.com/gen.Cancel"),
                (24, 7, "", "example.com/gen.Book"),
            ],
        )
        result = analyze_repository(root, repository_id="r", languages=("go",))
        instances = go_callgraph.dynamic_call_instances(result, calls)
        sites = {s.id: s for s in result.call_sites}
        names = {d.id: d.symbol for d in result.definitions}
        self.assertEqual(
            {
                (sites[site].line, names[target]): pairs
                for (site, target), pairs in instances.items()
            },
            {
                (7, "bookHandler.Handle"): ["example.com/gen.Book|"],
                (7, "cancelHandler.Handle"): ["example.com/gen.Cancel|"],
                (23, "logged.Handle"): ["|example.com/gen.Cancel"],
                (24, "logged.Handle"): ["|example.com/gen.Book"],
            },
        )
