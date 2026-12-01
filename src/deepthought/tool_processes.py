"""Running an analysis tool in a process of its own, forked from this one.

The tools after the first read only the workspace and the SCIP indexes the
run has already ingested, so each can run beside the others: a forked child
shares those indexes with this process (copy on write) and hands back its
output, pickled through a temporary file."""

import asyncio
import gc
import logging
import os
import pickle
import signal
import tempfile
import threading
import traceback

logger = logging.getLogger(__name__)

TOOL_PROCESSES_VARIABLE = "DEEPTHOUGHT_TOOL_PROCESSES"


def tool_processes(environ=None, cpus=None):
    """How many tools may run at once: ``$DEEPTHOUGHT_TOOL_PROCESSES`` when
    set (1 runs them one after another in this process), else one per CPU."""
    environ = os.environ if environ is None else environ
    configured = environ.get(TOOL_PROCESSES_VARIABLE)
    if configured:
        try:
            processes = int(configured)
        except ValueError:
            processes = 0
        if processes < 1:
            raise ValueError(
                f"{TOOL_PROCESSES_VARIABLE} must be a positive whole number"
            )
        return processes
    return max(1, cpus or os.cpu_count() or 1)


def _resident_bytes():
    try:
        with open("/proc/self/statm") as statm:
            return int(statm.read().split()[1]) * os.sysconf("SC_PAGE_SIZE")
    except (OSError, ValueError, IndexError):
        return None


def affordable_children(wanted, available=None, resident=None):
    """How many of ``wanted`` children memory holds: each may come to copy
    all of this process's resident memory (the indexes it shares), so one
    is started only while that much is still available."""
    if available is None:
        from .go_callgraph import available_memory

        available = available_memory()
    if resident is None:
        resident = _resident_bytes()
    if available is None or not resident:
        return wanted
    return max(0, min(wanted, available // resident))


class ToolProcessError(Exception):
    """A tool that raised in its own process, named by the original error's
    type so it is reported as it would have been here."""

    def __init__(self, kind, message):
        super().__init__(message)
        self.kind = kind


class ForkedAnalysis:
    def __init__(self, pid, path):
        self.pid, self.path, self.status = pid, path, None

    def result(self):
        """The tool's output; None when the process was stopped by a signal
        (the caller runs the tool again); raises what the tool raised."""
        try:
            if self.status is None:
                _, self.status = os.waitpid(self.pid, 0)
            if os.WIFSIGNALED(self.status):
                logger.warning(
                    "analysis process %d stopped by signal %d",
                    self.pid,
                    os.WTERMSIG(self.status),
                )
                return None
            try:
                with open(self.path, "rb") as stream:
                    kind, value = pickle.load(stream)
            except (OSError, EOFError, pickle.UnpicklingError) as error:
                raise RuntimeError(
                    "analysis process exited with status "
                    f"{os.waitstatus_to_exitcode(self.status)} and no output"
                ) from error
        finally:
            self._remove()
        if kind == "error":
            name, message, trace = value
            logger.error("analysis process %d failed:\n%s", self.pid, trace)
            raise ToolProcessError(name, message)
        return value

    def stop(self):
        if self.status is None:
            try:
                os.kill(self.pid, signal.SIGKILL)
                _, self.status = os.waitpid(self.pid, 0)
            except OSError:
                pass
        self._remove()

    def _remove(self):
        try:
            os.unlink(self.path)
        except OSError:
            pass


def fork_analysis(analyze):
    """Run ``analyze()`` (a coroutine function) in a forked child; returns
    a ForkedAnalysis to collect its result."""
    descriptor, path = tempfile.mkstemp(prefix="deepthought-tool-", suffix=".pickle")
    os.close(descriptor)
    # Objects that exist now are left alone by the collector, in the child
    # and here, so neither copies their pages by visiting them.
    gc.freeze()
    pid = os.fork()
    if pid:
        return ForkedAnalysis(pid, path)
    code = 0
    try:
        outcome = []

        def work():
            # A thread of its own: the event loop running in the thread that
            # forked is not this child's to run.
            try:
                outcome.append(("ok", asyncio.run(analyze())))
            except BaseException as error:
                outcome.append(
                    (
                        "error",
                        (type(error).__name__, str(error), traceback.format_exc()),
                    )
                )

        thread = threading.Thread(target=work)
        thread.start()
        thread.join()
        with open(path, "wb") as stream:
            pickle.dump(outcome[0], stream, protocol=pickle.HIGHEST_PROTOCOL)
    except BaseException:
        code = 1
    finally:
        os._exit(code)
