// tsrefactor performs refactorings with the TypeScript language service,
// the engine behind the editor refactorings of VS Code and other editors,
// for TypeScript and JavaScript alike:
//
//   rename            findRenameLocations (shorthand properties, imports
//                     and re-exports keep their meaning)
//   move a file       getEditsForFileRename (every import of it, and its
//                     own relative imports)
//   move a declaration  the "Move to file" refactoring
//   add_parameter     the declaration, the implementations the service
//                     finds for it, and every call findReferences finds
//   remove_parameter  the same, for a parameter no code reads
//
// The program is every file of the repository's tsconfig.json and
// jsconfig.json files (outside node_modules), or every source file when
// it has none, with the options of the config nearest the edited file.
//
// Usage: node main.js TYPESCRIPT_MODULE < request.json
// Writes {"files": {path: content}, "moved": [[from, to]], "notes": []}
// or {"error": "..."}; paths relative to the root.
"use strict";

const fs = require("fs");
const path = require("path");
const ts = require(process.argv[2]);

const SOURCE = /\.(ts|tsx|mts|cts|js|jsx|mjs|cjs)$/;

function walk(dir, out) {
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    if (entry.name === "node_modules" || entry.name.startsWith(".")) continue;
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) walk(full, out);
    else out.push(full);
  }
  return out;
}

function configs(root) {
  return walk(root, []).filter((f) => /\/(tsconfig|jsconfig)(\.[\w-]+)?\.json$/.test(f));
}

function parsed(config) {
  const host = { ...ts.sys, onUnRecoverableConfigFileDiagnostic: () => {} };
  try {
    return ts.getParsedCommandLineOfConfigFile(config, {}, host);
  } catch (e) {
    return undefined;
  }
}

function program(root, file) {
  const names = new Set();
  let options;
  let nearest;
  for (const config of configs(root)) {
    const p = parsed(config);
    if (!p) continue;
    p.fileNames.forEach((f) => names.add(path.resolve(f)));
    const dir = path.dirname(config);
    if (file.startsWith(dir + path.sep) && (!nearest || dir.length > nearest.length)) {
      nearest = dir;
      options = p.options;
    }
  }
  if (!names.size) {
    walk(root, []).filter((f) => SOURCE.test(f) && !f.endsWith(".d.ts")).forEach((f) => names.add(f));
  }
  names.add(file);
  options = { ...(options || {}), allowJs: true, noEmit: true };
  return { names: [...names], options };
}

function service(root, names, options) {
  const versions = new Map();
  const texts = new Map();
  const host = {
    getScriptFileNames: () => names,
    getScriptVersion: (f) => String(versions.get(f) || 0),
    getScriptSnapshot: (f) => {
      const text = texts.has(f) ? texts.get(f) : ts.sys.readFile(f);
      return text === undefined ? undefined : ts.ScriptSnapshot.fromString(text);
    },
    getCurrentDirectory: () => root,
    getCompilationSettings: () => options,
    getDefaultLibFileName: (o) => ts.getDefaultLibFilePath(o),
    fileExists: (f) => texts.has(f) || ts.sys.fileExists(f),
    readFile: (f) => (texts.has(f) ? texts.get(f) : ts.sys.readFile(f)),
    readDirectory: ts.sys.readDirectory,
    directoryExists: ts.sys.directoryExists,
    getDirectories: ts.sys.getDirectories,
  };
  return { ls: ts.createLanguageService(host, ts.createDocumentRegistry()), texts };
}

let FORMAT = ts.getDefaultFormatCodeSettings("\n");

// The indentation the edited file is written with, so code the service
// writes (a moved declaration) matches it.
function formatLike(text) {
  const indents = text.split("\n").map((l) => /^( +|\t+)\S/.exec(l)).filter(Boolean);
  const format = ts.getDefaultFormatCodeSettings("\n");
  if (!indents.length) return format;
  if (indents[0][1][0] === "\t") return { ...format, convertTabsToSpaces: false };
  const size = Math.min(...indents.map((m) => m[1].length));
  return { ...format, indentSize: size, tabSize: size };
}
const PREFERENCES = {
  providePrefixAndSuffixTextForRename: true,
  allowTextChangesInNewFiles: true,
  allowRenameOfImportPath: true,
  quotePreference: "auto",
  importModuleSpecifierPreference: "relative",
  importModuleSpecifierEnding: "auto",
};

