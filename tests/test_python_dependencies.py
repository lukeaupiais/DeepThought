import base64
import hashlib
import importlib.util
import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path

from deepthought.analysis.tools.scip import indexers
from deepthought.analysis.adapters.languages.python.dependencies import (
    _one_release_each,
    _drop_replaced_metadata,
    _drop_standard_modules,
    declared,
    lockfiles,
    project_directories,
)


def wheel(directory, name, version, files, requires=()):
    """A minimal pure-Python wheel, written by hand so no build runs."""
    dist = f"{name}-{version}.dist-info"
    entries = dict(files)
    entries[f"{dist}/METADATA"] = (
        f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n"
        + "".join(f"Requires-Dist: {r}\n" for r in requires)
    )
    entries[f"{dist}/WHEEL"] = (
        "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\n"
        "Tag: py3-none-any\n"
    )
    record = []
    for path, content in entries.items():
        digest = base64.urlsafe_b64encode(
            hashlib.sha256(content.encode()).digest()
        ).rstrip(b"=")
        record.append(f"{path},sha256={digest.decode()},{len(content.encode())}")
    record.append(f"{dist}/RECORD,,")
    entries[f"{dist}/RECORD"] = "\n".join(record) + "\n"
    target = Path(directory) / f"{name}-{version}-py3-none-any.whl"
    with zipfile.ZipFile(target, "w") as archive:
        for path, content in entries.items():
            archive.writestr(path, content)
    return target


