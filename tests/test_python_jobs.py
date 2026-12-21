"""Background jobs of Python task queues: the functions Celery, RQ and
Dramatiq run, and the calls that enqueue them, as the scip-python index names
them (service_contracts.python_jobs)."""

import importlib.util
import unittest

from deepthought.analysis.tools.service_contracts.jobs import python_jobs
from deepthought.analysis.tools.tree_sitter.syntax import make_parser

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_python"
)

TASKS = b"""from celery import Celery, shared_task
import dramatiq
from rq.decorators import job

app = Celery()

@app.task(name="mail.send")
def send(to):
    pass

@shared_task(bind=True)
def resize(self, image):
    pass

@dramatiq.actor
def notify(user):
    pass

@job("default")
def report(day):
    pass

def cleanup():
    pass

@other.task
def not_a_task():
    pass
"""

CALLS = b"""from tasks import app, send, resize, notify, report, cleanup, not_a_task
from rq import Queue

q = Queue()

def handle(image, user):
    send.delay("a@b")
    resize.apply_async((image,))
    notify.send(user)
    report.delay("monday")
    q.enqueue(cleanup)
    q.enqueue("tasks.archive")
    app.send_task("mail.send")
    not_a_task.delay()
    send.run("a@b")
"""

CELERY = "scip-python python celery 5.3.0 `celery.app.base`/Celery#{}()."
SHARED = "scip-python python celery 5.3.0 `celery.app`/shared_task()."
ACTOR = "scip-python python dramatiq 1.16.0 `dramatiq.actor`/actor()."
RQ_JOB = "scip-python python rq 1.16.0 `rq.decorators`/job#"
QUEUE = "scip-python python rq 1.16.0 `rq.queue`/Queue#{}()."
OWN = "scip-python python workspace 0 tasks/{}()."
OTHER = "scip-python python workspace 0 lib/task()."


