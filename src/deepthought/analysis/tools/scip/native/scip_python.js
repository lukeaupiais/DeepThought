// Preloaded into scip-python runs (node --require, through NODE_OPTIONS).
//
// scip-python's Indexer.index() type-checks every project file
// (program.analyze), adds the files they import to the program, marks every
// project file dirty and type-checks the whole program again before it walks
// the project files and emits the index. The walk asks the type evaluator for
// each name it emits, and the evaluator computes, on demand, any type the
// first check did not already cache, so the second check adds nothing the
// index reads; it only redoes the first check's work over every project file
// and checks every imported file besides, keeping all of it in memory.
// Measured on 968 Python files: the same index bytes, 40% less CPU and 43%
// less memory without it.
//
// This removes the second check from the pinned release's bundle as Node
// loads it. Any other bundle (another release, a different build) is loaded
// unchanged: each statement is replaced only when it occurs exactly once.
//
// --target-only keeps the project files whose path starts with one string.
// With DEEPTHOUGHT_SCIP_PYTHON_TARGETS (a JSON list of paths, resolved as
// --target-only is) it keeps those starting with any of them instead, so one
// run checks several small parts of a workspace and loads the environment
// once for all of them. --target-only still names the root its document
// paths are relative to. The engine drops any document outside the list
// itself, so a bundle this does not apply to gives the same documents.
"use strict";

const Module = require("module");
const path = require("path");

const BUNDLE = path.join("scip-python", "dist", "scip-python.js");
// @sourcegraph/scip-python 0.6.8, dist/scip-python.js: projectSourceFiles
// .forEach(f => f.markDirty(true)); withStatus("Analyze project and
// dependencies", analyzer_fn);
const SECOND_CHECK =
  ',o.forEach((e=>{e.markDirty(!0)})),(0,w.withStatus)("Analyze project and dependencies",s);';

// dist/scip-python.js, Indexer constructor: keep the project files under
// --target-only.
const TARGET_FILTER =
  "for(const i of this.projectFiles)i.startsWith(e.targetOnly)&&t.add(i)";
const TARGETS = process.env.DEEPTHOUGHT_SCIP_PYTHON_TARGETS;

function replaceOnce(content, statement, replacement) {
  return content.split(statement).length === 2
    ? content.replace(statement, () => replacement)
    : content;
}

if (TARGETS) {
  const targets = JSON.parse(TARGETS).map((target) => path.resolve(target));
  globalThis.__deepthoughtTargeted = (file) =>
    targets.some((target) => file.startsWith(target));
}

const compile = Module.prototype._compile;
Module.prototype._compile = function (content, filename) {
  if (typeof filename === "string" && filename.endsWith(BUNDLE)) {
    Module.prototype._compile = compile;
    content = replaceOnce(content, SECOND_CHECK, ";");
    if (TARGETS) {
      content = replaceOnce(
        content,
        TARGET_FILTER,
        "for(const i of this.projectFiles)globalThis.__deepthoughtTargeted(i)&&t.add(i)",
      );
    }
  }
  return compile.call(this, content, filename);
};
