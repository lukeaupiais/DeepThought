// Which of the given files the TypeScript compiler finds no syntax error in
// (deepthought.analysis.engine.grammar_gaps). Nothing is type-checked.
//
// argv: path of the pinned typescript package's lib/typescript.js.
// stdin: {"root": absolute workspace, "files": [workspace-relative paths],
// "sources": {file: {"suffix", "text"}}}: a file in ``sources`` (a Vue or
// Svelte component) is parsed as ``text`` (its script blocks, every other
// byte blanked), named with ``suffix`` (.ts or .tsx) after its own name.
// stdout: one JSON object per file: {"file", "errors": [{"line", "message"}]}
// with ``line`` 1-based; a file that cannot be read is left out.
"use strict";
const fs = require("fs");
const path = require("path");
const ts = require(process.argv[2]);

const input = JSON.parse(fs.readFileSync(0, "utf8"));
const sources = input.sources || {};
const named = (file) =>
  path.join(input.root, file) + (sources[file] ? sources[file].suffix : "");
const virtual = new Map(
  Object.entries(sources).map(([file, source]) => [named(file), source.text]),
);
const readable = input.files.filter((file) => {
  if (sources[file]) return true;
  try {
    fs.accessSync(path.join(input.root, file), fs.constants.R_OK);
    return true;
  } catch {
    return false;
  }
});
// A program, not a lone parse: JavaScript-only syntax checks (a type
// annotation or an interface in a .js file, which Flow writes) are the
// program's syntactic diagnostics, not the parser's.
const options = {
  allowJs: true,
  noResolve: true,
  noLib: true,
  types: [],
  target: ts.ScriptTarget.Latest,
  jsx: ts.JsxEmit.Preserve,
};
const host = ts.createCompilerHost(options);
const read = host.getSourceFile;
host.getSourceFile = (fileName, language, ...rest) =>
  virtual.has(fileName)
    ? ts.createSourceFile(fileName, virtual.get(fileName), language)
    : read.call(host, fileName, language, ...rest);
const exists = host.fileExists;
host.fileExists = (fileName) => virtual.has(fileName) || exists.call(host, fileName);
const program = ts.createProgram({
  rootNames: readable.map(named),
  options,
  host,
});
for (const file of readable) {
  const source = program.getSourceFile(named(file));
  if (!source) continue;
  const errors = program.getSyntacticDiagnostics(source).map((d) => ({
    line: source.getLineAndCharacterOfPosition(d.start || 0).line + 1,
    message: ts.flattenDiagnosticMessageText(d.messageText, "\n"),
  }));
  process.stdout.write(JSON.stringify({ file, errors }) + "\n");
}
