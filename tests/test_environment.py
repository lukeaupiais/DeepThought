"""Environment variables that deployments set, where they are written, and
the services their values name."""

from pathlib import Path
import tempfile
import unittest
import unittest.mock

from deepthought.analysis.tools.components import deploy_facts
from deepthought.analysis.tools.components.manifests import scan_components
from deploy_tools_ready import needs_deploy_tools


def _write(root, files):
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")


def _settings(scan):
    return {
        (s.unit[2], s.name): (
            s.value,
            [str(p) for p in s.name_at],
            [str(p) for p in s.value_at],
            s.rule,
        )
        for s in scan.settings
    }


def _references(scan):
    return sorted(
        (r.setting.unit[2], r.setting.name, r.target[2], r.host, r.rule)
        for r in scan.references
    )


COMPOSE = {
    ".env": "KAFKA_HOST=kafka\nKAFKA_PORT=9092\nKAFKA_ADDR=${KAFKA_HOST}:${KAFKA_PORT}\n",
    "compose.yaml": (
        "services:\n"
        "  checkout:\n"
        "    build: ./checkout\n"
        "    env_file: checkout.env\n"
        "    environment:\n"
        "      - KAFKA_ADDR\n"
        "      - CART_URL=http://cart:7070/api\n"
        "      - LOG_LEVEL=${LEVEL:-info}\n"
        "  cart:\n"
        "    build: ./cart\n"
        "    environment:\n"
        "      PORT: '7070'\n"
        "      SELF: cart:7070\n"
        "  kafka:\n"
        "    image: apache/kafka\n"
    ),
    "compose.override.yaml": (
        "services:\n  checkout:\n    environment:\n      - CART_URL=http://cart:7070/v2\n"
    ),
    # A bare word equal to a service's name is a user name here, not a host.
    "checkout.env": "# defaults\nRETRIES=3\nDB_USER=cart\n",
}

MANIFESTS = {
    "k8s/app.yaml": (
        "apiVersion: apps/v1\n"
        "kind: Deployment\n"
        "metadata: {name: checkout, namespace: shop}\n"
        "spec:\n"
        "  template:\n"
        "    metadata: {labels: {app: checkout}}\n"
        "    spec:\n"
        "      containers:\n"
        "        - name: checkout\n"
        "          image: checkout\n"
        "          env:\n"
        "            - name: CART_ADDR\n"
        "              value: cart:7070\n"
        "            - name: QUOTE_ADDR\n"
        "              value: http://quote.other.svc.cluster.local\n"
        "            - name: NODE_IP\n"
        "              valueFrom:\n"
        "                fieldRef: {fieldPath: status.hostIP}\n"
        "---\n"
        "apiVersion: v1\n"
        "kind: Service\n"
        "metadata: {name: cart, namespace: shop}\n"
        "spec: {selector: {app: cart}}\n"
        "---\n"
        "apiVersion: v1\n"
        "kind: Service\n"
        "metadata: {name: quote, namespace: other}\n"
        "spec: {selector: {app: quote}}\n"
        "---\n"
        "apiVersion: v1\n"
        "kind: Service\n"
        "metadata: {name: checkout, namespace: shop}\n"
        "spec: {selector: {app: checkout}}\n"
    ),
}

KUSTOMIZE = {
    "deploy/kustomization.yaml": "resources: [web.yaml]\npatches:\n  - path: patch.yaml\n",
    "deploy/web.yaml": (
        "apiVersion: apps/v1\n"
        "kind: Deployment\n"
        "metadata: {name: web}\n"
        "spec:\n"
        "  template:\n"
        "    spec:\n"
        "      containers:\n"
        "        - name: web\n"
        "          image: web\n"
        "          env:\n"
        "            - name: API_URL\n"
        "              value: http://api\n"
    ),
    "deploy/patch.yaml": (
        "apiVersion: apps/v1\n"
        "kind: Deployment\n"
        "metadata: {name: web}\n"
        "spec:\n"
        "  template:\n"
        "    spec:\n"
        "      containers:\n"
        "        - name: web\n"
        "          env:\n"
        "            - name: API_URL\n"
        "              value: http://api-v2\n"
    ),
}

