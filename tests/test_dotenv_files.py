"""Environment variables from the dotenv files beside the code: one
environment per mode the files name, ``.local`` files overriding, the test
mode for tests, examples only where a directory has nothing else; under a
deployment, only the variables it leaves unset."""

from pathlib import Path
import tempfile
import unittest

from deepthought.analysis.tools.service_contracts.environment.deployed import (
    Deployed,
    Deployments,
)
from deepthought.analysis.tools.service_contracts.environment.dotenv_files import (
    UNSEEN,
    dotenv_units,
    with_dotenv,
)
from deepthought.analysis.tools.service_contracts.environment.environment_reads import (
    environment_value,
)
from deepthought.analysis.tools.service_contracts.values.folding import (
    ALTERNATIVES,
    alternatives_fold,
)
from deepthought.analysis.tools.service_contracts.routes.http import PLACEHOLDER


def _write(root, files):
    for name, text in files.items():
        path = Path(root) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


class DotenvUnitTests(unittest.TestCase):
    def test_modes_merge_with_the_base_file_and_local_overrides(self):
        with tempfile.TemporaryDirectory() as root:
            _write(
                root,
                {
                    "web/.env": "API_URL=http://localhost:1/v1\nNAME=web # note\n",
                    "web/.env.development": "API_URL=http://localhost:2/v1\n",
                    "web/.env.development.local": "NAME='mine'\n",
                    "web/.env.test": 'API_URL="http://test/v1"\n',
                    "web/.env.example": "API_URL=http://example/v1\n",
                    "web/.env.example.local": "API_URL=http://example/v2\n",
                    "web/.env.enc": "API_URL=secret\n",
                    "api/.env.example": "DB=postgres://db/app\nREF=${DB}/x\n",
                },
            )
            units = {u.label: u for u in dotenv_units(root)}
        self.assertEqual(
            sorted(units), ["api/.env", "web/.env.development", "web/.env.test"]
        )
        development = units["web/.env.development"]
        self.assertEqual(development.env("API_URL"), "http://localhost:2/v1")
        self.assertEqual(development.env("NAME"), "mine")
        self.assertFalse(development.tests)
        self.assertTrue(units["web/.env.test"].tests)
        self.assertEqual(units["web/.env.test"].env("API_URL"), "http://test/v1")
        # A directory with only an example file reads it; expansions are
        # not literal.
        self.assertEqual(units["api/.env"].env("DB"), "postgres://db/app")
        self.assertIsNone(units["api/.env"].env("REF"))

    def test_a_deployment_keeps_its_own_values(self):
        deployed = Deployed(
            label="compose.yml:web",
            name="web",
            context="web",
            hosts=(),
            environment=(("API_URL", "http://web:8000/v1"),),
        )
        loaded = Deployed(
            label="web/.env",
            name="",
            context="web",
            hosts=(),
            environment=(("API_URL", "http://localhost/v1"), ("MODE", "dev")),
        )
        (unit,) = with_dotenv([deployed], [loaded])
        self.assertEqual(unit.env("API_URL"), "http://web:8000/v1")
        self.assertEqual(unit.env("MODE"), "dev")
        self.assertEqual(with_dotenv([], [loaded]), [loaded, UNSEEN])
        self.assertEqual(with_dotenv([deployed], []), [deployed])

    def test_code_no_deployment_runs_also_keeps_its_own_fallback(self):
        loaded = Deployed(
            label="web/.env",
            name="",
            context="web",
            hosts=(),
            environment=(("API_URL", "/2/api/"),),
        )
        units = with_dotenv(Deployments([]).running("web/a.ts"), [loaded])
        self.assertEqual(environment_value("API_URL", "/api", units), PLACEHOLDER)
        with alternatives_fold():
            self.assertEqual(
                set(environment_value("API_URL", "/api", units).split(ALTERNATIVES)),
                {"/2/api/", "/api"},
            )
            self.assertEqual(
                set(environment_value("API_URL", None, units).split(ALTERNATIVES)),
                {"/2/api/", PLACEHOLDER},
            )


if __name__ == "__main__":
    unittest.main()
