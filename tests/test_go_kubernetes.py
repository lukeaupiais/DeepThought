"""Kubernetes objects a Go program builds (gofacts "k8s_object" facts,
deployments.go_kubernetes, and the components they become)."""

from pathlib import Path
import tempfile
import unittest

from deepthought.analysis.tools.components import deployments
from deepthought.analysis.tools.components.manifests import scan_components
from deepthought.analysis.tools.components.deploy_facts import PLACEHOLDER
from go_stubs import go_mod, go_stub_files, needs_go

INSTALLER = """package main

import (
\t"fmt"
\t"os"

\tappsv1 "k8s.io/api/apps/v1"
\tcorev1 "k8s.io/api/core/v1"
\tmetav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
)

const Component = "server"

func merge(envs ...[]corev1.EnvVar) (res []corev1.EnvVar) {
\tfor _, e := range envs {
\t\tres = append(res, e...)
\t}
\treturn
}

func service(name string, port int32) func() []interface{} {
\treturn func() []interface{} {
\t\treturn []interface{}{&corev1.Service{
\t\t\tObjectMeta: metav1.ObjectMeta{Name: name},
\t\t\tSpec: corev1.ServiceSpec{
\t\t\t\tSelector: map[string]string{"component": name},
\t\t\t\tPorts:    []corev1.ServicePort{{Name: "http", Port: port}},
\t\t\t},
\t\t}}
\t}
}

func deployment(namespace string) *appsv1.Deployment {
\tvars := merge([]corev1.EnvVar{{
\t\tName:  "REDIS_HOST",
\t\tValue: fmt.Sprintf("%s.%s.svc.cluster.local", "redis", "default"),
\t}})
\tvars = append(vars, corev1.EnvVar{Name: "MODE", Value: os.Getenv("MODE")})
\tlabels := map[string]string{"component": Component}
\treturn &appsv1.Deployment{
\t\tObjectMeta: metav1.ObjectMeta{Name: Component, Namespace: namespace},
\t\tSpec: appsv1.DeploymentSpec{
\t\t\tSelector: &metav1.LabelSelector{MatchLabels: labels},
\t\t\tTemplate: corev1.PodTemplateSpec{
\t\t\t\tObjectMeta: metav1.ObjectMeta{Labels: labels},
\t\t\t\tSpec: corev1.PodSpec{Containers: []corev1.Container{{
\t\t\t\t\tName:  Component,
\t\t\t\t\tImage: "registry.test/" + Component + ":" + os.Getenv("TAG"),
\t\t\t\t\tEnv:   vars,
\t\t\t\t}}},
\t\t\t},
\t\t},
\t}
}

func main() {
\tobjects := []func() []interface{}{service(Component, 8080), service("redis", 6379)}
\tfmt.Println(objects, deployment(os.Args[1]))
}
"""


@needs_go
def _line(text, start=0):
    """The 1-based line of INSTALLER where ``text`` first occurs."""
    return INSTALLER[: INSTALLER.index(text, start)].count("\n") + 1


class GoKubernetesTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        files = {
            **go_stub_files(),
            "installer/go.mod": go_mod(
                "example.test/installer", "k8s.io/api", "k8s.io/apimachinery"
            ),
            "installer/main.go": INSTALLER,
        }
        for path, text in files.items():
            (self.root / path).parent.mkdir(parents=True, exist_ok=True)
            (self.root / path).write_text(text)

    def test_reads_objects_from_typed_literals_and_helper_calls(self):
        found, diagnostics = deployments.go_kubernetes(self.root)
        self.assertEqual(diagnostics, [])
        items = found["installer/go.mod"]
        documents = {(d["kind"], d["metadata"]["name"]): (item, d) for item, d in items}
        self.assertEqual(
            sorted(documents),
            [("Deployment", "server"), ("Service", "redis"), ("Service", "server")],
        )
        item, deployment = documents[("Deployment", "server")]
        self.assertEqual(
            (item.file, item.line, item.literal),
            ("installer/main.go", _line("&appsv1.Deployment{"), ""),
        )
        self.assertEqual(deployment["apiVersion"], "apps/v1")
        # The namespace is a parameter: left out.
        self.assertNotIn("namespace", deployment["metadata"])
        container = deployment["spec"]["template"]["spec"]["containers"][0]
        self.assertEqual(container["name"], "server")
        self.assertEqual(container["image"], "registry.test/server:" + PLACEHOLDER)
        self.assertEqual(
            container["env"],
            [
                {"name": "REDIS_HOST", "value": "redis.default.svc.cluster.local"},
                {"name": "MODE", "value": PLACEHOLDER},
            ],
        )
        item, service = documents[("Service", "redis")]
        # Given where the helper is called, which names it.
        self.assertEqual(
            (item.file, item.line), ("installer/main.go", _line('service("redis"'))
        )
        # A helper's closure writes the literal.
        self.assertTrue(
            item.literal.startswith(f"installer/main.go:{_line('&corev1.Service{')}:")
        )
        self.assertEqual(service["spec"]["selector"], {"component": "redis"})
        self.assertEqual(service["spec"]["ports"], [{"name": "http", "port": 6379}])

    def test_objects_become_workloads_services_and_references(self):
        scan = scan_components(self.root)
        kinds = sorted(
            (c.kind, c.name)
            for c in scan.components
            if c.manifest == "installer/go.mod" and c.kind.startswith("k8s_")
        )
        self.assertEqual(
            kinds,
            [
                ("k8s_service", "Service/redis"),
                ("k8s_service", "Service/server"),
                ("k8s_workload", "Deployment/server"),
            ],
        )
        setting = next(s for s in scan.settings if s.name == "REDIS_HOST")
        self.assertEqual(setting.rule, "go-kubernetes-env")
        self.assertEqual(
            [(p.file, p.line) for p in setting.name_at],
            [("installer/main.go", _line("&appsv1.Deployment{"))],
        )
        self.assertEqual(
            [(r.setting.name, r.target[2]) for r in scan.references],
            [("REDIS_HOST", "Service/redis")],
        )


if __name__ == "__main__":
    unittest.main()


GROUPS = {
    "groups/go.mod": go_mod("example.test/groups", "k8s.io/api", "k8s.io/apimachinery"),
    # A custom resource's own API package registers its group as k8s.io/api's
    # packages do; a TypeMeta struct in a package with no group is no object.
    "groups/api/v1alpha1/register.go": (
        'package v1alpha1\n\nconst GroupName = "widgets.example.test"\n'
    ),
    "groups/api/v1alpha1/types.go": """package v1alpha1

import metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"

type Widget struct {
\tmetav1.TypeMeta   `json:",inline"`
\tmetav1.ObjectMeta `json:"metadata,omitempty"`
}
""",
    "groups/internal/types.go": """package internal

import metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"

type Envelope struct {
\tmetav1.TypeMeta   `json:",inline"`
\tmetav1.ObjectMeta `json:"metadata,omitempty"`
}
""",
    "groups/main.go": """package main

import (
\t"fmt"

\twidgets "example.test/groups/api/v1alpha1"
\t"example.test/groups/internal"
\tcorev1 "k8s.io/api/core/v1"
\trbacv1 "k8s.io/api/rbac/v1"
\tmetav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
)

func main() {
\tfmt.Println(
\t\t&rbacv1.ClusterRole{
\t\t\tObjectMeta: metav1.ObjectMeta{Name: "reader"},
\t\t\tRules:      []rbacv1.PolicyRule{{Verbs: []string{"get"}}},
\t\t},
\t\t&corev1.ConfigMap{ObjectMeta: metav1.ObjectMeta{Name: "settings"}},
\t\t&widgets.Widget{ObjectMeta: metav1.ObjectMeta{Name: "first"}},
\t\t&internal.Envelope{ObjectMeta: metav1.ObjectMeta{Name: "not-an-object"}},
\t)
}
""",
}


@needs_go
class GoKubernetesGroupTests(unittest.TestCase):
    def test_api_version_is_the_package_registered_group(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for path, text in {**go_stub_files(), **GROUPS}.items():
                (root / path).parent.mkdir(parents=True, exist_ok=True)
                (root / path).write_text(text)
            found, diagnostics = deployments.go_kubernetes(root)
        self.assertEqual(diagnostics, [])
        versions = sorted(
            (d["kind"], d["metadata"]["name"], d["apiVersion"])
            for _, d in found["groups/go.mod"]
        )
        self.assertEqual(
            versions,
            [
                ("ClusterRole", "reader", "rbac.authorization.k8s.io/v1"),
                ("ConfigMap", "settings", "v1"),
                ("Widget", "first", "widgets.example.test/v1alpha1"),
            ],
        )