class _Index:
    """A scip-python index: ``(file, token, occurrence)`` -> symbol, as
    references or as definitions, placed at the token's position."""

    def __init__(self, sources, references, definitions):
        self.at, self.defined_at = {}, {}
        for table, found in ((references, self.at), (definitions, self.defined_at)):
            for (file, token, nth, offset), symbol in table.items():
                line, column = self._position(sources[file], token, nth)
                found.setdefault((line, column + offset), set()).add((file, symbol))

    @staticmethod
    def _position(content, token, nth):
        start = -1
        for _ in range(nth + 1):
            start = content.index(token.encode(), start + 1)
        line = content.count(b"\n", 0, start) + 1
        column = start - (content.rfind(b"\n", 0, start) + 1)
        return line, column

    def _lookup(self, table, file, line, column):
        return tuple(sorted(s for f, s in table.get((line, column), ()) if f == file))

    def symbols(self, file, line, column):
        return self._lookup(self.at, file, line, column)

    def defined(self, file, line, column):
        return self._lookup(self.defined_at, file, line, column)


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
class PythonJobTests(unittest.TestCase):
    def setUp(self):
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        self.sources = {"tasks.py": TASKS, "calls.py": CALLS}
        self.trees = {
            f: make_parser("python", ".py").parse(c) for f, c in self.sources.items()
        }
        own = {
            name: OWN.format(name)
            for name in ("send", "resize", "notify", "report", "cleanup", "not_a_task")
        }
        # (file, text, occurrence, offset of the name in the text): symbol.
        references = {
            ("tasks.py", "@app.task", 0, 5): CELERY.format("task"),
            ("tasks.py", "@shared_task", 0, 1): SHARED,
            ("tasks.py", "dramatiq.actor", 0, 9): ACTOR,
            ("tasks.py", "@job", 0, 1): RQ_JOB,
            ("tasks.py", "@other.task", 0, 7): OTHER,
            ("calls.py", "q.enqueue", 0, 2): QUEUE.format("enqueue"),
            ("calls.py", "q.enqueue", 1, 2): QUEUE.format("enqueue"),
            ("calls.py", "app.send_task", 0, 4): CELERY.format("send_task"),
        }
        for name, symbol in own.items():
            if name == "cleanup":
                continue
            # The use in handle(), after the import.
            references[("calls.py", f"    {name}.", 0, 4)] = symbol
        references[("calls.py", "(cleanup)", 0, 1)] = own["cleanup"]
        definitions = {
            ("tasks.py", f"def {name}(", 0, 4): symbol for name, symbol in own.items()
        }
        self.index = _Index(self.sources, references, definitions)

    def jobs(self):
        found = {}
        for file in ("tasks.py", "calls.py"):
            found.update(
                python_jobs.declared_jobs(
                    file, self.trees[file], self.sources[file], self.index
                )
            )
        return found

    def test_declared_jobs_are_named_as_their_library_names_them(self):
        self.assertEqual(
            self.jobs(),
            {
                OWN.format("send"): ("celery", "mail.send"),
                OWN.format("resize"): ("celery", "tasks.resize"),
                OWN.format("notify"): ("dramatiq", "notify"),
                OWN.format("report"): ("rq", "tasks.report"),
                # Given to Queue.enqueue: any function is an RQ job.
                OWN.format("cleanup"): ("rq", "tasks.cleanup"),
            },
        )

    def endpoints(self, file):
        found, unread = python_jobs.endpoints(
            file, self.trees[file], self.sources[file], self.index, self.jobs(), "r", ()
        )
        return [(e.role, e.broker, e.destination, e.line) for e in found], unread

    def test_the_worker_runs_each_declared_job(self):
        found, unread = self.endpoints("tasks.py")
        self.assertEqual(
            found,
            [
                ("consume", "celery", "mail.send", 8),
                ("consume", "celery", "tasks.resize", 12),
                ("consume", "dramatiq", "notify", 16),
                ("consume", "rq", "tasks.report", 20),
                ("consume", "rq", "tasks.cleanup", 23),
            ],
        )
        self.assertEqual(unread, [])

    def test_enqueue_calls_name_the_job(self):
        found, unread = self.endpoints("calls.py")
        self.assertEqual(
            found,
            [
                ("publish", "celery", "mail.send", 7),
                ("publish", "celery", "tasks.resize", 8),
                ("publish", "dramatiq", "notify", 9),
                ("publish", "rq", "tasks.report", 10),
                ("publish", "rq", "tasks.cleanup", 11),
                ("publish", "rq", "tasks.archive", 12),
                ("publish", "celery", "mail.send", 13),
            ],
        )
        self.assertEqual(unread, [])

    def test_a_task_handed_to_a_helper_is_enqueued_where_it_is_called(self):
        # The helper enqueues whatever task it is given, here through a
        # closure and a second helper; its calls name the tasks.
        helper = b"""def _dispatch(task, args):
    task.apply_async(args)

def enqueue(task, args=()):
    def run():
        _dispatch(task, args)
    run()

def plain(value):
    value.delay()
"""
        uses = b"""from tasks import send, report
from helper import enqueue

enqueue(send, ("a@b",))
enqueue(report)
"""
        parser = make_parser("python", ".py")
        trees = {"helper.py": parser.parse(helper), "uses.py": parser.parse(uses)}
        sources = {**self.sources, "helper.py": helper, "uses.py": uses}
        index = _Index(
            sources,
            {
                ("uses.py", "send,", 1, 0): OWN.format("send"),
                ("uses.py", "report)", 0, 0): OWN.format("report"),
            },
            {},
        )

        def node(file, token, nth=0):
            content = sources[file]
            line, column = _Index._position(content, token, nth)
            return trees[file].root_node.descendant_for_point_range(
                (line - 1, column), (line - 1, column)
            )

        def arguments_of(file):
            def of(function, index):
                name = function.child_by_field_name("name").text.decode()
                if (file, name, index) == ("helper.py", "_dispatch", 0):
                    return [
                        (
                            "helper.py",
                            node("helper.py", "task, args)", 1),
                            "helper.py:6",
                        )
                    ]
                if (file, name, index) == ("helper.py", "enqueue", 0):
                    return [
                        ("uses.py", node("uses.py", "send,", 1), "uses.py:4"),
                        ("uses.py", node("uses.py", "report)"), "uses.py:5"),
                    ]
                return []

            of.func = lambda caller, function, index: arguments_of(caller)(
                function, index
            )
            return of

        index.at.update(self.index.at)
        found, _ = python_jobs.endpoints(
            "helper.py",
            trees["helper.py"],
            helper,
            index,
            self.jobs(),
            "r",
            (),
            arguments_of=arguments_of("helper.py"),
        )
        self.assertEqual(
            sorted((e.role, e.broker, e.destination, e.line) for e in found),
            [("publish", "celery", "mail.send", 2)],
        )

    def test_a_task_scip_python_names_after_its_type_keeps_its_module(self):
        # scip-python names some decorated functions after the decorator's
        # return type; the module is then the file's own.
        quirk = "scip-python python workspace 0 `celery.app.task`/resize#"
        for table in (self.index.at, self.index.defined_at):
            for found in table.values():
                if ("tasks.py", OWN.format("resize")) in found:
                    found.discard(("tasks.py", OWN.format("resize")))
                    found.add(("tasks.py", quirk))
                if ("calls.py", OWN.format("resize")) in found:
                    found.discard(("calls.py", OWN.format("resize")))
                    found.add(("calls.py", quirk))
        self.assertEqual(self.jobs()[quirk], ("celery", "tasks.resize"))
        self.assertIn(
            ("publish", "celery", "tasks.resize", 8), self.endpoints("calls.py")[0]
        )

    def test_file_modules(self):
        self.assertEqual(
            python_jobs.file_module("src/app/jobs.py", (".", "src")), "app.jobs"
        )
        self.assertEqual(python_jobs.file_module("app/__init__.py", (".",)), "app")
        self.assertIsNone(python_jobs.file_module("app/jobs.py", ("src",)))

    def test_function_names(self):
        self.assertEqual(
            python_jobs.function_name(
                "scip-python python app 1.0 `app.jobs.mail`/send()."
            ),
            ("app.jobs.mail", "send"),
        )
        self.assertEqual(
            python_jobs.function_name("scip-python python app 1.0 jobs/send()."),
            ("jobs", "send"),
        )
        self.assertIsNone(
            python_jobs.function_name(
                "scip-python python app 1.0 `app.jobs`/Mailer#send()."
            )
        )