// Edits per absolute file: [{start, end, text}].
class Edits {
  constructor() {
    this.byFile = new Map();
  }
  add(file, start, end, text) {
    if (!this.byFile.has(file)) this.byFile.set(file, []);
    const list = this.byFile.get(file);
    if (!list.some((e) => e.start === start && e.end === end && e.text === text)) {
      list.push({ start, end, text });
    }
  }
  addChanges(changes) {
    for (const c of changes) {
      for (const t of c.textChanges) {
        this.add(c.fileName, t.span.start, t.span.start + t.span.length, t.newText);
      }
      if (c.isNewFile && !this.byFile.has(c.fileName)) this.byFile.set(c.fileName, []);
    }
  }
  apply(read) {
    const out = {};
    for (const [file, list] of this.byFile) {
      let text = read(file) || "";
      list.sort((a, b) => b.start - a.start || b.end - a.end);
      for (const e of list) text = text.slice(0, e.start) + e.text + text.slice(e.end);
      out[file] = text;
    }
    return out;
  }
}

function offsetOf(text, line, name) {
  const lines = text.split("\n");
  if (!line || line < 1 || line > lines.length) return -1;
  const re = new RegExp(`(?<![\\w$])${name.replace(/[$]/g, "\\$")}(?![\\w$])`);
  // The graph may give the line a declaration's decorators start on.
  for (let l = line; l <= Math.min(lines.length, line + 20); l++) {
    const m = re.exec(lines[l - 1]);
    if (!m) continue;
    let at = 0;
    for (let i = 0; i < l - 1; i++) at += lines[i].length + 1;
    return at + m.index;
  }
  return -1;
}

function nodeAt(sf, pos) {
  let found;
  (function visit(n) {
    if (pos >= n.getStart(sf) && pos < n.getEnd()) {
      found = n;
      ts.forEachChild(n, visit);
    }
  })(sf);
  return found;
}

// The function-like node whose name starts at pos.
function functionAt(sf, pos) {
  let n = nodeAt(sf, pos);
  if (!n) return undefined;
  if (ts.isConstructorDeclaration(n)) {
    const keyword = n.getChildren(sf).find((c) => c.kind === ts.SyntaxKind.ConstructorKeyword);
    return keyword && keyword.getStart(sf) === pos ? n : undefined;
  }
  const p = n.parent;
  if (!p) return undefined;
  if (ts.isFunctionLike(p) && p.name === n) return p;
  if ((ts.isVariableDeclaration(p) || ts.isPropertyAssignment(p) || ts.isPropertyDeclaration(p)) &&
      p.name === n && p.initializer && ts.isFunctionLike(p.initializer)) {
    return p.initializer;
  }
  return undefined;
}

// The indentation elements share when each starts a line of its own (a
// list written one item a line), else null.
function ownLines(text, starts) {
  const indents = new Set();
  for (const at of starts) {
    const lineStart = text.lastIndexOf("\n", at - 1) + 1;
    const before = text.slice(lineStart, at);
    if (lineStart === 0 || before.trim()) return null;
    indents.add(before);
  }
  return indents.size === 1 ? [...indents][0] : null;
}

function gap(text, nodes, sf) {
  const indent = ownLines(text, nodes.map((n) => n.getStart(sf)));
  return indent === null ? ", " : ",\n" + indent;
}

function isJs(file) {
  return /\.(js|jsx|mjs|cjs)$/.test(file);
}

// Where a list element at i is removed with its separating comma.
function dropRange(sf, list, i) {
  const el = list[i];
  if (i + 1 < list.length) return [el.getStart(sf), list[i + 1].getStart(sf)];
  if (i > 0) return [list[i - 1].getEnd(), el.getEnd()];
  return [el.getStart(sf), el.getEnd()];
}

function callOf(node) {
  let n = node;
  while (n.parent && (ts.isPropertyAccessExpression(n.parent) && n.parent.name === n)) n = n.parent;
  const p = n.parent;
  if (p && (ts.isCallExpression(p) || ts.isNewExpression(p)) && p.expression === n) return p;
  return undefined;
}

