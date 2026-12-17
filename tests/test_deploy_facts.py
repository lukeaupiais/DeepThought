"""Compose projects, Helm charts and kustomizations rendered by their tools."""

from pathlib import Path
import tempfile
import threading
import unittest
import unittest.mock

from deepthought.analysis.tools.components import deploy_facts
from deepthought.analysis.tools.service_contracts.environment.compose import (
    compose_units,
)
from deepthought.analysis.tools.service_contracts.environment.deployed import (
    kubernetes_units,
)
from deploy_tools_ready import needs_deploy_tools

COMPOSE = {
    "deploy/.env": "REGISTRY=registry.example\n",
    "deploy/docker-compose.yml": (
        "services:\n"
        "  orders:\n"
        "    build: ../orders\n"
        "    image: ${REGISTRY}/orders:${TAG}\n"
        "    environment:\n"
        "      DB_URL: postgres://db/${DB_NAME:-orders}\n"
        "      SECRET: ${SECRET}\n"
        # Required where it is deployed; the checkout does not set it.
        "      HOST: api.${DOMAIN?Variable not set}\n"
        # Text after a required variable is substituted too.
        "      DB: u:${PASS?m}@db/${NAME?m}/${TAG}\n"
        "    volumes:\n"
        "      - ${PWD}/config:/config\n"
        "      - data:/data\n"
        "      - ${APPDATA}/secrets:/secrets:ro\n"
        "  billing:\n"
        "    extends:\n"
        "      file: common.yml\n"
        "      service: java\n"
        "    build: ../billing\n"
        "volumes:\n"
        "  data: {}\n"
    ),
    "deploy/docker-compose.override.yml": (
        "services:\n  orders:\n    environment:\n      DEBUG: 'true'\n"
    ),
    "deploy/common.yml": (
        "services:\n  java:\n    environment:\n      JAVA_OPTS: -Xmx512m\n"
    ),
    # docker compose takes any of its override names next to the default file.
    "mixed/docker-compose.yml": "services:\n  a:\n    image: a\n",
    "mixed/compose.override.yaml": "services:\n  a:\n    build: .\n",
    "deploy/docker-compose-kafka.yml": (
        "services:\n  kafka:\n    image: bitnami/kafka\n"
    ),
}

CHART = {
    "charts/shop/Chart.yaml": "apiVersion: v2\nname: shop\nversion: 1.0.0\n",
    "charts/shop/values.yaml": "port: 8080\n",
    "charts/shop/templates/deployment.yaml": (
        "apiVersion: apps/v1\n"
        "kind: Deployment\n"
        "metadata:\n"
        "  name: {{ .Release.Name }}-cart\n"
        "spec:\n"
        "  selector:\n"
        "    matchLabels: {app: cart}\n"
        "  template:\n"
        "    metadata:\n"
        "      labels: {app: cart}\n"
        "    spec:\n"
        "      containers:\n"
        "        - name: cart\n"
        "          image: cart\n"
        "          env:\n"
        "            - name: PORT\n"
        "              value: {{ .Values.port | quote }}\n"
    ),
    "charts/shop/templates/service.yaml": (
        "apiVersion: v1\n"
        "kind: Service\n"
        "metadata:\n"
        "  name: cartservice\n"
        "spec:\n"
        "  selector: {app: cart}\n"
        "  ports: [{port: 80}]\n"
    ),
    "skaffold.yaml": (
        "apiVersion: skaffold/v4beta6\n"
        "kind: Config\n"
        "build:\n"
        "  artifacts:\n"
        "    - image: cart\n"
        "      context: src/cart\n"
    ),
}

KUSTOMIZE = {
    "k8s/base/kustomization.yaml": "resources: [deployment.yaml]\n",
    "k8s/base/deployment.yaml": (
        "apiVersion: apps/v1\n"
        "kind: Deployment\n"
        "metadata: {name: web}\n"
        "spec:\n"
        "  template:\n"
        "    metadata: {labels: {app: web}}\n"
        "    spec:\n"
        "      containers: [{name: web, image: web}]\n"
    ),
    "k8s/base/job.yaml": "apiVersion: batch/v1\nkind: Job\nmetadata: {name: j}\n",
    "k8s/overlays/prod/kustomization.yaml": (
        "resources: [../../base]\nnamePrefix: prod-\ncomponents: [../../extra]\n"
    ),
    "k8s/extra/kustomization.yaml": (
        "apiVersion: kustomize.config.k8s.io/v1alpha1\n"
        "kind: Component\n"
        "commonLabels: {tier: front}\n"
    ),
}


