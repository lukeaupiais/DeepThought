"""Settings read through @nestjs/config's ConfigService: a key under a
registerAs namespace takes what the namespace's factory returns for it (a
literal, or an environment variable and its fallback), a plain key the
environment variable it names. A NestJS global prefix read this way
applies to the package's routes."""

import asyncio
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

from deepthought.analysis.adapters.languages.typescript import facts as ts_facts
from deepthought.analysis.tools.service_contracts.tool import ServiceContractTool

from deploy_tools_ready import needs_deploy_tools
from typescript_ready import needs_typescript

READY = all(
    importlib.util.find_spec(name)
    for name in ("tree_sitter", "tree_sitter_javascript", "tree_sitter_typescript")
)

APP_CONFIG = """
import { registerAs } from '@nestjs/config';

export default registerAs('app', () => {
  const unused = 1;
  return {
    apiPrefix: process.env.API_PREFIX || 'api',
    name: 'shop',
    paths: { docs: process.env.DOCS_PATH ?? 'docs' },
  };
});
"""

MAIN = """
import { NestFactory } from '@nestjs/core';
import { ConfigService } from '@nestjs/config';
import { AppModule } from './app.module';

async function bootstrap() {
  const app = await NestFactory.create(AppModule);
  const configService = app.get(ConfigService<object>);
  app.setGlobalPrefix(configService.getOrThrow('app.apiPrefix', { infer: true }));
  await app.listen(3000);
}
bootstrap();
"""

CATS = """
import { Controller, Get } from '@nestjs/common';

@Controller('cats')
export class CatsController {
  @Get()
  list() {}
}
"""

SERVICE = """
import { Injectable } from '@nestjs/common';
import { ConfigService } from '@nestjs/config';

@Injectable()
export class ShopService {
  constructor(private readonly config: ConfigService) {}

  names() {
    return [
      this.config.get('app.name'),
      this.config.get('app.paths.docs'),
      this.config.get('QUEUE_URL', 'amqp://localhost'),
      this.config.get('app.missing'),
    ];
  }
}
"""

# Not @nestjs/config's ConfigService: its reads are not settings.
OWN = """
class ConfigService {
  get(key: string) { return key; }
}
const own = new ConfigService();
export const value = own.get('app.name');
"""

COMPOSE = """
services:
  shop:
    build: ./shop
    environment:
      API_PREFIX: v2
"""


def _write(root, files):
    for name, text in files.items():
        path = Path(root) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            text if isinstance(text, str) else json.dumps(text), encoding="utf-8"
        )


@unittest.skipUnless(READY, "tree-sitter grammars are not installed")
@needs_typescript
@needs_deploy_tools
class NestConfigTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        cls.root = Path(cls.directory.name)
        _write(
            cls.root,
            {
                "shop/package.json": {"name": "shop"},
                "shop/tsconfig.json": {"compilerOptions": {"strict": True}},
                "shop/Dockerfile": "FROM node:20\n",
                "shop/src/config/app.config.ts": APP_CONFIG,
                "shop/src/main.ts": MAIN,
                "shop/src/cats.controller.ts": CATS,
                "shop/src/shop.service.ts": SERVICE,
                "shop/src/own.ts": OWN,
                "compose.yaml": COMPOSE,
            },
        )
        cls.tool = ServiceContractTool(cls.root)
        asyncio.run(cls.tool.analyze("r"))

    @classmethod
    def tearDownClass(cls):
        cls.directory.cleanup()

    def test_settings(self):
        files = [
            "shop/src/config/app.config.ts",
            "shop/src/main.ts",
            "shop/src/shop.service.ts",
            "shop/src/own.ts",
        ]
        facts = ts_facts.collect(self.root, files)
        read = sorted(
            (file, s.package, s.key, s.variable, s.fallback, s.declared)
            for file, spans in facts.settings.items()
            for s in spans.values()
        )
        declared = "shop/src/config/app.config.ts"
        self.assertEqual(
            read,
            [
                (
                    "shop/src/main.ts",
                    "@nestjs/config",
                    "app.apiPrefix",
                    "API_PREFIX",
                    "api",
                    declared,
                ),
                (
                    "shop/src/shop.service.ts",
                    "@nestjs/config",
                    "QUEUE_URL",
                    "QUEUE_URL",
                    "amqp://localhost",
                    None,
                ),
                (
                    "shop/src/shop.service.ts",
                    "@nestjs/config",
                    "app.name",
                    None,
                    "shop",
                    declared,
                ),
                (
                    "shop/src/shop.service.ts",
                    "@nestjs/config",
                    "app.paths.docs",
                    "DOCS_PATH",
                    "docs",
                    declared,
                ),
            ],
        )

    def test_global_prefix_takes_the_deployments_value(self):
        _, routes, _, unread, _ = self.tool.last_facts
        found = sorted(
            (r.path, r.methods)
            for r in routes
            if r.file == "shop/src/cats.controller.ts"
        )
        self.assertEqual(found, [("/v2/cats", ("GET",))])
        self.assertFalse(
            [u for u in unread if u.file.startswith("shop/") and u.kind == "route"]
        )


if __name__ == "__main__":
    unittest.main()
