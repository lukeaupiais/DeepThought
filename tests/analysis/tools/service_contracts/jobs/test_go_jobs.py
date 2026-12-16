"""Go job queues: asynq, machinery and Temporal task queues, read from
go/types facts."""

import asyncio
import importlib.util
import tempfile
import unittest
from pathlib import Path

from go_stubs import go_mod, go_stub_files, needs_go

from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool

READY = importlib.util.find_spec("tree_sitter") and importlib.util.find_spec(
    "tree_sitter_go"
)

ASYNQ_CLIENT = """package api

import "github.com/hibiken/asynq"

const TypeWelcome = "email:welcome"

func signup(c *asynq.Client) {
\tc.Enqueue(asynq.NewTask(TypeWelcome, nil))
}
"""

ASYNQ_WORKER = """package worker

import (
\t"context"

\t"github.com/hibiken/asynq"
)

func welcome(ctx context.Context, t *asynq.Task) error { return nil }

func mux() *asynq.ServeMux {
\tm := asynq.NewServeMux()
\tm.HandleFunc("email:welcome", welcome)
\treturn m
}
"""

MACHINERY = """package jobs

import (
\t"github.com/RichardKnop/machinery/v2"
\t"github.com/RichardKnop/machinery/v2/tasks"
)

func add(a, b int64) (int64, error) { return a + b, nil }

func register(s *machinery.Server) {
\ts.RegisterTask("add", add)
}

func send() *tasks.Signature {
\treturn &tasks.Signature{Name: "add"}
}
"""

TEMPORAL_STARTER = """package api

import (
\t"context"

\t"go.temporal.io/sdk/client"
\t"go.temporal.io/sdk/workflow"
)

const Orders = "orders-queue"

func Fulfil() error { return nil }

func start(c client.Client) {
\toptions := client.StartWorkflowOptions{ID: "o-1", TaskQueue: Orders}
\tc.ExecuteWorkflow(context.Background(), options, Fulfil)
}

func child() workflow.ActivityOptions {
\treturn workflow.ActivityOptions{TaskQueue: "billing-queue"}
}

func same() workflow.ChildWorkflowOptions {
\treturn workflow.ChildWorkflowOptions{}
}
"""

TEMPORAL_WORKER = """package main

import (
\t"go.temporal.io/sdk/client"
\t"go.temporal.io/sdk/worker"
)

func Fulfil() error { return nil }

func run(c client.Client) {
\tw := worker.New(c, "orders-queue", worker.Options{})
\tw.RegisterWorkflow(Fulfil)
}
"""

RIVER_ARGS = """package jobs

type SortArgs struct{ Strings []string }

func (SortArgs) Kind() string { return "sort" }

type MailArgs struct{}

func (a MailArgs) Kind() string { return "mail" }

// A constant method returning no text names nothing.
type Blank struct{}

func (Blank) Prefix() string { return "" }
"""

RIVER_WORKER = """package jobs

import (
\t"context"

\t"github.com/riverqueue/river"
)

type SortWorker struct{ river.WorkerDefaults[SortArgs] }

func (w *SortWorker) Work(ctx context.Context, job *river.Job[SortArgs]) error { return nil }

func Register(workers *river.Workers) {
\triver.AddWorker(workers, &SortWorker{})
}
"""

RIVER_CLIENT = """package api

import (
\t"context"

\t"github.com/riverqueue/river"

\t"rivermod/jobs"
)

func enqueue(ctx context.Context, c *river.Client[any], tx any) {
\tc.Insert(ctx, jobs.SortArgs{Strings: []string{"b", "a"}}, nil)
\tc.InsertTx(ctx, tx, jobs.MailArgs{}, &river.InsertOpts{})
\tc.InsertMany(ctx, []river.InsertManyParams{{Args: jobs.SortArgs{}}})
}

var periodic = []*river.PeriodicJob{
\triver.NewPeriodicJob(river.PeriodicInterval(60), func() (river.JobArgs, *river.InsertOpts) {
\t\treturn jobs.MailArgs{}, nil
\t}, nil),
\triver.NewPeriodicJob(river.PeriodicInterval(60), nextJob, nil),
}

func nextJob() (river.JobArgs, *river.InsertOpts) { return jobs.SortArgs{}, nil }
"""

# Same names without the libraries mean nothing.
PLAIN = """package plain

type mux struct{}

func (m *mux) HandleFunc(pattern string, f func()) {}
func NewTask(name string) {}

func run(m *mux) {
\tm.HandleFunc("email:welcome", nil)
\tNewTask("email:welcome")
}
"""

FILES = {
    **go_stub_files(),
    "api/go.mod": go_mod("api", "github.com/hibiken/asynq"),
    "api/signup.go": ASYNQ_CLIENT,
    "worker/go.mod": go_mod("worker", "github.com/hibiken/asynq"),
    "worker/mux.go": ASYNQ_WORKER,
    "jobs/go.mod": go_mod("jobs", "github.com/RichardKnop/machinery/v2"),
    "jobs/jobs.go": MACHINERY,
    "starter/go.mod": go_mod("starter", "go.temporal.io/sdk"),
    "starter/start.go": TEMPORAL_STARTER,
    "temporalworker/go.mod": go_mod("temporalworker", "go.temporal.io/sdk"),
    "temporalworker/main.go": TEMPORAL_WORKER,
    "rivermod/go.mod": go_mod("rivermod", "github.com/riverqueue/river"),
    "rivermod/jobs/args.go": RIVER_ARGS,
    "rivermod/jobs/worker.go": RIVER_WORKER,
    "rivermod/api/enqueue.go": RIVER_CLIENT,
    "plain/go.mod": "module plain\n",
    "plain/main.go": PLAIN,
}


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
@needs_go
class GoJobTests(unittest.TestCase):
    def test_edges(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, text in FILES.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            output = asyncio.run(ServiceContractTool(root).analyze("r"))
        edges = sorted(
            (
                r.target_match["qualified_name"].split("::")[-1],
                r.type,
                r.properties["client"],
                r.source_match["qualified_name"].split("::")[1],
                r.properties["line"],
            )
            for r in output.relationships
            if r.type in ("PUBLISHES", "CONSUMES")
        )
        self.assertEqual(
            edges,
            [
                ("add", "CONSUMES", "machinery", "jobs/jobs.go", 11),
                ("add", "PUBLISHES", "machinery", "jobs/jobs.go", 15),
                # An activity put on another task queue; a child workflow
                # without one stays on its parent's.
                ("billing-queue", "PUBLISHES", "temporal", "starter/start.go", 20),
                ("email:welcome", "CONSUMES", "asynq", "worker/mux.go", 13),
                ("email:welcome", "PUBLISHES", "asynq", "api/signup.go", 8),
                ("mail", "PUBLISHES", "river", "rivermod/api/enqueue.go", 13),
                ("mail", "PUBLISHES", "river", "rivermod/api/enqueue.go", 18),
                ("orders-queue", "CONSUMES", "temporal", "temporalworker/main.go", 11),
                ("orders-queue", "PUBLISHES", "temporal", "starter/start.go", 15),
                ("sort", "CONSUMES", "river", "rivermod/jobs/worker.go", 14),
                ("sort", "PUBLISHES", "river", "rivermod/api/enqueue.go", 12),
                ("sort", "PUBLISHES", "river", "rivermod/api/enqueue.go", 14),
            ],
        )


if __name__ == "__main__":
    unittest.main()
