// Which of the given files the TypeScript compiler parses without a syntax
// error (deepthought.grammar_gaps). Nothing is type-checked.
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
const kinds = {
  ".ts": ts.ScriptKind.TS,
  ".mts": ts.ScriptKind.TS,
  ".cts": ts.ScriptKind.TS,
  ".tsx": ts.ScriptKind.TSX,
  ".jsx": ts.ScriptKind.JSX,
};
for (const file of input.files) {
  let text;
  try {
    text = fs.readFileSync(path.join(input.root, file), "utf8");
  } catch {
    continue;
  }
  const kind = kinds[path.extname(file).toLowerCase()] ?? ts.ScriptKind.JS;
  const source = ts.createSourceFile(file, text, ts.ScriptTarget.Latest, false, kind);
  const errors = (source.parseDiagnostics || []).map((d) => ({
    line: source.getLineAndCharacterOfPosition(d.start || 0).line + 1,
    message: ts.flattenDiagnosticMessageText(d.messageText, "\n"),
  }));
  process.stdout.write(JSON.stringify({ file, errors }) + "\n");
}
