// Where each TypeScript project emits its output, as the compiler reads its
// config (link_unbuilt_outputs of
// deepthought.analysis.adapters.languages.typescript.dependencies). Nothing is
// type-checked or emitted.
//
// argv: path of the pinned typescript package's lib/typescript.js.
// stdin: {"configs": [absolute tsconfig.json paths]}.
// stdout: one JSON object per config:
//   {"config", "outDir", "rootDir", "walked", "error"}
// ``outDir`` is compilerOptions.outDir (extends followed), absolute, or null.
// ``rootDir`` is compilerOptions.rootDir, or else the directory tsc computes
// for it: the longest common directory of the project's input files that are
// not declaration files. ``walked`` are the directories the config's include
// patterns search recursively (absolute). ``error`` is the config's first error, or null.
"use strict";
const fs = require("fs");
const path = require("path");
const ts = require(process.argv[2]);

const input = JSON.parse(fs.readFileSync(0, "utf8"));
const host = {
  ...ts.sys,
  onUnRecoverableConfigFileDiagnostic: () => {},
};

function commonDirectory(files) {
  let common = null;
  for (const file of files) {
    const parts = path.dirname(path.resolve(file)).split(path.sep);
    if (common === null) {
      common = parts;
      continue;
    }
    let i = 0;
    while (i < common.length && i < parts.length && common[i] === parts[i]) i++;
    common = common.slice(0, i);
  }
  return common === null ? null : common.join(path.sep) || path.sep;
}

for (const config of input.configs) {
  let row = { config, outDir: null, rootDir: null, walked: [], error: null };
  try {
    const parsed = ts.getParsedCommandLineOfConfigFile(config, {}, host);
    if (!parsed) {
      row.error = "unreadable config";
    } else {
      const options = parsed.options;
      const sources = parsed.fileNames.filter((f) => !/\.d\.[cm]?ts$/.test(f));
      row.outDir = options.outDir ? path.resolve(options.outDir) : null;
      row.rootDir = options.rootDir
        ? path.resolve(options.rootDir)
        : options.composite
          ? path.dirname(path.resolve(config))
          : commonDirectory(sources);
      row.walked = Object.entries(parsed.wildcardDirectories || {})
        .filter(([, flags]) => flags & ts.WatchDirectoryFlags.Recursive)
        .map(([directory]) => path.resolve(directory));
      if (parsed.errors.length) {
        row.error = ts.flattenDiagnosticMessageText(parsed.errors[0].messageText, "\n");
      }
    }
  } catch (error) {
    row.error = String(error);
  }
  process.stdout.write(JSON.stringify(row) + "\n");
}