function main() {
  const request = JSON.parse(fs.readFileSync(0, "utf8"));
  const root = path.resolve(request.root);
  const file = path.join(root, request.file);
  const { names, options } = program(root, file);
  const { ls } = service(root, names, options);
  const edits = new Edits();
  const notes = [];
  const moved = [];
  const sf = () => ls.getProgram().getSourceFile(file);
  const source = sf();
  if (!source) throw new Error(`${request.file} is not in the program`);
  const text = source.text;
  FORMAT = formatLike(text);
  const short = request.name ? request.name.split(".").pop() : null;
  const pos = short ? offsetOf(text, request.line, short) : -1;
  if (short && pos < 0) throw new Error(`${request.name} is not on line ${request.line}`);

  if (request.op === "rename") {
    const locations = ls.findRenameLocations(file, pos, false, false, PREFERENCES);
    if (!locations) throw new Error(`${request.name} cannot be renamed here`);
    for (const l of locations) {
      edits.add(l.fileName, l.textSpan.start, l.textSpan.start + l.textSpan.length,
        (l.prefixText || "") + request.new_name + (l.suffixText || ""));
    }
  } else if (request.op === "move" && !short) {
    const target = path.join(root, request.destination);
    edits.addChanges(ls.getEditsForFileRename(file, target, FORMAT, PREFERENCES));
    moved.push([request.file, request.destination]);
  } else if (request.op === "move") {
    const target = path.join(root, request.destination);
    const n = nodeAt(source, pos);
    let decl = n;
    while (decl && decl.parent && decl.parent !== source) decl = decl.parent;
    if (!decl) throw new Error(`${request.name} is not a top-level declaration`);
    const range = { pos: decl.getStart(source), end: decl.getEnd() };
    const refactors = ls.getApplicableRefactors(file, range, PREFERENCES, undefined, undefined, true);
    const action = refactors.flatMap((r) => r.actions.map((a) => [r.name, a.name]))
      .find(([r]) => r === "Move to file");
    if (!action) throw new Error(`the TypeScript service offers no "Move to file" for ${request.name}`);
    if (!fs.existsSync(target)) {
      fs.mkdirSync(path.dirname(target), { recursive: true });
      fs.writeFileSync(target, "");
      names.push(target);
    }
    const result = ls.getEditsForRefactor(file, FORMAT, range, action[0], action[1], PREFERENCES,
      { targetFile: target });
    if (!result) throw new Error("the move gave no edits");
    edits.addChanges(result.edits);
  } else if (request.op === "add_parameter" || request.op === "remove_parameter") {
    parameters(ls, source, file, pos, request, edits, notes);
  } else {
    throw new Error(`tsrefactor does not perform ${request.op}`);
  }
  const files = edits.apply((f) => (fs.existsSync(f) ? fs.readFileSync(f, "utf8") : ""));
  const out = {};
  for (const [f, t] of Object.entries(files)) {
    const created = !fs.existsSync(f) || fs.readFileSync(f, "utf8") === "";
    out[path.relative(root, f)] = created ? t.replace(/^\n+/, "") : t;
  }
  process.stdout.write(JSON.stringify({ files: out, moved, notes }));
}

