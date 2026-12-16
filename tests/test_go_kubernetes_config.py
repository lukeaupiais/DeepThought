"""Configuration files a Go program writes into the ConfigMaps it builds
(encoding/json of a typed literal), and the Services they name for the
workloads that mount them."""

from pathlib import Path
import tempfile
import unittest

from deepthought.analysis.tools.components import deployments
from deepthought.analysis.tools.components.manifests import scan_components
from go_stubs import go_mod, go_stub_files, needs_go

INSTALLER = """package main

import (
\t"encoding/json"
\t"fmt"
\t"os"

\tappsv1 "k8s.io/api/apps/v1"
\tcorev1 "k8s.io/api/core/v1"
\tmetav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
)

type RedisConfiguration struct {
\tAddress string `json:"address"`
}

type Config struct {
\tRedis   RedisConfiguration `json:"redis"`
\tSecret  string             `json:"-"`
\tWorkers int                `json:"workers"`
}

func clusterAddress(component, namespace string, port int) string {
\treturn fmt.Sprintf("%s.%s.svc.cluster.local:%d", component, namespace, port)
}

func toJSON(input interface{}) ([]byte, error) {
\treturn json.MarshalIndent(input, "", "  ")
}

func configmap(namespace string) *corev1.ConfigMap {
\tcfg := Config{
\t\tRedis:   RedisConfiguration{Address: clusterAddress("redis", namespace, 6379)},
\t\tWorkers: 4,
\t}
\tserialized, err := toJSON(cfg)
\tif err != nil {
\t\treturn nil
\t}
\treturn &corev1.ConfigMap{
\t\tObjectMeta: metav1.ObjectMeta{Name: "usage", Namespace: namespace},
\t\tData:       map[string]string{"config.json": string(serialized)},
\t}
}

func deployment(namespace string) *appsv1.Deployment {
\treturn &appsv1.Deployment{
\t\tObjectMeta: metav1.ObjectMeta{Name: "usage", Namespace: namespace},
\t\tSpec: appsv1.DeploymentSpec{
\t\t\tTemplate: corev1.PodTemplateSpec{
\t\t\t\tSpec: corev1.PodSpec{
\t\t\t\t\tContainers: []corev1.Container{{
\t\t\t\t\t\tName:         "usage",
\t\t\t\t\t\tVolumeMounts: []corev1.VolumeMount{{Name: "config", MountPath: "/config.json", SubPath: "config.json"}},
\t\t\t\t\t}},
\t\t\t\t\tVolumes: []corev1.Volume{{
\t\t\t\t\t\tName: "config",
\t\t\t\t\t\tVolumeSource: corev1.VolumeSource{ConfigMap: &corev1.ConfigMapVolumeSource{
\t\t\t\t\t\t\tLocalObjectReference: corev1.LocalObjectReference{Name: "usage"},
\t\t\t\t\t\t}},
\t\t\t\t\t}},
\t\t\t\t},
\t\t\t},
\t\t},
\t}
}

func service(namespace string) *corev1.Service {
\treturn &corev1.Service{
\t\tObjectMeta: metav1.ObjectMeta{Name: "redis", Namespace: namespace},
\t\tSpec:       corev1.ServiceSpec{Ports: []corev1.ServicePort{{Port: 6379}}},
\t}
}

func main() {
\tfmt.Println(configmap(os.Args[1]), deployment(os.Args[1]), service(os.Args[1]))
}
"""


@needs_go
class GoConfigTests(unittest.TestCase):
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

    def test_a_marshalled_config_is_the_configmap_text(self):
        found, _ = deployments.go_kubernetes(self.root)
        (config,) = [
            d for _, d in found["installer/go.mod"] if d["kind"] == "ConfigMap"
        ]
        import json

        text = json.loads(config["data"]["config.json"])
        # The namespace is a parameter: its text is not fixed.
        self.assertEqual(
            text,
            {
                "redis": {"address": "redis.\x00.svc.cluster.local:6379"},
                "workers": 4,
            },
        )

    def test_the_workload_mounting_it_connects_to_the_service_it_names(self):
        scan = scan_components(self.root)
        self.assertEqual(
            [
                (r.setting.unit[2], r.setting.name, r.target[2], r.rule)
                for r in scan.references
            ],
            [
                (
                    "Deployment/usage",
                    "usage/config.json redis.address",
                    "Service/redis",
                    "kubernetes-config-service-name",
                )
            ],
        )
        line = INSTALLER[: INSTALLER.index("&corev1.ConfigMap{")].count("\n") + 1
        self.assertEqual(
            [(p.file, p.line) for p in scan.references[0].setting.value_at],
            [("installer/main.go", line)],
        )


if __name__ == "__main__":
    unittest.main()
