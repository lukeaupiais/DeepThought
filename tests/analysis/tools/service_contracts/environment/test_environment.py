"""Environment variables that Go, Python, JavaScript and TypeScript code
reads (READS_ENV)."""

import asyncio
import importlib.util
import tempfile
import unittest
from pathlib import Path

from deploy_tools_ready import needs_deploy_tools
from go_stubs import go_mod, go_stub_files, needs_go
from typescript_ready import needs_typescript

from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool
from deepthought.core.tools.evidence import get_rule

READY = all(
    importlib.util.find_spec(name)
    for name in (
        "tree_sitter",
        "tree_sitter_go",
        "tree_sitter_python",
        "tree_sitter_javascript",
        "tree_sitter_typescript",
    )
)

GO = """package main

import (
\t"os"
\t"syscall"
)

const addrKey = "CART_ADDR"

type env struct{}

func (env) Getenv(string) string { return "" }

func main() {
\tkafka := os.Getenv("KAFKA_ADDR")
\tcart, ok := os.LookupEnv(addrKey)
\tkey := "LOG_" + "LEVEL"
\tlevel, _ := syscall.Getenv(key)
\tvar e env
\te.Getenv("NOT_A_LOOKUP")
\t_, _, _, _ = kafka, cart, ok, level
}

func lookup(name string) string { return os.Getenv(name) }

func mustMapEnv(target *string, key string) {
\tv, ok := os.LookupEnv(key)
\tif !ok {
\t\tpanic(key)
\t}
\t*target = v
}

func required(key string) string {
\tvar v string
\tmustMapEnv(&v, key)
\treturn v
}

func renamed(key string) string {
\tkey = "PREFIX_" + key
\treturn os.Getenv(key)
}

func setup() {
\tvar addr string
\tmustMapEnv(&addr, "CURRENCY_ADDR")
\t_ = required("EMAIL_ADDR")
\t_ = lookup("SHIPPING_ADDR")
\t_ = renamed("NOT_PASSED_ON")
}
"""

PYTHON = """import os
from os import environ, getenv as get

DEFAULT_KEY = "QUOTE_ADDR"

def connect():
    host = os.environ["CART_HOST"]
    port = os.getenv("CART_PORT", "7070")
    quote = environ.get(DEFAULT_KEY)
    os.environ["CHILD_ONLY"] = "1"
    if "DEBUG" in os.environ:
        pass
    return get("REGION"), host, port, quote

def lookup(name):
    return os.environ.get(name)
"""

PYTHON_OTHER = """class Config:
    environ = {}

    def value(self):
        return self.environ.get("NOT_THE_ENVIRONMENT")
"""

TYPESCRIPT = """const { API_URL, PORT: port = "3000" } = process.env;
const key = "FLAGD_HOST";

export function settings() {
  return {
    flagd: process.env[key],
    kafka: process.env.KAFKA_ADDR,
    base: import.meta.env.VITE_BASE,
    api: API_URL,
    port,
  };
}
"""

JAVASCRIPT_SHADOWED = """function run(process) {
  return process.env.NOT_NODE;
}
module.exports = { run };
"""

