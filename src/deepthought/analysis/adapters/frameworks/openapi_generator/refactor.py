"""OpenAPI Generator configurations as code generators for the refactor tool.

openapi-generator-cli reads ``openapitools.json``
(https://github.com/OpenAPITools/openapi-generator-cli#configuration):
each entry of ``generator-cli.generators`` names an ``inputSpec`` (a path
or glob relative to the file) and runs as ``openapi-generator-cli
generate --generator-key <key>``.
"""

import json
from pathlib import Path

from deepthought.analysis.tools.refactor.contributions import CodeGenerator, Generation
from deepthought.analysis.tools.refactor.generate import configs


def find(root):
    out = []
    for config in configs(root, {"openapitools.json"}):
        try:
            settings = json.loads((Path(root) / config).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        folder = Path(config).parent
        generators = ((settings.get("generator-cli") or {}).get("generators")) or {}
        for key, block in sorted(generators.items()):
            spec = isinstance(block, dict) and block.get("inputSpec")
            if not isinstance(spec, str) or "://" in spec:
                continue
            out.append(
                Generation(
                    tool="openapi-generator",
                    config=config,
                    inputs=((folder / spec.removeprefix("./")).as_posix(),),
                    command=(
                        "npx",
                        "--yes",
                        "@openapitools/openapi-generator-cli",
                        "generate",
                        "--generator-key",
                        key,
                    ),
                    cwd=folder.as_posix(),
                )
            )
    return out


GENERATOR = CodeGenerator(tool="openapi-generator", find=find)