function parameters(ls, source, file, pos, request, edits, notes) {
  const fn = functionAt(source, pos);
  if (!fn) throw new Error(`${request.name} is not a function`);
  const p = request.parameter;
  const params = fn.parameters;
  const names = params.map((x) => x.name.getText(source));
  const rest = params.findIndex((x) => x.dotDotDotToken);
  const program = ls.getProgram();
  const checker = program.getTypeChecker();
  // The declarations that change: this one and the implementations the
  // service finds for it (an interface method's class methods).
  const family = [fn];
  const namePos = fn.name ? fn.name.getStart(source) : pos;
  for (const impl of ls.getImplementationAtPosition(file, namePos) || []) {
    const s = program.getSourceFile(impl.fileName);
    const other = s && functionAt(s, impl.textSpan.start);
    if (other && other !== fn && !family.includes(other)) family.push(other);
  }
  let index;
  if (request.op === "add_parameter") {
    if (names.includes(p.name)) throw new Error(`${request.name} already has ${p.name}`);
    if (p.default == null && p.value == null && !(p.values || []).length) {
      throw new Error(`existing calls of ${request.name} need a value for ${p.name}: give a default or the value they pass`);
    }
    const limit = rest >= 0 ? rest : params.length;
    // A position past the end is the end: after the last parameter,
    // before a rest parameter, which nothing may follow.
    index = p.index == null ? limit : Math.min(p.index, limit);
    const optionalBefore = params.slice(0, index).some((x) => x.questionToken || x.initializer);
    if (p.default == null && optionalBefore) {
      throw new Error(`${p.name} has no default but follows an optional parameter`);
    }
    for (const f of family) {
      const s = f.getSourceFile();
      const js = isJs(s.fileName);
      // A default of undefined is what an optional parameter already
      // means: written "name?: T" (plain "name" in JavaScript).
      const optional = p.default != null && p.default.trim() === "undefined";
      const written =
        p.name +
        (optional && !js ? "?" : "") +
        (p.type && !js ? `: ${p.type}` : "") +
        (p.default != null && !optional ? ` = ${p.default}` : "");
      const list = f.parameters;
      const sep = gap(s.text, [...list], s);
      if (index < list.length) {
        edits.add(s.fileName, list[index].getStart(s), list[index].getStart(s), written + sep);
      } else if (list.length) {
        edits.add(s.fileName, list[list.length - 1].getEnd(), list[list.length - 1].getEnd(), sep + written);
      } else {
        const open = s.text.indexOf("(", f.name ? f.name.getEnd() : f.getStart(s));
        edits.add(s.fileName, open + 1, open + 1, written);
      }
    }
  } else {
    index = names.indexOf(p.name);
    if (index < 0) throw new Error(`${request.name} has no parameter ${p.name}`);
    for (const f of family) {
      const s = f.getSourceFile();
      const param = f.parameters[index];
      if (!param) continue;
      if (ts.isIdentifier(param.name)) {
        const refs = ls.findReferences(s.fileName, param.name.getStart(s)) || [];
        const used = refs.flatMap((r) => r.references).some((r) => !r.isDefinition);
        if (used) throw new Error(`${request.name} still uses ${p.name}; removing it changes what the body does`);
      }
      const [a, b] = dropRange(s, f.parameters, index);
      edits.add(s.fileName, a, b, "");
    }
  }
  // Every call of a family member.
  const seen = new Set();
  const held = new Set();
  const missing = [];
  for (const f of family) {
    const s = f.getSourceFile();
    let at = f.name ? f.name.getStart(s) : undefined;
    if (ts.isConstructorDeclaration(f)) at = f.parent.name ? f.parent.name.getStart(s) : undefined;
    else if (!f.name && f.parent && (ts.isVariableDeclaration(f.parent) || ts.isPropertyAssignment(f.parent))) {
      at = f.parent.name.getStart(s);
    }
    if (at === undefined) continue;
    for (const symbol of ls.findReferences(s.fileName, at) || []) {
      for (const ref of symbol.references) {
        if (ref.isDefinition) continue;
        const rs = program.getSourceFile(ref.fileName);
        const node = nodeAt(rs, ref.textSpan.start);
        if (!node) continue;
        let call = callOf(node);
        if (!call && ts.isConstructorDeclaration(f)) call = superCall(node);
        if (!call) {
          if (family.some((m) => m === node.parent || m.parent === node.parent)) continue;
          if (ts.isMethodSignature(node.parent) || ts.isMethodDeclaration(node.parent)) continue;
          if (!ts.isImportSpecifier(node.parent) && !ts.isExportSpecifier(node.parent) &&
              !ts.isImportClause(node.parent) && !ts.isTypeReferenceNode(node.parent) &&
              !ts.isExpressionWithTypeArguments(node.parent) && !ts.isTypeQueryNode(node.parent)) {
            const { line } = rs.getLineAndCharacterOfPosition(ref.textSpan.start);
            notes.push(`${path.relative(request.root, rs.fileName)}:${line + 1}: ${node.getText(rs)} is used without a call`);
          }
          continue;
        }
        const key = `${rs.fileName}:${call.getStart(rs)}`;
        if (seen.has(key)) continue;
        seen.add(key);
        callArgument(rs, call, index, request, edits, notes, checker, held, missing);
      }
    }
  }
  if (missing.length) {
    // A call left without a value would not compile: nothing is written.
    throw new Error(`no value for ${p.name} at the call(s) at ${missing.sort().join(", ")}`);
  }
  if (held.size) notes.push(`${held.size} calls pass the ${p.name} they already hold`);
}