def _write(root, files):
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")


@needs_deploy_tools
class DeployFactsTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)

    def tearDown(self):
        self.directory.cleanup()

    def test_compose_as_the_loader_reads_it(self):
        _write(self.root, COMPOSE)
        facts = deploy_facts.collect(self.root)
        projects = {p.file: p for p in facts.compose}
        self.assertEqual(
            sorted(projects),
            [
                "deploy/docker-compose-kafka.yml",
                "deploy/docker-compose.yml",
                "mixed/docker-compose.yml",
            ],
        )
        self.assertEqual(
            projects["mixed/docker-compose.yml"].files,
            ("mixed/docker-compose.yml", "mixed/compose.override.yaml"),
        )
        project = projects["deploy/docker-compose.yml"]
        self.assertEqual(
            project.files,
            ("deploy/docker-compose.yml", "deploy/docker-compose.override.yml"),
        )
        self.assertEqual(
            project.missing, ("APPDATA", "DOMAIN", "NAME", "PASS", "SECRET", "TAG")
        )
        services = {s.name: s for s in project.services}
        orders = services["orders"]
        self.assertEqual(orders.context, "orders")
        self.assertEqual(orders.image, "registry.example/orders:\x00")
        self.assertEqual(
            dict(orders.environment),
            {
                "DB_URL": "postgres://db/orders",
                "SECRET": "\x00",
                "HOST": "api.\x00",
                "DB": "u:\x00@db/\x00/\x00",
                "DEBUG": "true",
            },
        )
        self.assertEqual(
            orders.volumes[:2], (("deploy/config", "/config"), (None, "/data"))
        )
        # An unset variable in a bind source: still parsed, source unknown.
        self.assertEqual(orders.volumes[2], (None, "/secrets"))
        # extends from another file.
        self.assertEqual(
            dict(services["billing"].environment), {"JAVA_OPTS": "-Xmx512m"}
        )
        self.assertEqual(facts.errors, [])

    def test_compose_ports_from_variables_only_the_deploy_sets(self):
        # The ports come from a git-ignored .env copied from an example.
        _write(
            self.root,
            {
                "docker-compose.yaml": "services:\n"
                "  api:\n"
                "    build: .\n"
                "    ports:\n"
                '      - "${APP_PORT}:${APP_PORT}"\n'
                '      - "${DB_PORT}:5432"\n'
                "    environment:\n"
                "      PORT: ${APP_PORT}\n"
                "      LINK: ${HOST}:${APP_PORT}\n",
            },
        )
        facts = deploy_facts.collect(self.root)
        self.assertEqual(facts.errors, [])
        (project,) = facts.compose
        self.assertEqual(project.missing, ("APP_PORT", "DB_PORT", "HOST"))
        (api,) = project.services
        # The environment is the service's as before: unset, not a port.
        self.assertEqual(dict(api.environment)["PORT"], "\x00")
        self.assertEqual(dict(api.environment)["LINK"], "\x00:\x00")

    def test_compose_fields_whose_schema_an_unset_variable_breaks(self):
        # Templates leave names to the deploy; unset, they fail the schema.
        _write(
            self.root,
            {
                "docker-compose.yaml": "services:\n"
                "  api:\n"
                "    build: .\n"
                "    container_name: ${CONTAINER_NAME}\n"
                # The port fallback is only asked for once the schema passes.
                "    ports:\n"
                "      - ${HTTP_PORT}:8088\n"
                "    environment:\n"
                "      PORT: '8080'\n",
            },
        )
        facts = deploy_facts.collect(self.root)
        self.assertEqual(facts.errors, [])
        (project,) = facts.compose
        self.assertEqual(project.missing, ("CONTAINER_NAME", "HTTP_PORT"))
        (api,) = project.services
        self.assertEqual(dict(api.environment), {"PORT": "8080"})

    def test_compose_units(self):
        _write(self.root, COMPOSE)
        units = {u.label: u for u in compose_units(self.root)}
        self.assertEqual(
            sorted(units),
            [
                "deploy/docker-compose.yml:billing",
                "deploy/docker-compose.yml:orders",
                "mixed/docker-compose.yml:a",
            ],
        )
        orders = units["deploy/docker-compose.yml:orders"]
        self.assertEqual(orders.env("DB_URL"), "postgres://db/orders")
        self.assertIsNone(orders.env("SECRET"))  # nothing sets it
        self.assertEqual(orders.env("DEBUG"), "true")  # the override file's
        self.assertEqual(orders.host_path("/config/app.yml"), "deploy/config/app.yml")
        self.assertIsNone(orders.host_path("/data/x"))
        self.assertIsNone(orders.host_path("/secrets/x"))
        self.assertEqual(orders.dockerfile, "orders/Dockerfile")

    def test_helm_chart_rendered(self):
        _write(self.root, CHART)
        facts = deploy_facts.collect(self.root)
        self.assertEqual(facts.charts, {"charts/shop"})
        self.assertTrue(facts.tool_input("charts/shop/templates/service.yaml"))
        (rendering,) = facts.renderings
        self.assertEqual(
            (rendering.source, rendering.tool), ("charts/shop/Chart.yaml", "helm")
        )
        self.assertEqual(
            sorted(d["metadata"]["name"] for d in rendering.documents),
            ["cartservice", "release-name-cart"],
        )
        (unit,) = kubernetes_units(self.root)
        self.assertEqual(
            (unit.label, unit.context, unit.hosts, unit.env("PORT")),
            (
                "charts/shop/Chart.yaml:Deployment/release-name-cart",
                "src/cart",
                ("cartservice",),
                "8080",
            ),
        )

    def test_local_chart_dependencies_are_built(self):
        _write(
            self.root,
            {
                "helm/common/Chart.yaml": "apiVersion: v2\nname: common\nversion: 1.2.0\n",
                "helm/common/templates/cm.yaml": (
                    "apiVersion: v1\nkind: ConfigMap\nmetadata: {name: common}\n"
                ),
                "helm/app/Chart.yaml": (
                    "apiVersion: v2\nname: app\nversion: 1.0.0\n"
                    "dependencies:\n  - name: common\n    version: '>=1.0.0'\n"
                    "    repository: file://../common\n"
                ),
                "helm/app/templates/svc.yaml": (
                    "apiVersion: v1\nkind: Service\nmetadata: {name: app}\n"
                ),
                "helm/old/Chart.yaml": (
                    "apiVersion: v2\nname: old\nversion: 1.0.0\n"
                    "dependencies:\n  - name: common\n    version: '~2.0.0'\n"
                    "    repository: file://../common\n"
                ),
            },
        )
        facts = deploy_facts.collect(self.root)
        rendered = {
            r.source: sorted(d["metadata"]["name"] for d in r.documents)
            for r in facts.renderings
        }
        # As helm dependency build archives file:// charts; the library
        # chart also renders on its own.
        self.assertEqual(rendered["helm/app/Chart.yaml"], ["app", "common"])
        self.assertEqual(
            [(d, tool) for d, tool, _ in facts.errors], [("helm/old", "helm")]
        )

    def test_kustomizations_rendered_components_not_alone(self):
        _write(self.root, KUSTOMIZE)
        facts = deploy_facts.collect(self.root)
        self.assertEqual(facts.kustomizations, {"k8s/base", "k8s/overlays/prod"})
        rendered = {
            r.source: [
                (d["metadata"]["name"], d["metadata"].get("labels"))
                for d in r.documents
            ]
            for r in facts.renderings
        }
        self.assertEqual(
            rendered,
            {
                "k8s/base/kustomization.yaml": [("web", None)],
                "k8s/overlays/prod/kustomization.yaml": [
                    ("prod-web", {"tier": "front"})
                ],
            },
        )
        self.assertTrue(facts.tool_input("k8s/base/deployment.yaml"))
        self.assertFalse(facts.tool_input("k8s/other.yaml"))
        # Next to a kustomization that does not list it: its own manifest.
        self.assertFalse(facts.tool_input("k8s/base/job.yaml"))

    def test_kustomization_reading_files_its_user_creates_renders(self):
        # The generators read files kept out of the repository: they read
        # as empty, and the replacement copying a value out of one is left
        # out, so the objects still render.
        _write(
            self.root,
            {
                "k8s/kustomization.yaml": (
                    "resources: [deployment.yaml]\n"
                    "configMapGenerator:\n- name: settings\n  envs: [.env]\n"
                    "secretGenerator:\n- name: secrets\n  envs: [.secrets]\n"
                    "replacements:\n- source:\n    kind: ConfigMap\n"
                    "    name: settings\n    fieldPath: data.VERSION\n"
                    "  targets:\n  - select: {kind: Deployment, name: web}\n"
                    "    fieldPaths: [spec.template.spec.containers.0.image]\n"
                    "    options: {delimiter: ':', index: 1}\n"
                ),
                "k8s/deployment.yaml": (
                    "apiVersion: apps/v1\nkind: Deployment\nmetadata:\n"
                    "  name: web\nspec:\n  template:\n    spec:\n"
                    "      containers:\n      - name: web\n"
                    "        image: registry.example/web:latest\n"
                ),
            },
        )
        facts = deploy_facts.collect(self.root)
        self.assertEqual(facts.errors, [])
        (rendering,) = facts.renderings
        self.assertEqual(rendering.stand_ins, ("k8s/.env", "k8s/.secrets"))
        self.assertTrue(rendering.dropped_replacements)
        kinds = sorted(d["kind"] for d in rendering.documents)
        self.assertEqual(kinds, ["ConfigMap", "Deployment", "Secret"])
        self.assertTrue(facts.tool_input("k8s/deployment.yaml"))

    def test_kustomization_missing_a_file_keeps_replacements_it_can_apply(self):
        _write(
            self.root,
            {
                "k8s/kustomization.yaml": (
                    "resources: [deployment.yaml]\n"
                    "configMapGenerator:\n- name: settings\n  envs: [.env]\n"
                    "  literals: [VERSION=2]\n"
                    "replacements:\n- source:\n    kind: ConfigMap\n"
                    "    name: settings\n    fieldPath: data.VERSION\n"
                    "  targets:\n  - select: {kind: Deployment, name: web}\n"
                    "    fieldPaths: [spec.template.spec.containers.0.image]\n"
                    "    options: {delimiter: ':', index: 1}\n"
                ),
                "k8s/deployment.yaml": (
                    "apiVersion: apps/v1\nkind: Deployment\nmetadata:\n"
                    "  name: web\nspec:\n  template:\n    spec:\n"
                    "      containers:\n      - name: web\n"
                    "        image: registry.example/web:latest\n"
                ),
            },
        )
        facts = deploy_facts.collect(self.root)
        (rendering,) = facts.renderings
        self.assertEqual(rendering.stand_ins, ("k8s/.env",))
        self.assertFalse(rendering.dropped_replacements)
        (deployment,) = [d for d in rendering.documents if d["kind"] == "Deployment"]
        container = deployment["spec"]["template"]["spec"]["containers"][0]
        self.assertEqual(container["image"], "registry.example/web:2")

    def test_kustomization_missing_a_resource_outside_stand_ins_is_reported(self):
        # Only files under the repository stand in: a resource above it
        # still fails.
        _write(self.root, {"k8s/kustomization.yaml": "resources: [../../x.yaml]\n"})
        facts = deploy_facts.collect(self.root)
        self.assertEqual([(d, t) for d, t, _ in facts.errors], [("k8s", "kustomize")])

    def test_unrenderable_descriptions_are_reported(self):
        _write(
            self.root,
            {
                "compose.yaml": "services:\n  a:\n    ports: ['web:80']\n",
                "chart/Chart.yaml": (
                    "apiVersion: v2\nname: c\nversion: 1.0.0\n"
                    "dependencies:\n  - name: redis\n    version: 1.0.0\n"
                    "    repository: https://charts.example\n"
                ),
            },
        )
        facts = deploy_facts.collect(self.root)
        self.assertEqual(
            sorted((d, tool) for d, tool, _ in facts.errors),
            [("chart", "helm"), ("compose.yaml", "compose")],
        )
        self.assertEqual(facts.compose, [])
        self.assertEqual(facts.renderings, [])

    def test_a_committed_link_to_a_missing_file_is_read_as_nothing(self):
        # A checkout may hold a link to a settings file the developer keeps
        # outside it (``apps/web/.env -> ../../.env``).
        _write(self.root, {"docker-compose.yml": "services:\n  web:\n    image: web\n"})
        (self.root / "apps" / "web").mkdir(parents=True)
        (self.root / "apps" / "web" / ".env").symlink_to("../../.env")
        facts = deploy_facts.collect(self.root)
        self.assertEqual([p.file for p in facts.compose], ["docker-compose.yml"])

    def test_no_descriptions_needs_no_tool(self):
        (self.root / "app.py").write_text("x = 1\n", encoding="utf-8")
        self.assertEqual(deploy_facts.requests(self.root), [])