CHART = {
    "chart/Chart.yaml": "apiVersion: v2\nname: shop\nversion: 1.0.0\n",
    "chart/values.yaml": (
        "default:\n"
        "  env:\n"
        "    - name: OTEL_ENDPOINT\n"
        "      value: 'http://{{ .Release.Name }}-collector:4317'\n"
        "components:\n"
        "  cart:\n"
        "    env:\n"
        "      - name: VALKEY_ADDR\n"
        "        value: valkey:6379\n"
    ),
    "chart/templates/workloads.yaml": (
        "{{- range $name, $c := .Values.components }}\n"
        "---\n"
        "apiVersion: apps/v1\n"
        "kind: Deployment\n"
        "metadata: {name: {{ $name }}}\n"
        "spec:\n"
        "  template:\n"
        "    spec:\n"
        "      containers:\n"
        "        - name: {{ $name }}\n"
        "          image: {{ $name }}\n"
        "          env:\n"
        "            - name: SERVICE_NAME\n"
        "              value: {{ $name }}\n"
        "            {{- tpl (toYaml $.Values.default.env) $ | nindent 12 }}\n"
        "            {{- toYaml $c.env | nindent 12 }}\n"
        "{{- end }}\n"
        "---\n"
        "apiVersion: v1\n"
        "kind: Service\n"
        "metadata: {name: valkey}\n"
        "spec: {selector: {app: valkey}}\n"
        "---\n"
        "apiVersion: v1\n"
        "kind: Service\n"
        "metadata: {name: {{ .Release.Name }}-collector}\n"
        "spec: {selector: {app: collector}}\n"
    ),
}


MOUNTED = {
    "k8s/app.yaml": """\
apiVersion: v1
kind: ConfigMap
metadata:
  name: usage
  namespace: shop
data:
  config.json: |
    {"redis": {"address": "redis.shop.svc.cluster.local:6379"},
     "server": "http://server:3000", "name": "usage"}
  unmounted.txt: "billing:8080"
---
apiVersion: v1
kind: ConfigMap
metadata:
  name: settings
  namespace: shop
data:
  hosts: "billing:8080"
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: usage
  namespace: shop
spec:
  template:
    spec:
      containers:
        - name: usage
          volumeMounts:
            - name: config
              mountPath: /config.json
              subPath: config.json
      volumes:
        - name: config
          configMap:
            name: usage
            items:
              - key: config.json
                path: config.json
        - name: unused
          configMap:
            name: settings
---
apiVersion: v1
kind: Service
metadata:
  name: redis
  namespace: shop
spec:
  ports: [{port: 6379}]
---
apiVersion: v1
kind: Service
metadata:
  name: server
  namespace: shop
spec:
  ports: [{port: 3000}]
---
apiVersion: v1
kind: Service
metadata:
  name: billing
  namespace: shop
spec:
  ports: [{port: 8080}]
""",
}


LITERALS = {
    "compose.yaml": (
        "services:\n"
        "  result:\n"
        "    build: ./result\n"
        "  vote:\n"
        "    build: ./vote\n"
        "  db:\n"
        "    image: postgres\n"
        "  redis:\n"
        "    image: redis\n"
    ),
    "result/server.js": (
        "const { Pool } = require('pg');\n"
        "const pool = new Pool({\n"
        "  connectionString: 'postgres://postgres:postgres@db/postgres'\n"
        "});\n"
        "const self = `http://result:80`;\n"
    ),
    # A bare word is not read as a host; a test does not run deployed.
    "vote/app.py": "redis = Redis(host='redis')\nother = 'cache:6379'\n",
    "vote/test_app.py": "URL = 'redis://redis:6379'\n",
}

