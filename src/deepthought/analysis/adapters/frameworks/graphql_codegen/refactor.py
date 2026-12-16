"""GraphQL Code Generator configurations as code generators for the
refactor tool.

graphql-codegen (https://the-guild.dev/graphql/codegen/docs/config-reference/codegen-config)
reads ``codegen.yml``/``codegen.yaml``/``codegen.json`` (or ``.codegenrc``
in those formats): ``schema`` and ``documents`` at the top and under each
output in ``generates``, each a path, a glob or a list of them (URLs are
fetched, not files). A configuration is one generation, run with the
project's own installed ``graphql-codegen --config <file>``. Configurations
written as code (codegen.ts) cannot be read without running them, and are
not found.
"""

import json
from pathlib import Path

from deepthought.analysis.tools.refactor.contributions import CodeGenerator, Generation
from deepthought.analysis.tools.refactor.generate import configs

NAMES = {
    "codegen.yml",
    "codegen.yaml",
    "codegen.json",
    ".codegenrc.yml",
    ".codegenrc.yaml",
    ".codegenrc.json",
}


def _sources(value):
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [x for v in value for x in _sources(v)]
    if isinstance(value, dict):
        # {"schema.graphql": {headers...}}: the keys are the sources.
        return [k for k in value if isinstance(k, str)]
    return []


def _binary(root, folder):
    """The project's installed graphql-codegen, nearest the configuration."""
    current = Path(root) / folder
    while True:
        found = current / "node_modules" / ".bin" / "graphql-codegen"
        if found.is_file():
            return str(found)
        if current == Path(root) or current.parent == current:
            return None
        current = current.parent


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
        if not isinstance(settings, dict):
            continue
        folder = Path(config).parent
        found = _sources(settings.get("schema")) + _sources(settings.get("documents"))
        for block in (settings.get("generates") or {}).values():
            if isinstance(block, dict):
                found += _sources(block.get("schema")) + _sources(
                    block.get("documents")
                )
        inputs = tuple(
            (folder / s.removeprefix("./")).as_posix()
            for s in found
            if "://" not in s and not s.startswith("!")
        )
        binary = _binary(root, folder)
        if not inputs or binary is None:
            continue
        out.append(
            Generation(
                tool="graphql-codegen",
                config=config,
                inputs=inputs,
                command=(binary, "--config", Path(config).name),
                cwd=folder.as_posix(),
            )
        )
    return out


GENERATOR = CodeGenerator(tool="graphql-codegen", find=find)
