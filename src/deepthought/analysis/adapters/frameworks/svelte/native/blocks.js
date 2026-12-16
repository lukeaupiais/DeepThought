// The script blocks of Svelte components, as Svelte's own parser
// (svelte/compiler) reads them (deepthought.analysis.adapters.frameworks.svelte.sfc).
//
// argv: path of the pinned svelte package directory.
// stdin: {"sources": [component source text, ...]}.
// stdout: {"version": the package's version, "results": [one entry per
// source, in order: {"blocks": [{"start", "end", "lang", "setup"}],
// "errors": [...]}]}.
// ``start`` and ``end`` are UTF-8 byte offsets of a block's content;
// ``setup`` is false for the module script and true for the instance one.
"use strict";
const fs = require("fs");
const path = require("path");
const compiler = require(path.join(process.argv[2], "compiler"));
const version = require(path.join(process.argv[2], "package.json")).version;

// All of standard input. readFileSync(0) fails with EAGAIN when the pipe is
// non-blocking and momentarily empty (a writer slower than this reader), so
// read in chunks and wait briefly whenever no data is ready yet.
function readStdin() {
  const chunks = [];
  const buffer = Buffer.alloc(1 << 16);
  const pause = new Int32Array(new SharedArrayBuffer(4));
  for (;;) {
    let read;
    try {
      read = fs.readSync(0, buffer, 0, buffer.length, null);
    } catch (error) {
      if (error.code === "EAGAIN") {
        Atomics.wait(pause, 0, 0, 2);
        continue;
      }
      if (error.code === "EOF") break;
      throw error;
    }
    if (read === 0) break;
    chunks.push(Buffer.from(buffer.subarray(0, read)));
  }
  return Buffer.concat(chunks).toString("utf8");
}

const input = JSON.parse(readStdin());
const out = input.sources.map((source) => {
  let root;
  try {
    root = compiler.parse(source, { modern: true });
  } catch (error) {
    return { blocks: [], errors: [String(error.message || error)] };
  }
  const bytes = (offset) => Buffer.byteLength(source.slice(0, offset), "utf8");
  const blocks = [];
  for (const [script, setup] of [
    [root.module, false],
    [root.instance, true],
  ]) {
    if (!script) continue;
    const lang = script.attributes.find((a) => a.name === "lang");
    const value =
      lang && Array.isArray(lang.value) && lang.value[0]
        ? lang.value[0].data
        : null;
    blocks.push({
      start: bytes(script.content.start),
      end: bytes(script.content.end),
      lang: value,
      setup,
    });
  }
  blocks.sort((a, b) => a.start - b.start);
  return { blocks, errors: [] };
});
process.stdout.write(JSON.stringify({ version, results: out }));
