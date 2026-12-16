"""sqlc configurations as code generators for the refactor tool.

sqlc (https://docs.sqlc.dev/en/latest/reference/config.html) generates
typed query code from SQL schema and query files that its configuration
names: ``sql`` (version 2) or ``packages`` (version 1), each with
``schema`` and ``queries``, a path or a list of paths relative to the
configuration. Each configuration file is one generation.
"""

import json
import shutil
from pathlib import Path

from deepthought.analysis.tools.refactor.contributions import CodeGenerator, Generation
from deepthought.analysis.tools.refactor.generate import configs

SQLC_MODULE = "github.com/sqlc-dev/sqlc/cmd/sqlc"
SQLC_VERSION = "v1.29.0"
NAMES = {"sqlc.yaml", "sqlc.yml", "sqlc.json"}


def _command():
    found = shutil.which("sqlc")
    return (found,) if found else ("go", "run", f"{SQLC_MODULE}@{SQLC_VERSION}")


def _paths(value):
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [v for v in value if isinstance(v, str)]
    return []


def find(root):
    import yaml

    out = []
    for config in configs(root, NAMES):
        text = (Path(root) / config).read_text(encoding="utf-8", errors="replace")
        try:
            settings = (
                json.loads(text) if config.endswith(".json") else yaml.safe_load(text)
            ) or {}
        except (ValueError, yaml.YAMLError):
            continue
        folder = Path(config).parent
        inputs = []
        for block in (settings.get("sql") or []) + (settings.get("packages") or []):
            if not isinstance(block, dict):
                continue
            for key in ("schema", "queries"):
                inputs += [(folder / p).as_posix() for p in _paths(block.get(key))]
        if inputs:
            out.append(
                Generation(
                    tool="sqlc",
                    config=config,
                    inputs=tuple(inputs),
                    command=(*_command(), "generate", "-f", Path(config).name),
                    cwd=folder.as_posix(),
                )
            )
    return out


GENERATOR = CodeGenerator(tool="sqlc", find=find)