COMMANDS = {
    "compose.yaml": (
        "services:\n"
        "  loadgen:\n"
        "    build: ./loadgen\n"
        "    command: ['run', '--target=http://frontend:8080', '--rate', '5']\n"
        "  proxy:\n"
        "    image: envoy\n"
        "    entrypoint: envoy --upstream frontend:8080 --log ${LOG_DIR}/x\n"
        "  frontend:\n"
        "    build: ./frontend\n"
        "    command: serve --listen 0.0.0.0:8080 --config frontend.yaml\n"
        "  worker:\n"
        "    build: ./worker\n"
        "    command: ['work', '--queue', 'redis://$${REDIS_HOST}:6379']\n"
        "  init:\n"
        "    image: busybox\n"
        "    command:\n"
        "      - sh\n"
        "      - -c\n"
        "      - |\n"
        "        # wait for frontend.example\n"
        "        until nc -z frontend:8080; do sleep 1; done\n"
        "        nc -z frontend:8080\n"
    ),
    "k8s/app.yaml": (
        "apiVersion: apps/v1\n"
        "kind: Deployment\n"
        "metadata: {name: gateway, namespace: shop}\n"
        "spec:\n"
        "  template:\n"
        "    spec:\n"
        "      containers:\n"
        "        - name: gateway\n"
        "          image: gateway\n"
        "          command: [gateway]\n"
        "          args:\n"
        "            - --backend\n"
        "            - cart.shop.svc:7070\n"
        "            - http://quote.other\n"
        "            - cart\n"
        "---\n"
        "apiVersion: v1\n"
        "kind: Service\n"
        "metadata: {name: cart, namespace: shop}\n"
        "spec: {selector: {app: cart}}\n"
        "---\n"
        "apiVersion: v1\n"
        "kind: Service\n"
        "metadata: {name: quote, namespace: other}\n"
        "spec: {selector: {app: quote}}\n"
    ),
}