HUEY_TASKS = b"""from huey import RedisHuey, crontab
from huey.contrib.djhuey import db_task

huey = RedisHuey()

@huey.task(name="mail")
def send(to):
    pass

@huey.periodic_task(crontab(minute="0"))
def nightly():
    pass

@db_task()
def resize(image):
    pass

def plain():
    pass
"""

HUEY_CALLS = b"""from jobs import send, resize, plain

def handle(image):
    send("a@b")
    resize.schedule((image,), delay=10)
    send.call_local("a@b")
    plain()
"""

HUEY = "scip-python python huey 2.5.0 `huey.api`/Huey#{}()."
DJHUEY = "scip-python python huey 2.5.0 `huey.contrib.djhuey`/db_task()."
HUEY_OWN = "scip-python python workspace 0 jobs/{}()."


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
class HueyTests(unittest.TestCase):
    def setUp(self):
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        self.sources = {"jobs.py": HUEY_TASKS, "calls.py": HUEY_CALLS}
        self.trees = {
            f: make_parser("python", ".py").parse(c) for f, c in self.sources.items()
        }
        own = {n: HUEY_OWN.format(n) for n in ("send", "nightly", "resize", "plain")}
        references = {
            ("jobs.py", "@huey.task", 0, 6): HUEY.format("task"),
            ("jobs.py", "@huey.periodic_task", 0, 6): HUEY.format("periodic_task"),
            ("jobs.py", "@db_task", 0, 1): DJHUEY,
            ("calls.py", "    send(", 0, 4): own["send"],
            ("calls.py", "    resize.", 0, 4): own["resize"],
            ("calls.py", "    send.", 0, 4): own["send"],
            ("calls.py", "    plain(", 0, 4): own["plain"],
        }
        definitions = {
            ("jobs.py", f"def {n}(", 0, 4): symbol for n, symbol in own.items()
        }
        self.index = _Index(self.sources, references, definitions)

    def jobs(self):
        found = {}
        for file in self.sources:
            found.update(
                python_jobs.declared_jobs(
                    file, self.trees[file], self.sources[file], self.index
                )
            )
        return found

    def test_tasks_are_named_by_module_and_name(self):
        self.assertEqual(
            self.jobs(),
            {
                HUEY_OWN.format("send"): ("huey", "jobs.mail"),
                HUEY_OWN.format("nightly"): ("huey", "jobs.nightly"),
                HUEY_OWN.format("resize"): ("huey", "jobs.resize"),
            },
        )

    def test_calling_a_task_enqueues_it(self):
        found, unread = python_jobs.endpoints(
            "calls.py",
            self.trees["calls.py"],
            self.sources["calls.py"],
            self.index,
            self.jobs(),
            "r",
            (),
        )
        # call_local runs the task here; a plain function is no task.
        self.assertEqual(
            [(e.role, e.broker, e.destination, e.line) for e in found],
            [
                ("publish", "huey", "jobs.mail", 4),
                ("publish", "huey", "jobs.resize", 5),
            ],
        )
        self.assertEqual(unread, [])


