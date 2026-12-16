"""Kubernetes annotation and label keys, and status condition types, that Go
code writes and reads, as the type checker resolves them (gofacts
metadataUses)."""

import asyncio
import tempfile
import unittest
from pathlib import Path

from go_stubs import go_mod, go_stub_files, needs_go

from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool

KEYS = """package keys

const (
\tLimitAnnotation = "example.io/limit"
\tOwnerLabel      = "owner"
)
"""

API = """package v1

import metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"

type ConditionType string

const (
\tConditionTimeout ConditionType = "Timeout"
\tConditionFailed  ConditionType = "Failed"
)

type WorkspaceStatus struct {
\tConditions []metav1.Condition `json:"conditions"`
\tPhases     []PhaseCondition   `json:"phases"`
}

// A condition type of the resource's own API package.
type PhaseCondition struct {
\tType   string `json:"type"`
\tStatus bool   `json:"status"`
}

type Workspace struct {
\tmetav1.TypeMeta   `json:",inline"`
\tmetav1.ObjectMeta `json:"metadata,omitempty"`
\tStatus            WorkspaceStatus `json:"status,omitempty"`
}
"""

MANAGER = """package manager

import (
\tv1 "example.test/ws/api/v1"
\t"example.test/ws/keys"
\tcorev1 "k8s.io/api/core/v1"
\t"k8s.io/apimachinery/pkg/api/meta"
\tmetav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
)

func annotate(pod *corev1.Pod, limit bool) {
\tif limit {
\t\tpod.Annotations[keys.LimitAnnotation] = "true"
\t}
}

func labelled(owner string) metav1.ObjectMeta {
\treturn metav1.ObjectMeta{Labels: map[string]string{keys.OwnerLabel: owner, "plain": "x"}}
}

func stored(obj *metav1.ObjectMeta) {
\tannotations := map[string]string{"example.io/stored": "1"}
\tobj.SetAnnotations(annotations)
}

func expire(ws *v1.Workspace) {
\tmeta.SetStatusCondition(&ws.Status.Conditions, metav1.Condition{Type: string(v1.ConditionTimeout)})
\tws.Status.Phases = append(ws.Status.Phases, v1.PhaseCondition{Type: "Ready", Status: true})
}

// Not a condition: a struct of a package that declares no object.
type Event struct {
\tType   string
\tStatus int
}

func event() Event { return Event{Type: "Started"} }
"""

DAEMON = """package daemon

import (
\tv1 "example.test/ws/api/v1"
\t"example.test/ws/keys"
\tcorev1 "k8s.io/api/core/v1"
\t"k8s.io/apimachinery/pkg/api/meta"
\tmetav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
)

func limited(pod corev1.Pod) bool {
\t_, ok := pod.Annotations[keys.LimitAnnotation]
\treturn ok
}

func owner(obj metav1.Object) string { return obj.GetLabels()["owner"] }

// Only named like metadata: not read.
type Meta struct{ Annotations map[string]string }

func named(m Meta, labels map[string]string) string {
\treturn m.Annotations["example.io/limit"] + labels["owner"]
}

func timedOut(ws v1.Workspace) bool {
\treturn meta.IsStatusConditionTrue(ws.Status.Conditions, string(v1.ConditionTimeout))
}

// Failed is never set: its reads are not kept.
func failed(ws v1.Workspace) bool {
\treturn meta.IsStatusConditionTrue(ws.Status.Conditions, string(v1.ConditionFailed))
}

func ready(ws v1.Workspace) bool {
\tfor _, c := range ws.Status.Phases {
\t\tif c.Type == "Ready" {
\t\t\treturn c.Status
\t\t}
\t}
\treturn false
}
"""


@needs_go
class MetadataKeyTests(unittest.TestCase):
    def test_writers_and_readers_meet_at_the_key(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            files = {
                **go_stub_files(),
                "ws/go.mod": go_mod(
                    "example.test/ws", "k8s.io/api", "k8s.io/apimachinery"
                ),
                "ws/keys/keys.go": KEYS,
                "ws/api/v1/types.go": API,
                "ws/manager/manager.go": MANAGER,
                "ws/daemon/daemon.go": DAEMON,
            }
            for name, text in files.items():
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text(text, encoding="utf-8")
            output = asyncio.run(
                ServiceContractTool(root).analyze("r", languages=["go"])
            )
        edges = sorted(
            (
                r.type,
                r.source_match["qualified_name"].split("::")[-2],
                r.target_match["qualified_name"].split("::", 1)[1],
            )
            for r in output.relationships
            if r.type in ("SETS_METADATA", "READS_METADATA")
            and r.source_match["qualified_name"].startswith("r::ws/")
        )
        self.assertEqual(
            edges,
            [
                ("READS_METADATA", "limited", "k8s-annotation::example.io/limit"),
                ("READS_METADATA", "owner", "k8s-label::owner"),
                ("READS_METADATA", "ready", "k8s-condition::Ready"),
                ("READS_METADATA", "timedOut", "k8s-condition::Timeout"),
                ("SETS_METADATA", "annotate", "k8s-annotation::example.io/limit"),
                ("SETS_METADATA", "expire", "k8s-condition::Ready"),
                ("SETS_METADATA", "expire", "k8s-condition::Timeout"),
                ("SETS_METADATA", "labelled", "k8s-label::owner"),
                ("SETS_METADATA", "labelled", "k8s-label::plain"),
                ("SETS_METADATA", "stored", "k8s-annotation::example.io/stored"),
            ],
        )
        constants = {
            n.properties["name"]: n.properties.get("constants")
            for n in output.nodes
            if "MetadataKey" in n.labels
        }
        self.assertEqual(constants["Timeout"], ["ConditionTimeout"])
        self.assertEqual(constants["example.io/limit"], ["LimitAnnotation"])
        self.assertIsNone(constants["plain"])


if __name__ == "__main__":
    unittest.main()
