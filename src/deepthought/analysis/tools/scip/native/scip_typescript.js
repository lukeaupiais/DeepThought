// Preloaded (node --require, through NODE_OPTIONS) into scip-typescript runs
// and into the engine's own runs of the TypeScript it bundles (the checker
// programs of deepthought.analysis.adapters.languages.typescript).
//
// The pinned scip-typescript compiles every project with the TypeScript it
// bundles (6.x), and so do the engine's checker programs. TypeScript 6.0
// changed two defaults that decide which names a project's code resolves to:
//
// - ``types`` now defaults to [] instead of every package under
//   node_modules/@types, so the globals those packages declare (Node's
//   ``process`` and ``Buffer``, a test runner's ``describe``) resolve to
//   nothing;
// - ``moduleResolution`` now defaults to ``bundler`` instead of ``node10``
//   for CommonJS output, and bundler resolution reads a package's
//   ``exports`` map without the "node" condition: a package whose map lists
//   its entry under "node" only (typeorm 0.2, other packages published
//   before TypeScript read ``exports``) resolves to no declarations, and
//   every call into it binds to nothing.
//
// A project compiled by an earlier TypeScript was written against the
// earlier defaults. For each configuration the indexer parses, this puts
// back the earlier default of each of those two options the configuration
// leaves unset, when the project's own TypeScript is older than 6.0. A
// project on TypeScript 6 or later keeps the new defaults, as its own
// compiler applies them, and so does one whose TypeScript is unknown (it
// declares none, or a range without a version): no earlier compiler is known
// to have read it. Options the configuration (or a configuration it extends)
// sets are never changed.
//
// The project's TypeScript is the version of the ``typescript`` package
// installed nearest above the configuration's directory, else the major
// version of the ``typescript`` range in the nearest package.json that
// declares one.
"use strict";

const Module = require("module");
const fs = require("fs");
const path = require("path");

const BUNDLED = path.join("scip-typescript", "node_modules", "typescript", "lib", "typescript.js");
const NEW_DEFAULTS_MAJOR = 6;

function readJson(file) {
  try {
    return JSON.parse(fs.readFileSync(file, "utf8"));
  } catch {
    return undefined;
  }
}

function majorOf(range) {
  const match = typeof range === "string" ? /(\d+)/.exec(range) : null;
  return match ? Number(match[1]) : undefined;
}

const majors = new Map();

// The major version of the project's own TypeScript seen from ``directory``,
// null when the project declares none, undefined when it cannot be read.
function projectMajor(directory) {
  if (majors.has(directory)) return majors.get(directory);
  let installed;
  let declared = null;
  for (let at = directory; ; at = path.dirname(at)) {
    const manifest = readJson(path.join(at, "node_modules", "typescript", "package.json"));
    if (manifest && installed === undefined) {
      installed = majorOf(manifest.version);
      break;
    }
    const pkg = readJson(path.join(at, "package.json"));
    if (pkg && declared === null) {
      for (const key of ["devDependencies", "dependencies", "peerDependencies"]) {
        const range = pkg[key] && pkg[key].typescript;
        if (range !== undefined) {
          declared = majorOf(range);
          break;
        }
      }
    }
    if (path.dirname(at) === at) break;
  }
  const major = installed !== undefined ? installed : declared;
  majors.set(directory, major);
  return major;
}

function earlierDefaults(ts, options, directory, fileNames) {
  let major = projectMajor(directory);
  if ((major === null || major === undefined) && fileNames && fileNames.length) {
    // A configuration written outside the project (the engine's own, for
    // files no configuration of the workspace includes) compiles the
    // project's files: their project's TypeScript.
    major = projectMajor(path.dirname(path.resolve(fileNames[0])));
  }
  if (major === null || major === undefined || major >= NEW_DEFAULTS_MAJOR) return;
  let changed = false;
  if (options.types === undefined) {
    options.types = ["*"];
    changed = true;
  }
  if (options.moduleResolution === undefined) {
    // TypeScript 5: module defaults to CommonJS below ES2015 targets, else
    // ES2015; moduleResolution to node16/nodenext for those modules, bundler
    // for preserve, node10 for CommonJS, else classic.
    const target = options.target === undefined ? ts.ScriptTarget.ES5 : options.target;
    const module =
      options.module !== undefined
        ? options.module
        : target >= ts.ScriptTarget.ES2015
          ? ts.ModuleKind.ES2015
          : ts.ModuleKind.CommonJS;
    if (module === ts.ModuleKind.Node16) {
      options.moduleResolution = ts.ModuleResolutionKind.Node16;
    } else if (module === ts.ModuleKind.NodeNext) {
      options.moduleResolution = ts.ModuleResolutionKind.NodeNext;
    } else if (module === ts.ModuleKind.Preserve) {
      options.moduleResolution = ts.ModuleResolutionKind.Bundler;
    } else if (module === ts.ModuleKind.CommonJS) {
      options.moduleResolution = ts.ModuleResolutionKind.Node10;
      // Bundler resolution reads JSON modules by default and node10 does
      // not: a require of a JSON file still resolves, as Node loads it.
      if (options.resolveJsonModule === undefined) options.resolveJsonModule = true;
    } else {
      options.moduleResolution = ts.ModuleResolutionKind.Classic;
    }
    changed = true;
  }
  if (changed && options.ignoreDeprecations === undefined) {
    options.ignoreDeprecations = "6.0";
  }
}

const compile = Module.prototype._compile;
Module.prototype._compile = function (content, filename) {
  const result = compile.call(this, content, filename);
  if (typeof filename === "string" && filename.endsWith(BUNDLED)) {
    Module.prototype._compile = compile;
    const ts = this.exports;
    const major = majorOf(ts.version);
    if (major !== undefined && major >= NEW_DEFAULTS_MAJOR) {
      const settled = (parsed, directory) => {
        if (parsed && parsed.options && typeof directory === "string") {
          earlierDefaults(ts, parsed.options, path.resolve(directory), parsed.fileNames);
        }
        return parsed;
      };
      // Each way a configuration is read, by its directory: the bundle's
      // own calls between them settle the same options again, which
      // changes nothing.
      const wrapped = {
        parseJsonConfigFileContent: (parse) =>
          function (json, host, basePath, ...rest) {
            return settled(parse.call(this, json, host, basePath, ...rest), basePath);
          },
        parseJsonSourceFileConfigFileContent: (parse) =>
          function (source, host, basePath, ...rest) {
            return settled(parse.call(this, source, host, basePath, ...rest), basePath);
          },
        getParsedCommandLineOfConfigFile: (parse) =>
          function (configFileName, ...rest) {
            const parsed = parse.call(this, configFileName, ...rest);
            return settled(
              parsed,
              typeof configFileName === "string" ? path.dirname(configFileName) : undefined,
            );
          },
      };
      const replaced = {};
      for (const [name, wrap] of Object.entries(wrapped)) {
        if (typeof ts[name] === "function") replaced[name] = wrap(ts[name]);
      }
      // The bundle's exports are getters: the module's exports become a view
      // of them with those functions replaced.
      this.exports = new Proxy(ts, {
        get: (target, key, receiver) =>
          Object.prototype.hasOwnProperty.call(replaced, key)
            ? replaced[key]
            : Reflect.get(target, key, receiver),
      });
    }
  }
  return result;
};