class DeclaredTest(unittest.TestCase):
    def test_reads_requirements_pyproject_and_setup_cfg_but_not_paths(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            (root / "requirements.txt").write_text(
                "# pinned\nflask==3.0.0\n-r requirements-dev.txt\n"
                "-e .\n./vendor/pkg\ngit+https://example.com/x.git\n"
                "local @ file:///tmp/x\n"
            )
            (root / "requirements-dev.txt").write_text(
                "pytest>=8 ; python_version>'3'\n"
            )
            (root / "setup.cfg").write_text(
                "[options]\ninstall_requires =\n    attrs\n"
                "[options.extras_require]\nfast = orjson\n"
            )
            (root / "pyproject.toml").write_text(
                '[project]\nname = "app"\ndependencies = ["sqlalchemy[asyncio]>=2"]\n'
                '[project.optional-dependencies]\ndb = ["psycopg"]\n'
            )
            found = declared(root)
        # pyproject.toml is read on every Python (tomli on 3.10).
        expected = [
            "attrs",
            "flask==3.0.0",
            "orjson",
            "pytest>=8 ; python_version>'3'",
            "psycopg",
            "sqlalchemy[asyncio]>=2",
        ]
        self.assertEqual(found, sorted(expected))


    def test_requirements_written_with_a_byte_order_mark_are_decoded(self):
        # pip freeze redirected in Windows PowerShell writes UTF-16 with a BOM
        # and CRLF line ends; pip reads it by the BOM.
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            (root / "requirements.txt").write_bytes(
                "Django==3.1.7\r\ndjango-allauth==0.44.0\r\n".encode("utf-16")
            )
            (root / "requirements-dev.txt").write_bytes(
                "\ufeffpytest==8.0\n".encode("utf-8")
            )
            found = declared(root)
        self.assertEqual(
            found, ["Django==3.1.7", "django-allauth==0.44.0", "pytest==8.0"]
        )


class StandardModulesTest(unittest.TestCase):
    def test_backports_of_standard_modules_are_not_left_on_the_path(self):
        with tempfile.TemporaryDirectory() as directory:
            site = Path(directory)
            (site / "typing.py").write_text("raise ImportError\n")
            (site / "enum").mkdir()
            (site / "enum" / "__init__.py").write_text("")
            (site / "typing-3.7.4.3.dist-info").mkdir()
            (site / "flask").mkdir()
            (site / "flask" / "__init__.py").write_text("")
            (site / "six.py").write_text("")
            self.assertEqual(_drop_standard_modules(site), ["enum", "typing"])
            self.assertEqual(
                sorted(p.name for p in site.iterdir()),
                ["flask", "six.py", "typing-3.7.4.3.dist-info"],
            )


class ReplacedMetadataTest(unittest.TestCase):
    def test_only_the_last_installed_release_stays_listed(self):
        with tempfile.TemporaryDirectory() as directory:
            site = Path(directory)
            for name, installed in (
                ("google_crc32c-1.9.1.dist-info", 1),
                ("google_crc32c-1.7.0.dist-info", 2),
                ("flask-3.0.0.dist-info", 1),
            ):
                (site / name).mkdir()
                (site / name / "RECORD").write_text("")
                os.utime(site / name / "RECORD", ns=(installed, installed))
            _drop_replaced_metadata(site)
            self.assertEqual(
                sorted(p.name for p in site.iterdir()),
                ["flask-3.0.0.dist-info", "google_crc32c-1.7.0.dist-info"],
            )


class NestedProjectsTest(unittest.TestCase):
    def test_every_service_declares_but_not_hidden_dirs_or_environments(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            (root / "requirements.txt").write_text("flask\n")
            for service, requirement in (("api", "attrs"), ("worker", "celery")):
                (root / "services" / service).mkdir(parents=True)
                (root / "services" / service / "requirements.txt").write_text(
                    requirement + "\n"
                )
            (root / "services" / "worker" / "setup.cfg").write_text(
                "[options]\ninstall_requires =\n    redis\n"
            )
            for skipped in (".tox/py", "node_modules/x", "venv/lib"):
                (root / skipped).mkdir(parents=True)
                (root / skipped / "requirements.txt").write_text("unwanted\n")
            (root / "venv" / "pyvenv.cfg").write_text("home = /usr/bin\n")
            self.assertEqual(
                project_directories(root),
                [".", "services/api", "services/worker"],
            )
            self.assertEqual(declared(root), ["attrs", "celery", "flask", "redis"])


@unittest.skipUnless(importlib.util.find_spec("tomllib"), "Python 3.11+")
class LockfileTest(unittest.TestCase):
    def declared(self, files):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            for name, text in files.items():
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text(text)
            return declared(root), lockfiles(root)

    def test_uv_lock_pins_registry_packages_in_place_of_ranges(self):
        found, locks = self.declared(
            {
                "pyproject.toml": '[project]\nname = "app"\ndependencies = ["fastapi>=0.1"]\n',
                "uv.lock": (
                    'version = 1\n[[package]]\nname = "app"\nversion = "0.1.0"\n'
                    'source = { editable = "." }\n'
                    '[[package]]\nname = "fastapi"\nversion = "0.115.0"\n'
                    'source = { registry = "https://pypi.org/simple" }\n'
                    '[[package]]\nname = "starlette"\nversion = "0.38.6"\n'
                    'source = { registry = "https://pypi.org/simple" }\n'
                    '[[package]]\nname = "tool"\nversion = "1.0"\n'
                    'source = { git = "https://example.com/tool.git" }\n'
                ),
            }
        )
        self.assertEqual(found, ["fastapi==0.115.0", "starlette==0.38.6"])
        self.assertEqual(locks, ["uv.lock"])

    def test_uv_lock_pins_carry_the_markers_of_every_edge_to_them(self):
        # uv keeps markers on dependency edges: hatchet's pywin32==311 (only
        # where sys_platform == 'win32') has no Linux wheel.
        reg = 'source = { registry = "https://pypi.org/simple" }\n'
        found, _ = self.declared(
            {
                "pyproject.toml": '[project]\nname = "app"\ndependencies = ["sdk"]\n',
                "uv.lock": (
                    'version = 1\n[[package]]\nname = "app"\nversion = "0.1.0"\n'
                    'source = { editable = "." }\n'
                    'dependencies = [{ name = "sdk" }]\n'
                    "[package.optional-dependencies]\n"
                    'win = [{ name = "pywin32", marker = "sys_platform == \'win32\'" }]\n'
                    '[[package]]\nname = "sdk"\nversion = "1.0"\n'
                    + reg
                    + "dependencies = ["
                    '{ name = "Backports_Runner", marker = "python_full_version < \'3.11\'" }, '
                    '{ name = "pywin32", marker = "os_name == \'nt\'" }, '
                    '{ name = "extra-only", marker = "extra == \'x\'" }]\n'
                    '[[package]]\nname = "backports-runner"\nversion = "1.2.0"\n'
                    + reg
                    + '[[package]]\nname = "pywin32"\nversion = "311"\n'
                    + reg
                    + '[[package]]\nname = "extra-only"\nversion = "2.0"\n'
                    + reg
                ),
            }
        )
        self.assertEqual(
            found,
            [
                "backports-runner==1.2.0 ; (python_full_version < '3.11')",
                "extra-only==2.0",
                "pywin32==311 ; (os_name == 'nt') or (sys_platform == 'win32')",
                "sdk==1.0",
            ],
        )

    def test_a_removed_pin_gets_the_nearest_release(self):
        from deepthought.analysis.adapters.languages.python.dependencies import (
            _available_versions,
            _nearest_version,
        )

        listed = "sdk (0.2.1)\nAvailable versions: 0.2.1, 0.1.55, 0.1.52, 0.1.60rc1\n"
        available = _available_versions(listed)
        self.assertEqual(_nearest_version("0.1.54", available), "0.1.55")
        self.assertEqual(_nearest_version("0.3", available), "0.2.1")
        self.assertIsNone(_nearest_version("1.0rc1", available))

    def test_poetry_lock_keeps_markers_and_private_indexes(self):
        found, locks = self.declared(
            {
                "svc/pyproject.toml": '[tool.poetry.dependencies]\nflask = "^2"\n',
                "svc/poetry.lock": (
                    '[[package]]\nname = "flask"\nversion = "2.3.3"\n'
                    '[[package]]\nname = "colorama"\nversion = "0.4.6"\n'
                    "markers = \"platform_system == 'Windows'\"\n"
                    '[[package]]\nname = "internal"\nversion = "3.0"\n'
                    '[package.source]\ntype = "legacy"\nurl = "https://pypi.example"\n'
                    'reference = "corp"\n'
                    '[[package]]\nname = "local"\nversion = "0.1"\n'
                    '[package.source]\ntype = "directory"\nurl = "../local"\n'
                ),
            }
        )
        self.assertEqual(
            found,
            [
                "colorama==0.4.6 ; platform_system == 'Windows'",
                "flask==2.3.3",
                "internal==3.0",
            ],
        )
        self.assertEqual(locks, ["svc/poetry.lock"])

    def test_pipfile_lock_and_pipfile(self):
        found, locks = self.declared(
            {
                "a/Pipfile.lock": json.dumps(
                    {
                        "default": {
                            "requests": {"version": "==2.32.3"},
                            "pywin32": {
                                "version": "==306",
                                "markers": "sys_platform == 'win32'",
                            },
                            "mine": {"path": ".", "editable": True},
                        },
                        "develop": {"pytest": {"version": "==8.3.3"}},
                    }
                ),
                "b/Pipfile": (
                    '[packages]\ndjango = ">=4.2,<5"\nrequests = "*"\n'
                    'celery = {version = "==5.3.0", extras = ["redis"]}\n'
                    'lib = {git = "https://example.com/lib.git"}\n'
                    '[dev-packages]\nblack = "*"\n'
                ),
            }
        )
        self.assertEqual(
            found,
            [
                "black",
                "celery[redis]==5.3.0",
                "django>=4.2,<5",
                "pytest==8.3.3",
                "pywin32==306 ; sys_platform == 'win32'",
                "requests",
                "requests==2.32.3",
            ],
        )
        self.assertEqual(locks, ["a/Pipfile.lock"])


class PoetryTest(unittest.TestCase):
    @unittest.skipUnless(importlib.util.find_spec("tomllib"), "Python 3.11+")
    def test_poetry_and_dependency_groups_become_pep_508(self):
        with tempfile.TemporaryDirectory() as scratch:
            (Path(scratch) / "pyproject.toml").write_text(
                "[tool.poetry.dependencies]\n"
                'python = "^3.10"\n'
                'flask = "^2.3.1"\n'
                'pydantic = "^0.10"\n'
                'celery = { version = "~5.3", extras = ["redis"] }\n'
                'local = { path = "../local" }\n'
                'tool = { git = "https://example.com/tool.git" }\n'
                "[tool.poetry.group.test.dependencies]\n"
                'pytest = "*"\n'
                "[dependency-groups]\n"
                'lint = ["ruff==0.15.18", { include-group = "test" }]\n'
            )
            found = declared(scratch)
        self.assertEqual(
            found,
            [
                "celery[redis]>=5.3,<5.4",
                "flask>=2.3.1,<3",
                "pydantic>=0.10,<0.11",
                "pytest",
                "ruff==0.15.18",
            ],
        )


@unittest.skipUnless(
    indexers.locate(indexers.INDEXERS["scip-python"])
    and importlib.util.find_spec("google.protobuf"),
    "Install scip-python and the scip extra",
)
class InstalledDependenciesTest(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        base = Path(self.scratch.name)
        self.root, self.wheels, self.out = base / "work", base / "wheels", base / "out"
        for d in (self.root, self.wheels, self.out):
            d.mkdir()
        wheel(
            self.wheels,
            "tinylib",
            "1.0",
            {
                "tinylib/__init__.py": "class Thing:\n    def go(self):\n        return 1\n"
            },
        )
        (self.root / "main.py").write_text(
            "from tinylib import Thing\n\n\ndef run():\n    t = Thing()\n    return t.go()\n"
        )
        # Offline: pip reads its index settings from the environment.
        self.environ = {
            **os.environ,
            "PIP_NO_INDEX": "1",
            "PIP_FIND_LINKS": str(self.wheels),
        }

    def index(self):
        report = indexers.index_workspace(
            self.root, self.out, languages=("python",), environ=self.environ
        )
        (run,) = report["runs"]
        return report, run

    def external_symbols(self, run):
        from deepthought.analysis.tools.scip.proto import scip_pb2

        index = scip_pb2.Index()
        index.ParseFromString(Path(run["index"]).read_bytes())
        return {
            o.symbol
            for d in index.documents
            for o in d.occurrences
            if "tinylib" in o.symbol
        }

    def test_declared_wheels_type_library_calls(self):
        (self.root / "requirements.txt").write_text("tinylib==1.0\n")
        report, run = self.index()
        self.assertEqual(run["status"], "indexed", run["detail"])
        self.assertEqual(run["dependencies"]["status"], "installed")
        self.assertEqual(run["dependencies"]["packages"], ["tinylib==1.0"])
        self.assertNotIn("warning", report["coverage"]["main.py"])
        # The method call on the instance names the library's method.
        self.assertTrue(
            any(s.endswith("Thing#go().") for s in self.external_symbols(run)),
            self.external_symbols(run),
        )
        receipt = Path(run["index"] + ".sources.json").read_text()
        self.assertIn("tinylib==1.0", receipt)

    def test_a_requirement_without_a_wheel_is_named_on_each_file(self):
        (self.root / "requirements.txt").write_text("tinylib==1.0\nnowheel==2.0\n")
        report, run = self.index()
        self.assertEqual(run["status"], "indexed", run["detail"])
        self.assertEqual(run["dependencies"]["status"], "partial")
        self.assertEqual(run["dependencies"]["failed"], ["nowheel==2.0"])
        self.assertEqual(
            report["coverage"]["main.py"]["warning"], "dependencies_unavailable"
        )
        self.assertEqual(indexers.failed_files(report), {})

    def test_a_wheel_whose_dependency_has_none_still_types_calls(self):
        # Like instana, whose wheel needs fysom, which has no wheel.
        wheel(
            self.wheels,
            "needy",
            "1.0",
            {
                "needy/__init__.py": "class Probe:\n    def ping(self):\n        return 1\n"
            },
            requires=["nowheel"],
        )
        (self.root / "requirements.txt").write_text("tinylib==1.0\nneedy==1.0\n")
        (self.root / "probe.py").write_text(
            "from needy import Probe\n\n\ndef run():\n    return Probe().ping()\n"
        )
        report, run = self.index()
        self.assertEqual(run["status"], "indexed", run["detail"])
        self.assertEqual(run["dependencies"]["status"], "partial")
        self.assertEqual(run["dependencies"]["failed"], [])
        self.assertEqual(run["dependencies"]["without_dependencies"], ["needy==1.0"])
        self.assertEqual(
            run["dependencies"]["packages"], ["needy==1.0", "tinylib==1.0"]
        )
        self.assertEqual(
            report["coverage"]["probe.py"]["warning"], "dependencies_unavailable"
        )
        from deepthought.analysis.tools.scip.proto import scip_pb2

        index = scip_pb2.Index()
        index.ParseFromString(Path(run["index"]).read_bytes())
        symbols = {o.symbol for d in index.documents for o in d.occurrences}
        self.assertTrue(
            any("needy" in s and s.endswith("Probe#ping().") for s in symbols),
            sorted(s for s in symbols if "needy" in s),
        )

    def test_django_gets_its_type_stubs_without_their_dependencies(self):
        for name, version, requires in (
            ("Django", "5.2.1", ()),
            ("django_stubs", "5.2.0", ("Django>=9",)),
            ("django_stubs", "5.3.0", ()),
            ("django_stubs_ext", "5.2.0", ("Django>=9",)),
        ):
            wheel(
                self.wheels,
                name,
                version,
                {f"{name.lower()}/__init__.py": ""},
                requires,
            )
        (self.root / "requirements.txt").write_text("tinylib==1.0\nDjango==5.2.1\n")
        report, run = self.index()
        self.assertEqual(run["status"], "indexed", run["detail"])
        self.assertEqual(run["dependencies"]["status"], "installed")
        self.assertEqual(
            run["dependencies"]["stubs"],
            ["django-stubs<5.3", "django-stubs-ext<5.3"],
        )
        # The newest stubs of the project's Django release, and its Django.
        self.assertEqual(
            run["dependencies"]["packages"],
            [
                "Django==5.2.1",
                "django_stubs==5.2.0",
                "django_stubs_ext==5.2.0",
                "tinylib==1.0",
            ],
        )

    def test_a_service_below_the_root_gets_its_declared_packages(self):
        service = self.root / "services" / "api"
        service.mkdir(parents=True)
        (self.root / "main.py").rename(service / "main.py")
        (service / "requirements.txt").write_text("tinylib==1.0\n")
        report, run = self.index()
        self.assertEqual(run["status"], "indexed", run["detail"])
        self.assertEqual(run["dependencies"]["projects"], ["services/api"])
        self.assertEqual(run["dependencies"]["packages"], ["tinylib==1.0"])
        self.assertTrue(
            any(s.endswith("Thing#go().") for s in self.external_symbols(run)),
            self.external_symbols(run),
        )

    def test_a_nested_project_reads_the_workspace_package_it_requires(self):
        # flask's examples/tutorial requires flask: the workspace's own source,
        # not a release installed over it; flask's own requirements stand in.
        (self.root / "main.py").unlink()
        (self.root / "pyproject.toml").write_text(
            '[project]\nname = "My_Lib"\ndependencies = ["tinylib==1.0"]\n'
        )
        (self.root / "src" / "my_lib").mkdir(parents=True)
        (self.root / "src" / "my_lib" / "__init__.py").write_text(
            "from tinylib import Thing\n\n\ndef make():\n    return Thing()\n"
        )
        app = self.root / "examples" / "app"
        (app / "app").mkdir(parents=True)
        (app / "pyproject.toml").write_text(
            '[project]\nname = "app"\ndependencies = ["my-lib>=1"]\n'
        )
        (app / "app" / "__init__.py").write_text("")
        (app / "app" / "views.py").write_text(
            "from app import __name__ as package\nfrom my_lib import make\n\n\n"
            "def run():\n    return make().go()\n"
        )
        report = indexers.index_workspace(
            self.root, self.out, languages=("python",), environ=self.environ
        )
        runs = {r.get("module"): r for r in report["runs"]}
        run = runs["examples/app"]
        self.assertEqual(run["status"], "indexed", run["detail"])
        self.assertEqual(run["dependencies"]["provided"], ["my-lib>=1"])
        self.assertEqual(run["dependencies"]["packages"], ["tinylib==1.0"])
        self.assertEqual(run["dependencies"]["status"], "installed")
        self.assertEqual(
            report["coverage"]["examples/app/app/views.py"]["status"], "covered"
        )
        from deepthought.analysis.tools.scip.proto import scip_pb2

        def occurrences(run):
            index = scip_pb2.Index()
            index.ParseFromString(Path(run["index"]).read_bytes())
            return [o for d in index.documents for o in d.occurrences]

        symbols = {o.symbol for o in occurrences(run)}
        # The workspace's function keeps the symbol the root's run defines,
        # so the call binds to its definition there.
        defined = {
            o.symbol
            for o in occurrences(runs[None])
            if o.symbol_roles & 1 and o.symbol.endswith("make().")
        }
        self.assertTrue(defined and defined <= symbols, (defined, symbols))
        self.assertTrue(any(s.endswith("Thing#go().") for s in symbols))

    def test_undeclared_libraries_stay_unresolved(self):
        # Nothing declared, so nothing is installed for the indexer.
        report, run = self.index()
        self.assertEqual(run["dependencies"]["status"], "none")
        self.assertFalse(
            any(s.endswith("Thing#go().") for s in self.external_symbols(run))
        )


if __name__ == "__main__":
    unittest.main()


class KeptEnvironmentTests(unittest.TestCase):
    def test_an_install_is_closed_only_when_requirements_pin_every_package(self):
        from deepthought.analysis.adapters.languages.python.dependencies import _closed

        pinned = {
            "requirements": ["Attrs==25.3.0", "fastapi[standard]>=0.1", "fastapi==0.2"],
            "packages": ["attrs==25.3.0", "fastapi==0.2"],
        }
        self.assertTrue(_closed(pinned))
        # A package no requirement pins was pip's choice.
        self.assertFalse(
            _closed({**pinned, "packages": pinned["packages"] + ["idna==3.7"]})
        )
        # Installed at another release than the pin (a stand-in).
        self.assertFalse(
            _closed({**pinned, "packages": ["attrs==25.4.0", "fastapi==0.2"]})
        )
        self.assertFalse(_closed({**pinned, "packages": []}))


class OneReleaseEachTest(unittest.TestCase):
    def test_newest_pin_kept_and_ranges_give_way_to_pins(self):
        kept, merged = _one_release_each(
            [
                "attrs==25.3.0",
                "attrs==26.1.0",
                "aiohttp>=3.10,<4",
                "aiohttp==3.14.1",
                "click>=8",
                "numpy==1.26.4; python_version < '3.10'",
                "numpy==2.3.0",
                "zipp==3.9.0",
                "zipp==3.10.0",
            ]
        )
        self.assertEqual(
            kept,
            [
                "aiohttp==3.14.1",
                "attrs==26.1.0",
                "click>=8",
                "numpy==1.26.4; python_version < '3.10'",
                "numpy==2.3.0",
                "zipp==3.10.0",
            ],
        )
        self.assertIn({"kept": "attrs==26.1.0", "dropped": ["attrs==25.3.0"]}, merged)
        self.assertIn({"kept": "zipp==3.10.0", "dropped": ["zipp==3.9.0"]}, merged)
        self.assertIn(
            {"kept": "aiohttp==3.14.1", "dropped": ["aiohttp>=3.10,<4"]}, merged
        )

    def test_range_stays_when_only_a_conditional_pin_exists(self):
        kept, merged = _one_release_each(
            ["numpy>=1.20", "numpy==1.26.4; python_version < '3.10'"]
        )
        self.assertEqual(
            kept, ["numpy==1.26.4; python_version < '3.10'", "numpy>=1.20"]
        )
        self.assertEqual(merged, [])


class StandInTest(unittest.TestCase):
    def test_a_removed_locked_release_is_replaced_without_moving_other_pins(self):
        from deepthought.analysis.adapters.languages.python.dependencies import (
            _closed,
            install,
        )

        with tempfile.TemporaryDirectory() as scratch:
            base = Path(scratch)
            root, wheels, out = base / "work", base / "wheels", base / "out"
            for d in (root, wheels, out):
                d.mkdir()
            # The lockfile pins lib 1.0, which the index no longer serves;
            # lib 1.1 asks for a newer helper than the one locked.
            wheel(wheels, "lib", "1.1", {"lib/__init__.py": ""}, ["helper>=2"])
            wheel(wheels, "helper", "1.0", {"helper/__init__.py": ""})
            wheel(wheels, "helper", "2.0", {"helper/__init__.py": ""})
            (root / "uv.lock").write_text(
                'version = 1\n[[package]]\nname = "lib"\nversion = "1.0"\n'
                'source = { registry = "https://pypi.org/simple" }\n'
                '[[package]]\nname = "helper"\nversion = "1.0"\n'
                'source = { registry = "https://pypi.org/simple" }\n'
            )
            outcome = install(
                root,
                out,
                environ={
                    **os.environ,
                    "PIP_NO_INDEX": "1",
                    "PIP_FIND_LINKS": str(wheels),
                    "DEEPTHOUGHT_CACHE": str(base / "cache"),
                },
            )
        self.assertEqual(outcome["packages"], ["helper==1.0", "lib==1.1"])
        self.assertEqual(
            outcome["substituted"], [{"locked": "lib==1.0", "installed": "lib==1.1"}]
        )
        self.assertTrue(_closed(outcome))


class SettledTest(unittest.TestCase):
    """A partial install whose missing package the index lists, but with no
    installable wheel, is settled: another install would come out the same,
    so what was indexed with it may be kept."""

    def install(self, sources):
        from deepthought.analysis.adapters.languages.python.dependencies import (
            install,
        )

        with tempfile.TemporaryDirectory() as scratch:
            base = Path(scratch)
            root, wheels, out = base / "work", base / "wheels", base / "out"
            for d in (root, wheels, out):
                d.mkdir()
            wheel(wheels, "lib", "1.0", {"lib/__init__.py": ""})
            if sources:
                # Only a source release: --only-binary installs refuse it.
                (wheels / "sourceonly-1.0.tar.gz").write_bytes(b"")
            (root / "requirements.txt").write_text("lib\nsourceonly\n")
            return install(
                root,
                out,
                environ={
                    **os.environ,
                    "PIP_NO_INDEX": "1",
                    "PIP_FIND_LINKS": str(wheels),
                    "DEEPTHOUGHT_CACHE": str(base / "cache"),
                },
            )

    def test_a_package_without_a_wheel_settles_the_install(self):
        outcome = self.install(sources=True)
        self.assertEqual(outcome["status"], "partial")
        self.assertTrue(outcome["settled"])
        self.assertTrue(indexers._dependencies_complete(outcome, outcome["settled"]))

    def test_a_package_the_index_does_not_answer_for_is_installed_again(self):
        outcome = self.install(sources=False)
        self.assertEqual(outcome["status"], "partial")
        self.assertFalse(outcome["settled"])
        self.assertFalse(indexers._dependencies_complete(outcome))


class WheelCheckOrderTest(unittest.TestCase):
    """The requirements checked for wheels one by one (side by side) are
    named in the order they were given."""

    def test_failed_and_without_dependencies_keep_the_requirement_order(self):
        from deepthought.analysis.adapters.languages.python.dependencies import (
            install,
        )

        with tempfile.TemporaryDirectory() as scratch:
            base = Path(scratch)
            root, wheels, out = base / "work", base / "wheels", base / "out"
            for d in (root, wheels, out):
                d.mkdir()
            for name in ("alpha", "delta", "zeta"):
                wheel(wheels, name, "1.0", {f"{name}/__init__.py": ""})
            # Its own wheel, but a dependency with none.
            wheel(wheels, "carrier", "1.0", {"carrier/__init__.py": ""}, ["nowheel"])
            (root / "requirements.txt").write_text(
                "zeta\nmissing2\ncarrier\nalpha\nmissing1\ndelta\n"
            )
            outcome = install(
                root,
                out,
                environ={
                    **os.environ,
                    "PIP_NO_INDEX": "1",
                    "PIP_FIND_LINKS": str(wheels),
                    "DEEPTHOUGHT_CACHE": str(base / "cache"),
                },
            )
        self.assertEqual(outcome["failed"], ["missing1", "missing2"])
        self.assertEqual(outcome["without_dependencies"], ["carrier"])
        self.assertEqual(
            outcome["packages"],
            ["alpha==1.0", "carrier==1.0", "delta==1.0", "zeta==1.0"],
        )