ARQ_WORKER = b"""from arq.connections import RedisSettings
from arq.worker import Worker, func

async def send_mail(ctx, to):
    pass

async def resize(ctx, image):
    pass

async def nightly(ctx):
    pass

async def helper(ctx):
    pass

class WorkerSettings:
    functions = [send_mail, func(resize, name="images.resize")]
    redis_settings = RedisSettings()

class NotArq:
    functions = [helper]

def build():
    return Worker(functions=[nightly])
"""

ARQ_API = b"""from arq.connections import ArqRedis

async def signup(redis: ArqRedis, to):
    await redis.enqueue_job("send_mail", to)
    await redis.enqueue_job(function="images.resize")

async def enqueue(redis: ArqRedis, name, *args):
    await redis.enqueue_job(name, *args)
"""

ARQ = "scip-python python arq 0.26.3 `arq.{}`/{}"
ARQ_OWN = "scip-python python workspace 0 worker/{}()."


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
class ArqJobTests(unittest.TestCase):
    def setUp(self):
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        self.sources = {"worker.py": ARQ_WORKER, "api.py": ARQ_API}
        self.trees = {
            f: make_parser("python", ".py").parse(c) for f, c in self.sources.items()
        }
        own = {
            n: ARQ_OWN.format(n) for n in ("send_mail", "resize", "nightly", "helper")
        }
        references = {
            ("worker.py", "func(resize", 0, 0): ARQ.format("worker", "func()."),
            ("worker.py", "(resize", 0, 1): own["resize"],
            ("worker.py", "[send_mail", 0, 1): own["send_mail"],
            ("worker.py", "[helper", 0, 1): own["helper"],
            ("worker.py", "[nightly", 0, 1): own["nightly"],
            ("worker.py", "RedisSettings()", 0, 0): ARQ.format(
                "connections", "RedisSettings#"
            ),
            ("worker.py", "functions=", 0, 0): ARQ.format(
                "worker", "Worker#__init__().(functions)"
            ),
        }
        for nth in range(3):
            references[("api.py", "enqueue_job", nth, 0)] = ARQ.format(
                "connections", "ArqRedis#enqueue_job()."
            )
        definitions = {
            ("worker.py", f"def {name}(", 0, 4): symbol for name, symbol in own.items()
        }
        self.index = _Index(self.sources, references, definitions)

    def jobs(self):
        found = {}
        for file in ("worker.py", "api.py"):
            found.update(
                python_jobs.declared_jobs(
                    file, self.trees[file], self.sources[file], self.index
                )
            )
        return found

    def test_the_functions_a_worker_is_given_are_jobs(self):
        self.assertEqual(
            self.jobs(),
            {
                ARQ_OWN.format("send_mail"): ("arq", "send_mail"),
                ARQ_OWN.format("resize"): ("arq", "images.resize"),
                ARQ_OWN.format("nightly"): ("arq", "nightly"),
                # A functions list of a class that does not reference arq
                # is not a worker's.
            },
        )

    def test_enqueue_job_names_the_job_and_follows_callers(self):
        calls = []

        def calls_of(function):
            calls.append(function)
            return [({1: "send_mail"}, "svc.py:4"), ({1: "other"}, "svc.py:9")]

        found, unread = python_jobs.endpoints(
            "api.py",
            self.trees["api.py"],
            ARQ_API,
            self.index,
            self.jobs(),
            "r",
            (),
            calls_of=calls_of,
        )
        self.assertEqual(
            [(e.role, e.broker, e.destination, e.line, e.argument_from) for e in found],
            [
                ("publish", "arq", "send_mail", 4, ()),
                ("publish", "arq", "images.resize", 5, ()),
                ("publish", "arq", "other", 8, ("svc.py:9",)),
                ("publish", "arq", "send_mail", 8, ("svc.py:4",)),
            ],
        )
        self.assertEqual(unread, [])