@needs_deploy_tools
class EnvironmentTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        deploy_facts._collect.cache_clear()

    def tearDown(self):
        self.directory.cleanup()

    def test_compose_settings_and_where_they_are_written(self):
        _write(self.root, COMPOSE)
        scan = scan_components(self.root)
        settings = _settings(scan)
        # A bare name takes its value from .env, written with the variables
        # its .env value uses.
        self.assertEqual(
            settings[("checkout", "KAFKA_ADDR")],
            (
                "kafka:9092",
                ["compose.yaml:6"],
                [".env:3", ".env:1", ".env:2"],
                "compose-environment",
            ),
        )
        # The override file sets it again: both entries are places.
        self.assertEqual(
            settings[("checkout", "CART_URL")],
            (
                "http://cart:7070/v2",
                ["compose.yaml:7", "compose.override.yaml:4"],
                ["compose.yaml:7", "compose.override.yaml:4"],
                "compose-environment",
            ),
        )
        # A default nothing in .env sets: the value is the entry's.
        self.assertEqual(settings[("checkout", "LOG_LEVEL")][0], "info")
        self.assertEqual(
            settings[("checkout", "RETRIES")],
            ("3", ["checkout.env:2"], ["checkout.env:2"], "compose-env-file"),
        )
        self.assertEqual(
            settings[("cart", "PORT")],
            ("7070", ["compose.yaml:12"], ["compose.yaml:12"], "compose-environment"),
        )
        # DB_USER=cart is a bare word, no address by its shape: it names the
        # service only as a variable (see test_graph_output).
        self.assertEqual(
            _references(scan),
            [
                ("checkout", "CART_URL", "cart", "cart", "compose-service-name"),
                ("checkout", "DB_USER", "cart", "cart", "compose-bare-service-name"),
                ("checkout", "KAFKA_ADDR", "kafka", "kafka", "compose-service-name"),
            ],
        )

    def test_services_a_mounted_config_file_names(self):
        _write(self.root, MOUNTED)
        scan = scan_components(self.root)
        # Only the mounted ConfigMap's listed item: not the volume no
        # container mounts, nor the key the items leave out.
        self.assertEqual(
            _references(scan),
            [
                (
                    "Deployment/shop/usage",
                    "usage/config.json redis.address",
                    "Service/shop/redis",
                    "redis.shop.svc.cluster.local",
                    "kubernetes-config-service-name",
                ),
                (
                    "Deployment/shop/usage",
                    "usage/config.json server",
                    "Service/shop/server",
                    "server",
                    "kubernetes-config-service-name",
                ),
            ],
        )
        (redis,) = [r for r in scan.references if r.target[2].endswith("redis")]
        self.assertEqual([str(p) for p in redis.setting.value_at], ["k8s/app.yaml:1"])
        # A config value is not an environment variable.
        self.assertFalse(any("config.json" in s.name for s in scan.settings))

    def test_services_a_command_line_names(self):
        _write(self.root, COMMANDS)
        scan = scan_components(self.root)
        # An option's value (--o=v or --o v) or a positional URL names a
        # service, also in a shell script (read word by word, comments
        # left out); a listen address, a file name, a bare word and a value
        # using a shell variable do not.
        self.assertEqual(
            _references(scan),
            [
                (
                    "Deployment/shop/gateway",
                    "args[1] --backend",
                    "Service/shop/cart",
                    "cart.shop.svc",
                    "kubernetes-argument-service-name",
                ),
                (
                    "Deployment/shop/gateway",
                    "args[2]",
                    "Service/other/quote",
                    "quote.other",
                    "kubernetes-argument-service-name",
                ),
                (
                    "init",
                    "command[2] -z",
                    "frontend",
                    "frontend",
                    "compose-argument-service-name",
                ),
                (
                    "loadgen",
                    "command[1] --target",
                    "frontend",
                    "frontend",
                    "compose-argument-service-name",
                ),
                (
                    "proxy",
                    "entrypoint[2] --upstream",
                    "frontend",
                    "frontend",
                    "compose-argument-service-name",
                ),
            ],
        )
        places = {
            r.setting.name: [str(p) for p in r.setting.value_at]
            for r in scan.references
        }
        self.assertEqual(places["command[1] --target"], ["compose.yaml:4"])
        self.assertEqual(places["args[1] --backend"], ["k8s/app.yaml:13"])
        self.assertEqual(places["args[2]"], ["k8s/app.yaml:14"])
        # Arguments are not environment variables.
        self.assertFalse(any("[" in s.name for s in scan.settings))

        import asyncio

        from deepthought.analysis.tools.components.tool import ComponentsTool

        output = asyncio.run(ComponentsTool(self.root).analyze("repo"))
        (target,) = [
            r
            for r in output.relationships
            if r.type == "CONNECTS_TO" and r.properties.get("argument") == "args[2]"
        ]
        self.assertEqual(
            (
                target.target_match["qualified_name"].endswith(
                    "::Service/other/quote::component"
                ),
                target.properties["file_path"],
                target.properties["line"],
                target.properties["rule_id"],
            ),
            (
                True,
                "k8s/app.yaml",
                14,
                "components.kubernetes-argument-service-name",
            ),
        )
        # An argument is no variable or key that code reads.
        self.assertFalse(
            any(
                r.type == "NAMES_SERVICE" and "argument" in r.properties
                for r in output.relationships
            )
        )

    def test_services_an_address_literal_in_code_names(self):
        _write(self.root, LITERALS)
        scan = scan_components(self.root)
        self.assertEqual(
            _references(scan),
            [
                (
                    "result",
                    "result/server.js:3",
                    "db",
                    "db",
                    "compose-code-service-name",
                )
            ],
        )

    def test_kubernetes_manifest_settings(self):
        _write(self.root, MANIFESTS)
        scan = scan_components(self.root)
        settings = _settings(scan)
        self.assertEqual(
            settings[("Deployment/shop/checkout", "CART_ADDR")],
            ("cart:7070", ["k8s/app.yaml:12"], ["k8s/app.yaml:13"], "kubernetes-env"),
        )
        (node_ip,) = [s for s in scan.settings if s.name == "NODE_IP"]
        self.assertEqual(
            (node_ip.value, node_ip.value_from, node_ip.container),
            (None, "fieldRef:status.hostIP", "checkout"),
        )
        # A short name in the workload's namespace, a qualified one in
        # another; the Service selecting the workload itself is not one.
        self.assertEqual(
            _references(scan),
            [
                (
                    "Deployment/shop/checkout",
                    "CART_ADDR",
                    "Service/shop/cart",
                    "cart",
                    "kubernetes-service-name",
                ),
                (
                    "Deployment/shop/checkout",
                    "QUOTE_ADDR",
                    "Service/other/quote",
                    "quote.other.svc.cluster.local",
                    "kubernetes-service-name",
                ),
            ],
        )

    def test_kustomize_settings_written_in_resources_and_patches(self):
        _write(self.root, KUSTOMIZE)
        settings = _settings(scan_components(self.root))
        self.assertEqual(
            settings[("Deployment/web", "API_URL")],
            (
                "http://api-v2",
                ["deploy/patch.yaml:10", "deploy/web.yaml:11"],
                ["deploy/patch.yaml:11", "deploy/web.yaml:12"],
                "kustomize-env",
            ),
        )

    def test_chart_settings_traced_to_values(self):
        _write(self.root, CHART)
        scan = scan_components(self.root)
        settings = _settings(scan)
        self.assertEqual(
            settings[("Deployment/cart", "VALKEY_ADDR")],
            (
                "valkey:6379",
                ["chart/values.yaml:8"],
                ["chart/values.yaml:9"],
                "helm-values",
            ),
        )
        # Rendered through tpl: still the default's text.
        self.assertEqual(
            settings[("Deployment/cart", "OTEL_ENDPOINT")],
            (
                "http://release-name-collector:4317",
                ["chart/values.yaml:3"],
                ["chart/values.yaml:4"],
                "helm-values",
            ),
        )
        # Written in the template: the template is the place.
        self.assertEqual(
            settings[("Deployment/cart", "SERVICE_NAME")][1:],
            (
                ["chart/templates/workloads.yaml"],
                ["chart/templates/workloads.yaml"],
                "helm-template",
            ),
        )
        self.assertEqual(
            _references(scan),
            [
                (
                    "Deployment/cart",
                    "OTEL_ENDPOINT",
                    "Service/release-name-collector",
                    "release-name-collector",
                    "kubernetes-service-name",
                ),
                (
                    "Deployment/cart",
                    "VALKEY_ADDR",
                    "Service/valkey",
                    "valkey",
                    "kubernetes-service-name",
                ),
            ],
        )

    def test_graph_output(self):
        import asyncio

        from deepthought.analysis.tools.components.tool import ComponentsTool

        _write(self.root, COMPOSE)
        output = asyncio.run(ComponentsTool(self.root).analyze("repo"))
        variables = sorted(
            n.properties["name"]
            for n in output.nodes
            if "EnvironmentVariable" in n.labels
        )
        self.assertEqual(
            variables,
            [
                "CART_URL",
                "DB_USER",
                "KAFKA_ADDR",
                "LOG_LEVEL",
                "PORT",
                "RETRIES",
                "SELF",
            ],
        )
        (kafka,) = [
            r
            for r in output.relationships
            if r.type == "SETS_ENV"
            and r.target_match["qualified_name"].endswith("::KAFKA_ADDR")
        ]
        self.assertEqual(
            (
                kafka.properties["file_path"],
                kafka.properties["line"],
                kafka.properties["value"],
            ),
            ("compose.yaml", 6, "kafka:9092"),
        )
        self.assertEqual(
            kafka.properties["rule_id"], "components.env-compose-environment"
        )
        (bare,) = [
            r
            for r in output.relationships
            if r.type == "NAMES_SERVICE"
            and r.properties["environment_variable"] == "DB_USER"
        ]
        self.assertEqual(
            (bare.properties["rule_id"], bare.properties["evidence_type"]),
            ("components.compose-bare-service-name", "name_matched"),
        )
        connects = [r for r in output.relationships if r.type == "CONNECTS_TO"]
        self.assertEqual(
            sorted(
                (r.properties["environment_variable"], r.target_match["qualified_name"])
                for r in connects
            ),
            [
                ("CART_URL", "repo::compose.yaml::compose_service::cart::component"),
                ("KAFKA_ADDR", "repo::compose.yaml::compose_service::kafka::component"),
            ],
        )
        # The variable names the service, for clients built from it; a bare
        # word only that way, with no CONNECTS_TO above.
        self.assertEqual(
            sorted(
                (r.source_match["qualified_name"], r.target_match["qualified_name"])
                for r in output.relationships
                if r.type == "NAMES_SERVICE"
            ),
            [
                (
                    "repo::environment-variable::CART_URL",
                    "repo::compose.yaml::compose_service::cart::component",
                ),
                (
                    "repo::environment-variable::DB_USER",
                    "repo::compose.yaml::compose_service::cart::component",
                ),
                (
                    "repo::environment-variable::KAFKA_ADDR",
                    "repo::compose.yaml::compose_service::kafka::component",
                ),
            ],
        )

    def test_a_mounted_config_key_names_its_service(self):
        import asyncio

        from deepthought.analysis.tools.components.tool import ComponentsTool

        _write(self.root, MOUNTED)
        output = asyncio.run(ComponentsTool(self.root).analyze("repo"))
        names = sorted(
            (
                r.source_labels,
                r.source_match["qualified_name"],
                r.target_match["qualified_name"].split("::")[-2],
                r.properties["config"],
            )
            for r in output.relationships
            if r.type == "NAMES_SERVICE"
        )
        self.assertEqual(
            names,
            [
                (
                    ["ConfigKey"],
                    "repo::config-key::redis.address",
                    "Service/shop/redis",
                    "usage/config.json redis.address",
                ),
                (
                    ["ConfigKey"],
                    "repo::config-key::server",
                    "Service/shop/server",
                    "usage/config.json server",
                ),
            ],
        )
        keys = [n.properties["name"] for n in output.nodes if "ConfigKey" in n.labels]
        # Every key the mounted file sets, whether or not it names a service.
        self.assertEqual(sorted(keys), ["name", "redis.address", "server"])
        sets = sorted(
            (
                r.source_match["qualified_name"].split("::")[-2],
                r.target_match["qualified_name"],
                r.properties["value"],
                r.properties["file_path"],
                r.properties["rule_id"],
            )
            for r in output.relationships
            if r.type == "SETS_CONFIG"
        )
        self.assertEqual(
            sets,
            [
                (
                    "Deployment/shop/usage",
                    f"repo::config-key::{key}",
                    value,
                    "k8s/app.yaml",
                    "components.config-kubernetes-mounted-config",
                )
                for key, value in (
                    ("name", "usage"),
                    ("redis.address", "redis.shop.svc.cluster.local:6379"),
                    ("server", "http://server:3000"),
                )
            ],
        )


class HostTests(unittest.TestCase):
    def test_hosts_of_values(self):
        from deepthought.analysis.tools.components.environment import hosts

        self.assertEqual(hosts("http://cart:7070/api"), ["cart"])
        self.assertEqual(hosts("kafka-0:9092,kafka-1:9092"), ["kafka-0", "kafka-1"])
        self.assertEqual(hosts("valkey"), ["valkey"])
        self.assertEqual(hosts("10.0.0.1:80"), [])
        self.assertEqual(hosts("service.version=1.0"), [])
        self.assertEqual(hosts("info"), ["info"])


if __name__ == "__main__":
    unittest.main()
