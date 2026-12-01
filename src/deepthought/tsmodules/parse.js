// Which of the given files the TypeScript compiler finds no syntax error in
// (deepthought.grammar_gaps). Nothing is type-checked.
//
// argv: path of the pinned typescript package's lib/typescript.js.
// stdin: {"root": absolute workspace, "files": [workspace-relative paths]}.
// stdout: one JSON object per file: {"file", "errors": [{"line", "message"}]}
// with ``line`` 1-based; a file that cannot be read is left out.
"use strict";
const fs = require("fs");
const path = require("path");
const ts = require(process.argv[2]);

const input = JSON.parse(fs.readFileSync(0, "utf8"));
const readable = input.files.filter((file) => {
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
const program = ts.createProgram({
  rootNames: readable.map((file) => path.join(input.root, file)),
  options: {
    allowJs: true,
    noResolve: true,
    noLib: true,
    types: [],
    target: ts.ScriptTarget.Latest,
    jsx: ts.JsxEmit.Preserve,
  },
});
for (const file of readable) {
  const source = program.getSourceFile(path.join(input.root, file));
  if (!source) continue;
  const errors = program.getSyntacticDiagnostics(source).map((d) => ({
    line: source.getLineAndCharacterOfPosition(d.start || 0).line + 1,
    message: ts.flattenDiagnosticMessageText(d.messageText, "\n"),
  }));
  process.stdout.write(JSON.stringify({ file, errors }) + "\n");
}