TASKIQ_BROKER = b"""from taskiq_redis import ListQueueBroker

broker = ListQueueBroker(url="redis://x")

@broker.task
async def plain(x):
    pass

@broker.task("named.one")
async def named(x):
    pass

@broker.task(task_name="kw.two", retry_on_error=True)
async def kw(x):
    pass

async def registered(x):
    pass

broker.register_task(registered, task_name="reg")
"""

TASKIQ_APP = b"""from taskiq.kicker import AsyncKicker
from broker import broker, plain, named, kw

async def go():
    await plain.kiq(1)
    await named.kicker().with_labels(a=1).kiq(2)
    await kw.schedule_by_time(None, None, 3)
    await AsyncKicker("named.one", broker, {}).kiq(1)

async def by_name(task_name):
    await AsyncKicker(task_name, broker, {}).kiq()
"""

TASKIQ = "scip-python python taskiq 0.11.20 `taskiq.{}`/{}"
TASKIQ_OWN = "scip-python python workspace 0 broker/{}()."


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
class TaskiqJobTests(unittest.TestCase):
    def setUp(self):
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        self.sources = {"broker.py": TASKIQ_BROKER, "app.py": TASKIQ_APP}
        self.trees = {
            f: make_parser("python", ".py").parse(c) for f, c in self.sources.items()
        }
        own = {n: TASKIQ_OWN.format(n) for n in ("plain", "named", "kw", "registered")}
        task = TASKIQ.format("abc.broker", "AsyncBroker#task().")
        references = {("broker.py", "broker.task", nth, 7): task for nth in range(3)}
        references[("broker.py", "register_task", 0, 0)] = TASKIQ.format(
            "abc.broker", "AsyncBroker#register_task()."
        )
        references[("broker.py", "(registered", 0, 1)] = own["registered"]
        for name in ("plain", "named", "kw"):
            references[("app.py", f"    await {name}.", 0, 10)] = own[name]
        for nth in range(2):
            references[("app.py", "AsyncKicker(", nth, 0)] = TASKIQ.format(
                "kicker", "AsyncKicker#"
            )
        definitions = {
            ("broker.py", f"def {name}(", 0, 4): symbol for name, symbol in own.items()
        }
        self.index = _Index(self.sources, references, definitions)

    def jobs(self):
        found = {}
        for file in ("broker.py", "app.py"):
            found.update(
                python_jobs.declared_jobs(
                    file, self.trees[file], self.sources[file], self.index
                )
            )
        return found

    def test_tasks_are_named_as_taskiq_names_them(self):
        self.assertEqual(
            self.jobs(),
            {
                TASKIQ_OWN.format("plain"): ("taskiq", "broker:plain"),
                TASKIQ_OWN.format("named"): ("taskiq", "named.one"),
                TASKIQ_OWN.format("kw"): ("taskiq", "kw.two"),
                TASKIQ_OWN.format("registered"): ("taskiq", "reg"),
            },
        )

    def test_kiq_kicker_schedules_and_kickers_by_name(self):
        def calls_of(function):
            return [({0: "broker:plain"}, "svc.py:3")]

        found, unread = python_jobs.endpoints(
            "app.py",
            self.trees["app.py"],
            TASKIQ_APP,
            self.index,
            self.jobs(),
            "r",
            (),
            calls_of=calls_of,
        )
        self.assertEqual(
            [(e.destination, e.line) for e in found if e.role == "publish"],
            [
                ("broker:plain", 5),
                ("named.one", 6),
                ("kw.two", 7),
                ("named.one", 8),
                ("broker:plain", 11),
            ],
        )
        self.assertEqual(unread, [])