FILES = {
    "checkout/go.mod": "module checkout\n\ngo 1.22\n",
    "checkout/main.go": GO,
    # Only the module's helpers name the lookup in this file.
    "checkout/config.go": 'package main\n\nfunc load(c *string) {\n\tmustMapEnv(c, "PAYMENT_ADDR")\n}\n',
    "recommendation/app.py": PYTHON,
    "recommendation/config.py": PYTHON_OTHER,
    "frontend/settings.ts": TYPESCRIPT,
    "frontend/runner.js": JAVASCRIPT_SHADOWED,
}


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
@needs_go
@needs_typescript
class EnvironmentReadTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        root = Path(self.directory.name)
        for name, text in FILES.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        self.output = asyncio.run(ServiceContractTool(root).analyze("r"))

    def tearDown(self):
        self.directory.cleanup()

    def test_reads(self):
        reads = sorted(
            (
                r.target_match["qualified_name"].rsplit("::", 1)[-1],
                r.properties["file_path"],
                r.properties["line"],
                r.properties["function"],
                r.source_match["qualified_name"].split("::")[-2],
            )
            for r in self.output.relationships
            if r.type == "READS_ENV"
        )
        self.maxDiff = None
        self.assertEqual(
            reads,
            [
                (
                    "API_URL",
                    "frontend/settings.ts",
                    1,
                    "process.env",
                    "frontend/settings.ts",
                ),
                ("CART_ADDR", "checkout/main.go", 16, "os.LookupEnv", "main"),
                ("CART_HOST", "recommendation/app.py", 7, "os.environ", "connect"),
                ("CART_PORT", "recommendation/app.py", 8, "os.getenv", "connect"),
                # Helpers that pass a parameter on to the lookup, directly
                # or through another helper; renamed() rewrites it first.
                ("CURRENCY_ADDR", "checkout/main.go", 47, "os.LookupEnv", "setup"),
                ("DEBUG", "recommendation/app.py", 11, "os.environ", "connect"),
                ("EMAIL_ADDR", "checkout/main.go", 48, "os.LookupEnv", "setup"),
                ("FLAGD_HOST", "frontend/settings.ts", 6, "process.env", "settings"),
                ("KAFKA_ADDR", "checkout/main.go", 15, "os.Getenv", "main"),
                ("KAFKA_ADDR", "frontend/settings.ts", 7, "process.env", "settings"),
                ("LOG_LEVEL", "checkout/main.go", 18, "syscall.Getenv", "main"),
                ("PAYMENT_ADDR", "checkout/config.go", 4, "os.LookupEnv", "load"),
                (
                    "PORT",
                    "frontend/settings.ts",
                    1,
                    "process.env",
                    "frontend/settings.ts",
                ),
                ("QUOTE_ADDR", "recommendation/app.py", 9, "os.environ.get", "connect"),
                ("REGION", "recommendation/app.py", 13, "os.getenv", "connect"),
                ("SHIPPING_ADDR", "checkout/main.go", 49, "os.Getenv", "setup"),
                ("VITE_BASE", "frontend/settings.ts", 8, "import.meta.env", "settings"),
            ],
        )
        self.assertEqual(
            sorted(
                (r.properties["line"], r.properties["via"])
                for r in self.output.relationships
                if r.type == "READS_ENV" and "via" in r.properties
            ),
            [(4, "mustMapEnv"), (47, "mustMapEnv"), (48, "required"), (49, "lookup")],
        )
        variables = sorted(
            n.properties["name"]
            for n in self.output.nodes
            if "EnvironmentVariable" in n.labels
        )
        self.assertEqual(len(variables), len(set(variables)))
        self.assertEqual(variables[0], "API_URL")

    def test_rules(self):
        self.assertEqual(
            get_rule("service-contracts.env-go-os-getenv").evidence_type, "resolved"
        )
        self.assertEqual(
            get_rule("service-contracts.env-python-os-environ-get").evidence_type,
            "pattern_matched",
        )
        self.assertEqual(
            get_rule("service-contracts.env-script-process-env").evidence_type,
            "pattern_matched",
        )


