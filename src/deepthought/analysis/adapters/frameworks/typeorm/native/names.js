// Default TypeORM table names, computed by TypeORM's own naming strategy.
//
// argv[2]: the directory of the installed typeorm package (the version the
// project pins). stdin: a JSON array of requests: an entity class name, for
// DefaultNamingStrategy.tableName(name); ["column", property, custom name or
// null, embedded prefixes], for columnName; or ["join", relation property,
// referenced column], for joinColumnName. stdout: a JSON object mapping each
// request (an array as its JSON text) to the name.
//
// argv[3], when given: a JSON object {file, name, typescript} naming the
// project's own naming strategy class (the one its DataSource options pass
// as namingStrategy) and the directory of the project's typescript package.
// The class's file alone is compiled and evaluated in a fresh context whose
// require gives the pinned typeorm package's own modules and an empty module
// for anything else; the process runs under Node's permission model, so it
// can read files but not write them, spawn processes or start workers.
"use strict";
const fs = require("fs");
const path = require("path");
const vm = require("vm");

function projectStrategy(spec) {
  let source = fs.readFileSync(spec.file, "utf8");
  if (spec.typescript) {
    const ts = require(spec.typescript);
    source = ts.transpileModule(source, {
      compilerOptions: {
        module: ts.ModuleKind.CommonJS,
        target: ts.ScriptTarget.ES2019,
        experimentalDecorators: true,
      },
      fileName: spec.file,
    }).outputText;
  }
  const empty = new Proxy(function () {}, {
    get: (target, key) => (key === "__esModule" ? false : empty),
    apply: () => empty,
    construct: () => ({}),
  });
  const sandboxRequire = (name) => {
    if (name === "typeorm") {
      try {
        return require(process.argv[2]);
      } catch (error) {
        return empty; // its optional drivers are not installed
      }
    }
    if (name.startsWith("typeorm/")) {
      return require(path.join(process.argv[2], name.slice("typeorm/".length)));
    }
    return empty;
  };
  const module = { exports: {} };
  const context = vm.createContext({ module, exports: module.exports });
  vm.runInContext(
    "(function (require, module, exports) {" + source + "\n})",
    context,
    { filename: spec.file, timeout: 10000 }
  )(sandboxRequire, module, module.exports);
  const Strategy = module.exports[spec.name];
  if (typeof Strategy !== "function") {
    throw new Error(`${spec.file} exports no class ${spec.name}`);
  }
  return new Strategy();
}

const { DefaultNamingStrategy } = require(
  path.join(process.argv[2], "naming-strategy", "DefaultNamingStrategy")
);

let input = "";
process.stdin.setEncoding("utf8");
process.stdin.on("data", (chunk) => (input += chunk));
process.stdin.on("end", () => {
  const naming = process.argv[3]
    ? projectStrategy(JSON.parse(process.argv[3]))
    : new DefaultNamingStrategy();
  const tables = {};
  for (const request of JSON.parse(input)) {
    if (typeof request === "string") {
      tables[request] = naming.tableName(request, undefined);
    } else if (request[0] === "column") {
      tables[JSON.stringify(request)] = naming.columnName(
        request[1],
        request[2] === null ? undefined : request[2],
        request[3]
      );
    } else if (request[0] === "join") {
      tables[JSON.stringify(request)] = naming.joinColumnName(
        request[1],
        request[2]
      );
    }
  }
  process.stdout.write(JSON.stringify(tables));
});