PROCRASTINATE = b"""from procrastinate import App

app = App(connector=None)

@app.task(queue="builds")
def build(x):
    pass

@app.task(name="named.one")
async def named(x):
    pass

def go():
    build.defer(x=1)
    named.configure(lock="a").defer(x=2)
    app.configure_task(name="named.one").defer(x=3)
"""

SAQ = b"""from saq import Queue, Worker

queue = Queue.from_url("redis://localhost")

async def resize(ctx):
    pass

async def mail(ctx):
    pass

async def other(ctx):
    pass

settings = {"queue": queue, "functions": [resize, ("send.mail", mail)]}

async def go():
    await queue.enqueue("resize", image=1)
    await queue.apply("send.mail")

def worker():
    return Worker(queue, functions=[other])
"""

PROC = "scip-python python procrastinate 3.5.2 `procrastinate.{}`/{}"
SAQ_PKG = "scip-python python saq 0.22.5 `saq.{}`/{}"


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
class ProcrastinateAndSaqTests(unittest.TestCase):
    def setUp(self):
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        self.sources = {"tasks.py": PROCRASTINATE, "sq.py": SAQ}
        self.trees = {
            f: make_parser("python", ".py").parse(c) for f, c in self.sources.items()
        }
        own = {
            n: f"scip-python python workspace 0 tasks/{n}()."
            for n in ("build", "named")
        }
        own.update(
            {
                n: f"scip-python python workspace 0 sq/{n}()."
                for n in ("resize", "mail", "other")
            }
        )
        task = PROC.format("blueprints", "Blueprint#task().")
        references = {
            ("tasks.py", "app.task", 0, 4): task,
            ("tasks.py", "app.task", 1, 4): task,
            ("tasks.py", "build.defer", 0, 0): own["build"],
            ("tasks.py", "named.configure", 0, 0): own["named"],
            ("tasks.py", "configure_task", 0, 0): PROC.format(
                "app", "App#configure_task()."
            ),
            ("sq.py", "Queue.from_url", 0, 0): SAQ_PKG.format("queue.base", "Queue#"),
            ("sq.py", "[resize", 0, 1): own["resize"],
            ("sq.py", ", mail)", 0, 2): own["mail"],
            ("sq.py", "[other]", 0, 1): own["other"],
            ("sq.py", "Worker(queue", 0, 0): SAQ_PKG.format("worker", "Worker#"),
            ("sq.py", "enqueue(", 0, 0): SAQ_PKG.format(
                "queue.base", "Queue#enqueue()."
            ),
            ("sq.py", "apply(", 0, 0): SAQ_PKG.format("queue.base", "Queue#apply()."),
        }
        definitions = {
            (file, f"def {name}(", 0, 4): symbol
            for name, symbol in own.items()
            for file in ("tasks.py" if "tasks/" in symbol else "sq.py",)
        }
        self.index = _Index(self.sources, references, definitions)

    def jobs(self):
        found = {}
        for file in self.sources:
            found.update(
                python_jobs.declared_jobs(
                    file, self.trees[file], self.sources[file], self.index
                )
            )
        return found

    def test_jobs(self):
        self.assertEqual(
            sorted(self.jobs().values()),
            [
                ("procrastinate", "named.one"),
                ("procrastinate", "tasks.build"),
                ("saq", "other"),
                ("saq", "resize"),
                ("saq", "send.mail"),
            ],
        )

    def test_enqueues(self):
        jobs = self.jobs()
        found = []
        for file in self.sources:
            found += python_jobs.endpoints(
                file, self.trees[file], self.sources[file], self.index, jobs, "r", ()
            )[0]
        self.assertEqual(
            sorted(
                (e.broker, e.destination, e.line) for e in found if e.role == "publish"
            ),
            [
                ("procrastinate", "named.one", 15),
                ("procrastinate", "named.one", 16),
                ("procrastinate", "tasks.build", 14),
                ("saq", "resize", 17),
                ("saq", "send.mail", 18),
            ],
        )


