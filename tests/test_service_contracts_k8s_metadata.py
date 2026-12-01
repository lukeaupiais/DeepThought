"""Kubernetes annotation and label keys Go code writes and reads
(service_contracts.k8s_metadata)."""

import asyncio
import importlib.util
from pathlib import Path
import tempfile
import unittest

from deepthought.analysis_tools import ServiceContractTool

READY = all(
    importlib.util.find_spec(name) for name in ("tree_sitter", "tree_sitter_go")
)

KEYS = """package kubernetes

const (
\tNetLimitAnnotation = "gitpod.io/netConnLimitPerMinute"
\tOwnerLabel         = "owner"
)
"""

MANAGER = """package manager

import k8s "example.test/kubernetes"

type Spec struct{ Limit bool }

type Meta struct {
\tAnnotations map[string]string
\tLabels      map[string]string
}

func annotate(spec Spec) map[string]string {
\tannotations := map[string]string{}
\tif spec.Limit {
\t\tannotations[k8s.NetLimitAnnotation] = "true"
\t}
\treturn annotations
}

func meta(owner string) Meta {
\treturn Meta{Labels: map[string]string{k8s.OwnerLabel: owner, "plain": "x"}}
}
"""

DAEMON = """package daemon

import "example.test/kubernetes"

type Pod struct{ Annotations, Labels map[string]string }

func limited(pod Pod) bool {
\t_, ok := pod.Annotations[kubernetes.NetLimitAnnotation]
\treturn ok
}

func owner(pod Pod) string { return pod.Labels["owner"] }

func other(m map[string]string) string { return m["owner"] }
"""


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
class MetadataKeyTests(unittest.TestCase):
    def test_writers_and_readers_meet_at_the_key(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, text in {
                "kubernetes/keys.go": KEYS,
                "manager/manager.go": MANAGER,
                "daemon/daemon.go": DAEMON,
            }.items():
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
        )
        self.assertEqual(
            edges,
            [
                (
                    "READS_METADATA",
                    "limited",
                    "k8s-annotation::gitpod.io/netConnLimitPerMinute",
                ),
                ("READS_METADATA", "owner", "k8s-label::owner"),
                (
                    "SETS_METADATA",
                    "annotate",
                    "k8s-annotation::gitpod.io/netConnLimitPerMinute",
                ),
                ("SETS_METADATA", "meta", "k8s-label::owner"),
                ("SETS_METADATA", "meta", "k8s-label::plain"),
            ],
        )


if __name__ == "__main__":
    unittest.main()