MANAGER = """package manager

import corev1 "k8s.io/api/core/v1"

const classKey = "WORKSPACE_CLASS"

func environment(class string) []corev1.EnvVar {
\tresult := []corev1.EnvVar{}
\tresult = append(result, corev1.EnvVar{Name: classKey, Value: class})
\tresult = append(result, corev1.EnvVar{Name: "WORKSPACE_" + "URL"})
\treturn result
}
"""


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
@needs_go
class EnvironmentSetTests(unittest.TestCase):
    def test_a_container_env_literal_sets_the_variable(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            files = {
                **go_stub_files(),
                "manager/go.mod": go_mod(
                    "example.test/manager", "k8s.io/api", "k8s.io/apimachinery"
                ),
                "manager/env.go": MANAGER,
            }
            for name, text in files.items():
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text(text, encoding="utf-8")
            output = asyncio.run(ServiceContractTool(root).analyze("r"))
        sets = sorted(
            (
                r.target_match["qualified_name"].rsplit("::", 1)[-1],
                r.properties["line"],
                r.properties["function"],
                r.source_match["qualified_name"].split("::")[-2],
                r.properties["rule_id"],
            )
            for r in output.relationships
            if r.type == "SETS_ENV"
        )
        self.assertEqual(
            sets,
            [
                (
                    "WORKSPACE_CLASS",
                    9,
                    "corev1.EnvVar",
                    "environment",
                    "service-contracts.env-go-set-corev1-envvar",
                ),
                (
                    "WORKSPACE_URL",
                    10,
                    "corev1.EnvVar",
                    "environment",
                    "service-contracts.env-go-set-corev1-envvar",
                ),
            ],
        )


LIBRARY = {
    "compose.yaml": "services:\n  app:\n    build: ./app\n"
    "    environment:\n      LIB_HOST: lib:9000\n      LIB_PORT: '9000'\n"
    "      LIB_REGION: eu\n",
    "app/go.mod": "module example.test/app\n\ngo 1.22\n\n"
    "require example.test/lib v1.0.0\n",
    "app/vendor/modules.txt": "# example.test/lib v1.0.0\n## explicit\nexample.test/lib\n",
    "app/vendor/example.test/lib/lib.go": 'package lib\n\nimport "os"\n\n'
    'const hostVariable = "LIB_HOST"\n\n'
    'func Dial() string {\n\tif os.Getenv("LIB_DEBUG") != "" {\n'
    '\t\treturn ""\n\t}\n\treturn address()\n}\n\n'
    "func address() string { return os.Getenv(hostVariable) }\n\n"
    # Set by the deployment, but read only where main.go never calls.
    'func Unused() string { return os.Getenv("LIB_PORT") }\n\n'
    # Reached through an interface method: the package's type implementing
    # it reads the variable.
    "type source interface{ Value() string }\n\n"
    "type fromEnv struct{}\n\n"
    'func (fromEnv) Value() string { return os.Getenv("LIB_REGION") }\n\n'
    "func Region(s source) string { return s.Value() }\n",
    # The type checker reads this file for its own lookup; main.go is
    # matched by its imports.
    "app/config.go": 'package main\n\nimport "os"\n\n'
    'var mode = os.Getenv("APP_MODE")\n',
    "app/main.go": "package main\n\n"
    'import "example.test/lib"\n\n'
    "func connect() string {\n\treturn lib.Dial()\n}\n\n"
    "func main() { println(connect(), lib.Dial(), lib.Region(nil)) }\n",
}


@needs_go
@needs_deploy_tools
class LibraryReadTests(unittest.TestCase):
    def test_a_library_reading_a_deployed_variable_reads_it_where_called(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, text in LIBRARY.items():
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text(text, encoding="utf-8")
            output = asyncio.run(ServiceContractTool(root).analyze("r"))
        reads = sorted(
            (
                r.target_match["qualified_name"].rsplit("::", 1)[-1],
                r.properties["file_path"],
                r.properties["line"],
                r.source_match["qualified_name"].split("::")[-2],
                r.properties["via"],
                r.properties["rule_id"],
            )
            for r in output.relationships
            if r.type == "READS_ENV" and r.properties["function"].startswith("library")
        )
        # Each function calling the library reads the variable a deployment
        # sets that the called function reaches, once; the library's own
        # debug switch nothing sets, and LIB_PORT, read in a function the
        # call never reaches, are left out.
        self.assertEqual(
            reads,
            [
                *(
                    (
                        "LIB_HOST",
                        "app/main.go",
                        line,
                        function,
                        "example.test/lib lib.go:14",
                        "service-contracts.env-go-library",
                    )
                    for line, function in ((6, "connect"), (9, "main"))
                ),
                (
                    "LIB_REGION",
                    "app/main.go",
                    9,
                    "main",
                    "example.test/lib lib.go:22",
                    "service-contracts.env-go-library",
                ),
            ],
        )


if __name__ == "__main__":
    unittest.main()


TABLE = {
    "app/go.mod": "module example.test/app\n\ngo 1.22\n",
    "app/options.go": """package main

import (
	"os"
	"strings"
)

type option struct{ value string }

type options struct{ table map[string]*option }

func newOptions() *options {
	return &options{table: map[string]*option{
		"LISTEN_ADDR": {},
		"LOG_LEVEL":   {},
	}}
}

func (o *options) parse() {
	o.lines(os.Environ())
}

func (o *options) lines(entries []string) {
	for _, line := range entries {
		key, value, _ := strings.Cut(line, "=")
		key = strings.TrimSpace(key)
		o.set(key, value)
	}
}

func (o *options) set(key, value string) {
	if field, ok := o.table[key]; ok {
		field.value = value
	}
}

func (o *options) logLevel() string { return o.table["LOG_LEVEL"].value }

var seen = map[string]bool{"HOME": true}

// A name with its prefix cut off is not the variable's name.
func prefixed() {
	for _, e := range os.Environ() {
		name := strings.TrimPrefix(e, "APP_")
		_ = seen[name]
	}
}

func main() {
	o := newOptions()
	o.parse()
	prefixed()
	println(o.logLevel())
}
""",
}


@needs_go
class EnvironmentTableTests(unittest.TestCase):
    def test_names_of_a_table_the_environment_is_matched_against(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, text in TABLE.items():
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text(text, encoding="utf-8")
            output = asyncio.run(ServiceContractTool(root).analyze("r"))
        reads = sorted(
            (
                r.target_match["qualified_name"].rsplit("::", 1)[-1],
                r.properties["line"],
                r.source_match["qualified_name"].split("::")[-2],
                r.properties["function"],
            )
            for r in output.relationships
            if r.type == "READS_ENV"
        )
        self.assertEqual(
            reads,
            [
                ("LISTEN_ADDR", 14, "newOptions", "os.Environ"),
                ("LOG_LEVEL", 15, "newOptions", "os.Environ"),
                ("LOG_LEVEL", 37, "options.logLevel", "os.Environ"),
            ],
        )