if __name__ == "__main__":
    unittest.main()


CELERY_APP = b"""from celery import Celery

app = Celery("proj")
app.config_from_object("django.conf:settings", namespace="TASKS")
app.conf.beat_schedule = {
    "nightly": {"task": "proj.reports.nightly", "schedule": 3600},
}
app.conf.update(beat_schedule={"sweep": {"task": "proj.sweep"}})
"""

SETTINGS = b"""from celery.schedules import crontab

TASKS_BEAT_SCHEDULE = {
    "fetch": {"task": "mail.fetch", "schedule": crontab()},
    "dynamic": {"task": task_name(), "schedule": 60},
}
TASKS_BEAT_SCHEDULE["backup"] = {"task": "ops.backup", "schedule": crontab()}

class Production:
    CELERYBEAT_SCHEDULE = {"old": {"task": "old.style"}}

CELERY_BEAT_SCHEDULE = {"ignored": {"task": "not.this.namespace"}}

def build():
    beat_schedule = {"local": {"task": "not.a.setting"}}
    return beat_schedule

beat_schedule = build()
"""


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
class CeleryBeatTests(unittest.TestCase):
    def setUp(self):
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        self.sources = {"proj/celery.py": CELERY_APP, "proj/settings.py": SETTINGS}
        self.trees = {
            f: make_parser("python", ".py").parse(c) for f, c in self.sources.items()
        }
        references = {
            ("proj/celery.py", "app.config_from_object", 0, 4): CELERY.format(
                "config_from_object"
            ),
            ("proj/celery.py", "app.conf.beat", 0, 4): CELERY.format("conf"),
            ("proj/celery.py", "app.conf.update", 0, 4): CELERY.format("conf"),
        }
        self.index = _Index(self.sources, references, {})

    def endpoints(self, file):
        beat = set(python_jobs.BEAT_SETTINGS)
        for name in self.sources:
            beat |= python_jobs.beat_settings(
                name, self.trees[name], self.sources[name], self.index
            )
        found, unread = python_jobs.endpoints(
            file,
            self.trees[file],
            self.sources[file],
            self.index,
            {},
            "repo",
            [],
            beat=beat,
        )
        return (
            [(e.role, e.broker, e.destination, e.client, e.line) for e in found],
            [(u.line, u.role, u.reason) for u in unread],
        )

    def test_the_namespace_names_the_setting(self):
        found, unread = self.endpoints("proj/settings.py")
        self.assertEqual(
            sorted(found),
            [
                ("publish", "celery", "mail.fetch", "celery-beat", 4),
                ("publish", "celery", "old.style", "celery-beat", 10),
                ("publish", "celery", "ops.backup", "celery-beat", 7),
            ],
        )
        # The task named at run time, and a schedule built at run time.
        self.assertEqual(
            sorted(unread),
            [
                (5, "publish", "destination_not_literal"),
                (18, "publish", "destination_not_literal"),
            ],
        )

    def test_the_apps_conf(self):
        found, unread = self.endpoints("proj/celery.py")
        self.assertEqual(
            found,
            [
                ("publish", "celery", "proj.reports.nightly", "celery-beat", 6),
                ("publish", "celery", "proj.sweep", "celery-beat", 8),
            ],
        )
        self.assertEqual(unread, [])


DQ_TASKS = b"""def send_mail(to):
    pass

def archive(path):
    pass

def after(task):
    pass

def nightly():
    pass
"""

DQ_CALLS = b"""from django_q.tasks import async_task, schedule
from django_q.models import Schedule
from app.tasks import send_mail, after

def handle(to, func):
    async_task(send_mail, to, hook="app.tasks.after")
    schedule("app.tasks.archive", "/tmp", schedule_type="O")
    Schedule.objects.create(func="app.tasks.nightly", schedule_type="D")
    Schedule.objects.update_or_create(name="n", defaults={"func": "app.tasks.nightly"})
    async_task(func)
    Other.objects.create(func="not.a.schedule")
"""