// The super(...) call in the constructor of a class that extends the
// class a heritage reference names.
function superCall(node) {
  let n = node;
  while (n && !ts.isHeritageClause(n)) n = n.parent;
  if (!n) return undefined;
  const cls = n.parent;
  const ctor = cls.members.find(ts.isConstructorDeclaration);
  if (!ctor || !ctor.body) return undefined;
  let found;
  (function visit(x) {
    if (!found && ts.isCallExpression(x) && x.expression.kind === ts.SyntaxKind.SuperKeyword) found = x;
    if (!found) ts.forEachChild(x, visit);
  })(ctor.body);
  return found;
}

// Whether a variable named like the new parameter, of the parameter's
// type, is in scope at call: such a call passes that variable (a caller
// holding its own ctx passes ctx) instead of the value given for calls
// that have nothing better.
function holds(checker, call, p) {
  if (!checker || !p.type || p.value === p.name) return false;
  const symbol = checker
    .getSymbolsInScope(call, ts.SymbolFlags.Variable)
    .find((x) => x.name === p.name);
  if (!symbol) return false;
  const type = checker.typeToString(checker.getTypeOfSymbolAtLocation(symbol, call));
  const squeeze = (t) => t.replace(/\s+/g, "");
  return squeeze(type) === squeeze(p.type);
}

// The argument the call at line (from 1) of file (relative to the root)
// passes: the value of the narrowest caller span holding it, else the
// value for every call. given tells whether a caller span chose it.
function valueAt(p, file, line) {
  let found = null;
  for (const v of p.values || []) {
    if (v.file === file && v.first <= line && line <= v.last &&
        (!found || v.last - v.first < found.last - found.first)) found = v;
  }
  return found ? { value: found.value, given: true } : { value: p.value, given: false };
}

function callArgument(s, call, index, request, edits, notes, checker, held, missing) {
  const args = call.arguments || [];
  const where = () => {
    const { line } = s.getLineAndCharacterOfPosition(call.getStart(s));
    return `${path.relative(request.root, s.fileName)}:${line + 1}`;
  };
  const spread = args.findIndex((a) => ts.isSpreadElement(a));
  if (spread >= 0 && spread <= index) {
    notes.push(`${where()}: the call spreads its arguments; change it by hand`);
    return;
  }
  const p = request.parameter;
  if (request.op === "add_parameter") {
    const { line } = s.getLineAndCharacterOfPosition(call.getStart(s));
    const chosen = valueAt(p, path.relative(request.root, s.fileName).split(path.sep).join("/"), line + 1);
    if (chosen.value == null) {
      // With a default the call may leave the argument out.
      if (p.default == null) missing.push(where());
      return;
    }
    if (args.length < index) {
      notes.push(`${where()}: the call leaves out earlier optional arguments; pass ${chosen.value} by hand`);
      return;
    }
    let value = chosen.value;
    // A value chosen for this caller is the plan's; the variable a caller
    // already holds stands in only for the value given for every call.
    if (!chosen.given && holds(checker, call, p)) {
      value = p.name;
      held.add(`${s.fileName}:${call.getStart(s)}`);
    }
    const sep = gap(s.text, [...args], s);
    if (index < args.length) {
      edits.add(s.fileName, args[index].getStart(s), args[index].getStart(s), value + sep);
    } else if (args.length) {
      edits.add(s.fileName, args[args.length - 1].getEnd(), args[args.length - 1].getEnd(), sep + value);
    } else {
      const close = call.getEnd() - 1;
      edits.add(s.fileName, close, close, value);
    }
    return;
  }
  if (index < args.length) {
    const [a, b] = dropRange(s, args, index);
    edits.add(s.fileName, a, b, "");
  }
}

try {
  main();
} catch (e) {
  process.stdout.write(JSON.stringify({ error: String(e && e.message ? e.message : e) }));
}