VALUES_CHART = {
    "chart/Chart.yaml": "apiVersion: v2\nname: shop\nversion: 1.0.0\n",
    "chart/values.yaml": (
        "mode: fast\n"
        "database:\n"
        "  url: 'postgres://{{ .Release.Name }}-db:5432/shop'\n"
        "env:\n"
        "  - name: LOG_LEVEL\n"
        "    value: info\n"
        "config: |\n"
        "  cache: redis\n"
    ),
    "chart/templates/deployment.yaml": (
        "apiVersion: apps/v1\n"
        "kind: Deployment\n"
        "metadata:\n"
        "  name: api\n"
        "spec:\n"
        "  template:\n"
        "    metadata:\n"
        "      annotations:\n"
        "        checksum/config: {{ .Values.config | sha256sum }}\n"
        "    spec:\n"
        "      containers:\n"
        "        - name: api\n"
        "          image: api\n"
        "          env:\n"
        "            - name: DATABASE_URL\n"
        "              value: {{ tpl .Values.database.url . | quote }}\n"
        "            - name: FAST\n"
        '              value: {{ if eq .Values.mode "fast" }}"yes"{{ else }}"no"{{ end }}\n'
        "            {{- toYaml .Values.env | nindent 12 }}\n"
    ),
    "chart/templates/configmap.yaml": (
        "apiVersion: v1\nkind: ConfigMap\nmetadata: {name: api}\n"
        "data:\n  app.yaml: |\n    {{- .Values.config | nindent 4 }}\n"
    ),
}