DQ = "scip-python python django-q2 1.7.4 `django_q.tasks`/{}()."
DQ_SCHEDULE = "scip-python python django-q2 1.7.4 `django_q.models`/Schedule#"
APP = "scip-python python workspace 0 `app.tasks`/{}()."


class _Definition:
    def __init__(self, symbol):
        self.symbol = symbol


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
class DjangoQTests(unittest.TestCase):
    def setUp(self):
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        self.sources = {"app/tasks.py": DQ_TASKS, "app/views.py": DQ_CALLS}
        self.trees = {
            f: make_parser("python", ".py").parse(c) for f, c in self.sources.items()
        }
        references = {
            ("app/views.py", "async_task(send", 0, 0): DQ.format("async_task"),
            ("app/views.py", "(send_mail,", 0, 1): APP.format("send_mail"),
            ("app/views.py", "    schedule(", 0, 4): DQ.format("schedule"),
            ("app/views.py", "Schedule.objects.create", 0, 0): DQ_SCHEDULE,
            ("app/views.py", "Schedule.objects.update", 0, 0): DQ_SCHEDULE,
            ("app/views.py", "async_task(func)", 0, 0): DQ.format("async_task"),
        }
        definitions = {
            ("app/tasks.py", f"def {name}(", 0, 4): APP.format(name)
            for name in ("send_mail", "archive", "after", "nightly")
        }
        self.index = _Index(self.sources, references, definitions)

    def jobs(self):
        found, names = {}, set()
        for file, tree in self.trees.items():
            found.update(
                python_jobs.declared_jobs(file, tree, self.sources[file], self.index)
            )
            names |= python_jobs.dotted_names(
                file, tree, self.sources[file], self.index
            )
        definitions = [
            _Definition(APP.format(n))
            for n in ("send_mail", "archive", "after", "nightly")
        ]
        for symbol, job in python_jobs.dotted_jobs(definitions, names).items():
            found.setdefault(symbol, job)
        return found

    def endpoints(self, file):
        found, unread = python_jobs.endpoints(
            file, self.trees[file], self.sources[file], self.index, self.jobs(), "r", ()
        )
        return (
            sorted((e.role, e.broker, e.destination, e.line) for e in found),
            [(u.line, u.role, u.reason) for u in unread],
        )

    def test_every_function_given_or_named_is_a_job(self):
        self.assertEqual(
            self.endpoints("app/tasks.py")[0],
            [
                ("consume", "django-q", "app.tasks.after", 7),
                ("consume", "django-q", "app.tasks.archive", 4),
                ("consume", "django-q", "app.tasks.nightly", 10),
                ("consume", "django-q", "app.tasks.send_mail", 1),
            ],
        )

    def test_calls_and_schedule_rows_enqueue(self):
        found, unread = self.endpoints("app/views.py")
        self.assertEqual(
            found,
            [
                ("publish", "django-q", "app.tasks.after", 6),
                ("publish", "django-q", "app.tasks.archive", 7),
                ("publish", "django-q", "app.tasks.nightly", 8),
                ("publish", "django-q", "app.tasks.nightly", 9),
                ("publish", "django-q", "app.tasks.send_mail", 6),
            ],
        )
        # A function passed in by the caller.
        self.assertEqual(unread, [(10, "publish", "destination_not_literal")])

    def test_a_function_a_module_imports_is_named_by_that_module_too(self):
        from deepthought.analysis.tools.tree_sitter.syntax import make_parser

        reexport = b"from .tasks import archive as cleanup\n\ndef own():\n    pass\n"
        tree = make_parser("python", ".py").parse(reexport)
        index = _Index(
            {"app/jobs.py": reexport},
            {("app/jobs.py", "archive", 0, 0): APP.format("archive")},
            {
                ("app/jobs.py", "def own(", 0, 4): "scip-python python workspace 0 "
                "`app.jobs`/own()."
            },
        )
        imported = python_jobs.imported_functions("app/jobs.py", tree, reexport, index)
        self.assertEqual(imported, {"app.jobs.cleanup": APP.format("archive")})
        self.assertEqual(
            python_jobs.dotted_jobs([], {("django-q", "app.jobs.cleanup")}, imported),
            {APP.format("archive"): ("django-q", "app.jobs.cleanup")},
        )