def _chart_archive(name, version, files):
    """A chart archive as helm package writes it."""
    import io
    import tarfile

    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for path, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(f"{name}/{path}")
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


@needs_deploy_tools
class ChartTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name) / "repo"
        self.cache = Path(self.directory.name) / "cache"
        self.patch = unittest.mock.patch.dict(
            "os.environ", {"DEEPTHOUGHT_CACHE": str(self.cache)}
        )
        self.patch.start()
        deploy_facts._collect.cache_clear()

    def tearDown(self):
        self.patch.stop()
        self.directory.cleanup()

    def test_rendered_fields_traced_to_values(self):
        _write(self.root, VALUES_CHART)
        (rendering,) = deploy_facts.collect(self.root).renderings
        kinds = [d["kind"] for d in rendering.documents]
        self.assertEqual(
            rendering.templates[kinds.index("Deployment")],
            "chart/templates/deployment.yaml",
        )
        deployment = kinds.index("Deployment")
        env = ("spec", "template", "spec", "containers", 0, "env")

        def traced(index, path):
            found = rendering.origin(index, path)
            return (
                None
                if found is None
                else [(v.file, v.line, v.key) for v in found.values]
            )

        # Through tpl: the value is the default's text, rendered.
        self.assertEqual(
            traced(deployment, (*env, 0, "value")),
            [("chart/values.yaml", 3, "database.url")],
        )
        # A value the template compares changes the render when marked, so
        # it is not traced; nor is the template's own text.
        self.assertIsNone(traced(deployment, (*env, 1, "value")))
        self.assertIsNone(traced(deployment, (*env, 0, "name")))
        # toYaml of a list: each field is its default.
        self.assertEqual(
            traced(deployment, (*env, 2, "name")),
            [("chart/values.yaml", 5, "env[0].name")],
        )
        self.assertEqual(
            traced(deployment, (*env, 2, "value")),
            [("chart/values.yaml", 6, "env[0].value")],
        )
        # A checksum of marked text does not make the document differ.
        configmap = kinds.index("ConfigMap")
        self.assertEqual(
            traced(configmap, ("data", "app.yaml")),
            [("chart/values.yaml", 7, "config")],
        )
        self.assertEqual(rendering.unsettled, ())

    def test_chart_that_requires_values_renders_with_its_ci_values(self):
        _write(
            self.root,
            {
                "chart/Chart.yaml": "apiVersion: v2\nname: agent\nversion: 1.0.0\n",
                "chart/values.yaml": "mode: ''\nimage:\n  repository: ''\n  tag: '1'\n",
                "chart/templates/NOTES.txt": (
                    "{{ if not .Values.mode }}{{ fail \"'mode' must be set\" }}{{ end }}\n"
                ),
                "chart/templates/deployment.yaml": (
                    "apiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: agent\n"
                    "spec:\n  template:\n    spec:\n      containers:\n"
                    "        - name: agent\n"
                    "          image: '{{ .Values.image.repository }}:{{ .Values.image.tag }}'\n"
                    "          env:\n            - name: MODE\n"
                    "              value: {{ .Values.mode | quote }}\n"
                ),
                # chart-testing installs the chart once per file, by name.
                "chart/ci/a-broken-values.yaml": "image: {repository: x}\n",
                "chart/ci/daemonset-values.yaml": (
                    "mode: daemonset\nimage:\n  repository: otel/agent\n"
                ),
            },
        )
        (rendering,) = deploy_facts.collect(self.root).renderings
        self.assertEqual(rendering.values_file, "chart/ci/daemonset-values.yaml")
        (deployment,) = rendering.documents
        container = deployment["spec"]["template"]["spec"]["containers"][0]
        self.assertEqual(container["image"], "otel/agent:1")
        found = rendering.origin(
            0, ("spec", "template", "spec", "containers", 0, "env", 0, "value")
        )
        self.assertEqual(
            [(v.file, v.line, v.key) for v in found.values],
            [("chart/ci/daemonset-values.yaml", 1, "mode")],
        )

    def test_chart_that_requires_its_users_values_renders_as_lint_does(self):
        # No chart-testing values: a missing required value stays empty, as
        # `helm lint` renders it, and the chart's kubeVersion picks the
        # Kubernetes release it is rendered for.
        _write(
            self.root,
            {
                "chart/Chart.yaml": (
                    "apiVersion: v2\nname: agent\nversion: 1.0.0\n"
                    "kubeVersion: '>= 1.23.0-0'\n"
                ),
                "chart/values.yaml": "image:\n  repository: otel/agent\n  tag: ''\n",
                "chart/templates/deployment.yaml": (
                    '{{ if not .Values.image.tag }}{{ fail "image.tag must be set" }}'
                    "{{ end }}\n"
                    "apiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: agent\n"
                    "  labels:\n    kube: '{{ .Capabilities.KubeVersion.Minor }}'\n"
                    "spec:\n  template:\n    spec:\n      containers:\n"
                    "        - name: agent\n"
                    "          image: '{{ .Values.image.repository }}:"
                    '{{ required "a tag" .Values.image.tag }}\'\n'
                ),
            },
        )
        facts = deploy_facts.collect(self.root)
        self.assertEqual(facts.errors, [])
        (rendering,) = facts.renderings
        self.assertTrue(rendering.lint_mode)
        self.assertEqual(rendering.values_file, "")
        (deployment,) = rendering.documents
        self.assertEqual(deployment["metadata"]["labels"]["kube"], "23")
        container = deployment["spec"]["template"]["spec"]["containers"][0]
        self.assertEqual(container["image"], "otel/agent:")
        found = rendering.origin(
            0, ("spec", "template", "spec", "containers", 0, "image")
        )
        self.assertIsNotNone(found)

    def test_chart_repository_dependencies_are_fetched(self):
        import http.server
        import threading

        archive = _chart_archive(
            "redis",
            "1.2.3",
            {
                "Chart.yaml": "apiVersion: v2\nname: redis\nversion: 1.2.3\n",
                "values.yaml": "port: 6379\n",
                "templates/svc.yaml": (
                    "apiVersion: v1\nkind: Service\nmetadata: {name: redis}\n"
                ),
            },
        )
        requested = []

        class Repository(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                requested.append(self.path)
                if self.path == "/index.yaml":
                    body = (
                        "apiVersion: v1\nentries:\n  redis:\n"
                        "    - name: redis\n      version: 1.2.3\n"
                        "      urls: [redis-1.2.3.tgz]\n"
                        "    - name: redis\n      version: 1.3.0\n"
                        "      urls: [redis-1.3.0.tgz]\n"
                    ).encode()
                elif self.path == "/redis-1.2.3.tgz":
                    body = archive
                else:
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Repository)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_port}"
        _write(
            self.root,
            {
                "app/Chart.yaml": (
                    "apiVersion: v2\nname: app\nversion: 1.0.0\n"
                    f"dependencies:\n  - name: redis\n    version: '^1.0.0'\n"
                    f"    repository: {url}\n"
                ),
                # The lock pins 1.2.3 although 1.3.0 matches.
                "app/Chart.lock": (
                    f"dependencies:\n- name: redis\n  repository: {url}\n"
                    "  version: 1.2.3\ndigest: sha256:0\ngenerated: '2026-01-01T00:00:00Z'\n"
                ),
                "app/templates/cm.yaml": (
                    "apiVersion: v1\nkind: ConfigMap\nmetadata: {name: app}\n"
                ),
            },
        )
        with unittest.mock.patch.dict(
            "os.environ", {"NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"}
        ):
            facts = deploy_facts.collect(self.root)
        self.assertEqual(facts.errors, [])
        (rendering,) = facts.renderings
        self.assertEqual(
            sorted(d["metadata"]["name"] for d in rendering.documents),
            ["app", "redis"],
        )
        self.assertIn("/redis-1.2.3.tgz", requested)
        # The archive is cached: a second analysis fetches nothing.
        requested.clear()
        deploy_facts._collect.cache_clear()
        (self.root / "app/templates/cm.yaml").touch()
        with unittest.mock.patch.dict(
            "os.environ", {"NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"}
        ):
            deploy_facts.collect(self.root)
        self.assertNotIn("/redis-1.2.3.tgz", requested)
        # Nothing is written into the repository.
        self.assertFalse((self.root / "app/charts").exists())


class MissingToolTests(unittest.TestCase):
    def test_missing_go_fails_loudly(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write(root, {"compose.yaml": "services:\n  a:\n    image: a\n"})
            with unittest.mock.patch.dict(
                "os.environ", {"DEEPTHOUGHT_GO": "", "PATH": directory}
            ):
                deploy_facts._collect.cache_clear()
                with self.assertRaises(deploy_facts.DeployToolsMissing):
                    deploy_facts.collect(root)


class BuildOnceTests(unittest.TestCase):
    def test_a_build_already_running_is_waited_for(self):
        order = []
        with tempfile.TemporaryDirectory() as directory:
            with (
                unittest.mock.patch.object(
                    deploy_facts, "cache_directory", return_value=Path(directory)
                ),
                unittest.mock.patch.object(
                    deploy_facts,
                    "_build",
                    side_effect=lambda timeout: order.append("built"),
                ),
            ):
                with deploy_facts._building():
                    waiting = threading.Thread(target=deploy_facts.build)
                    waiting.start()
                    waiting.join(0.3)
                    self.assertTrue(waiting.is_alive())
                    order.append("released")
                waiting.join()
        self.assertEqual(order, ["released", "built"])


if __name__ == "__main__":
    unittest.main()
