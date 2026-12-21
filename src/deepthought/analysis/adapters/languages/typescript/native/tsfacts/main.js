// tsfacts reads JavaScript/TypeScript files with the TypeScript compiler
// and prints, as JSON lines, the string values the compiler's checker can
// give names and member accesses, for the service-contracts tool.
//
// Programs: one per tsconfig.json/jsconfig.json of the repository (outside
// node_modules), parsed by the compiler itself (extends, paths, baseUrl,
// include and exclude), and one inferred program (allowJs) for the files no
// config holds. Name resolution is the checker's: imports through relative
// paths, tsconfig paths and package exports, re-exports, aliases and
// namespace imports.
//
// A name or member access has a value when the symbol the checker resolves
// it to is
//   - an enum member with a string constant value (checker.getConstantValue),
//   - a const variable whose initializer has a value,
//   - a property of an object literal that initializes a const variable, or
//   - anything whose type is a single string literal type;
// and an initializer has a value when it is a string literal, a template or
// a + join with at least one part that has a value (the others are written
// as Placeholder), or a name or member access with one.
//
// Each output line is {"file", "start", "end", "value"} with UTF-8 byte
// offsets into the file as read from disk; {"file", "module", "resolved"}
// for each import or re-export specifier the compiler resolves to a file
// of the repository (outside node_modules); {"file", "program"} for each
// file read; {"file", "failures"} for names the checker failed on; or
// {"error"} for a config the compiler rejects; and {"file", "start",
// "end", "types"} for a parameter or return type written on a decorated
// method, with the repository's declarations of the named types it
// carries (declaredTypes).
//
// {"file", "proto": {...}} lines name the protobuf types generated code
// declares (protoFacts): protoc-gen-js's goog.exportSymbol, protobuf-es's
// fileDesc/messageDesc/enumDesc descriptors, Message<"name"> types and
// typeName properties, and ts-proto's protobufPackage.
//
// {"file", "start", "end", "setting", "package"} lines are reads of a
// configuration package's setting by key path ("a.b"): node-config
// ("config": config.get("a.b"), config.a.b), whose value the repository's
// config directory gives (service_contracts.config_documents), and
// convict (conf.get("a.b")), with the "variable" and "fallback" its
// schema's env and default give and the file "declared" in. The package is
// the one the compiler resolves the name to (emitConfig). @nestjs/config's
// ConfigService.get("ns.a")/getOrThrow reads the property the factory
// registerAs("ns", ...) returns, and get("NAME") the environment variable,
// given as "variable" and "fallback" the same way (nestSetting).
//
// Globals a build defines (the Angular CLI "define" option) are given as
// DEFINES, a JSON list of [directory, {name: value}]: an ambient
// `declare const NAME` without initializer takes the value the innermost
// project around the file using it defines.
//
// Usage: node main.js TYPESCRIPT_MODULE ROOT DEFINES UNBUILT STAND_INS SENT < files (one relative
// path a line)
"use strict";

const fs = require("fs");
const path = require("path");

const ts = require(process.argv[2]);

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
const root = path.resolve(process.argv[3]);
const wanted = new Set(
  readStdin()
    .split("\n")
    .filter((line) => line.length > 0),
);
const defines = JSON.parse(process.argv[4] || "[]");
// {"package/subpath": absolute source file} of workspace packages whose
// entry points name build output that does not exist
// (js_dependencies.unbuilt_entries): an import of one reads its source, as
// it would read the built declarations, through each program's paths.
const unbuilt = JSON.parse(process.argv[5] || "{}");

// The directory of the package.json nearest above a file.
function packageDirectory(file) {
  let directory = path.dirname(file);
  for (;;) {
    if (fs.existsSync(path.join(directory, "package.json"))) return directory;
    const parent = path.dirname(directory);
    if (parent === directory) return null;
    directory = parent;
  }
}

function withUnbuilt(options) {
  const names = Object.keys(unbuilt);
  if (names.length === 0) return options;
  const paths = { ...(options.paths || {}) };
  const base = options.baseUrl || options.pathsBasePath || root;
  for (const name of names) {
    if (!(name in paths)) {
      paths[name] = [unbuilt[name]];
      continue;
    }
    // A mapping into the package's own build output
    // ("@scope/lib": ["../lib/dist"]) declares types only: read the
    // source it was built from, as an import through node_modules does.
    const pkg = packageDirectory(unbuilt[name]);
    const targets = paths[name];
    if (
      pkg !== null &&
      Array.isArray(targets) &&
      targets.length > 0 &&
      targets.every((t) => {
        const resolved = path.resolve(base, t);
        return resolved !== pkg && resolved.startsWith(pkg + path.sep);
      })
    ) {
      paths[name] = [unbuilt[name]];
    }
  }
  return {
    ...options,
    paths,
    pathsBasePath: options.pathsBasePath || options.baseUrl || root,
  };
}
const PLACEHOLDER = "\u0000";

function defined(file, name) {
  let best = null;
  for (const [directory, values] of defines) {
    if ((directory === "" || file.startsWith(directory + "/")) && (best === null || directory.length > best[0].length)) {
      best = [directory, values];
    }
  }
  const value = best && best[1][name];
  return typeof value === "string" ? value : null;
}
const MAX_DEPTH = 12;

function emit(item) {
  process.stdout.write(JSON.stringify(item) + "\n");
}

function relative(file) {
  return path.relative(root, file).split(path.sep).join("/");
}

function configs() {
  const found = [];
  const walk = (directory) => {
    let entries;
    try {
      entries = fs.readdirSync(directory, { withFileTypes: true });
    } catch (error) {
      return;
    }
    entries.sort((a, b) => (a.name < b.name ? -1 : a.name > b.name ? 1 : 0));
    for (const entry of entries) {
      if (entry.isDirectory()) {
        if (entry.name === "node_modules" || entry.name.startsWith(".")) continue;
        walk(path.join(directory, entry.name));
      } else if (entry.name === "tsconfig.json" || entry.name === "jsconfig.json") {
        found.push(path.join(directory, entry.name));
      }
    }
  };
  walk(root);
  return found;
}

// Members whose value is sent (a router library's reply object's
// json(body), or its body property assigned), as JSON {"methods": [...],
// "properties": [...], "received": [[path, argument], ...]}: argv[7].
// Their values are typed as sent() reads. "received" are the member paths
// a request object holds its body at (req.body; with the string argument
// of a last method call, c.req.valid("json")): those expressions are typed
// too (received()).
const sentMembers = JSON.parse(process.argv[7] || "{}");
const SENT_METHODS = new Set(sentMembers.methods || []);
const SENT_PROPERTIES = new Set(sentMembers.properties || []);
const RECEIVED = sentMembers.received || [];

// Only names resolve; nothing is emitted or type-checked in full, and no
// @types package is loaded. Of the default library only ES5 and promises
// are: the standard utility types (Partial, Pick, Record...) and Promise,
// so a value's type is inferred through them (an awaited call's result,
// the members a type takes from an object literal).
const QUIET = {
  noLib: false,
  lib: ["lib.es5.d.ts", "lib.es2015.promise.d.ts"],
  types: [],
  noEmit: true,
  skipLibCheck: true,
};

// Configurations read in place of missing ones the repository's configs
// extend (a file a framework generates by running its config), as JSON
// {relative path: configuration}: argv[6].
const standIns = new Map(
  Object.entries(JSON.parse(process.argv[6] || "{}")).map(([file, config]) => [
    path.resolve(root, file),
    JSON.stringify(config),
  ]),
);
const configHost = {
  ...ts.sys,
  fileExists: (file) => standIns.has(path.resolve(file)) || ts.sys.fileExists(file),
  readFile: (file, encoding) => {
    const standIn = standIns.get(path.resolve(file));
    return standIn !== undefined ? standIn : ts.sys.readFile(file, encoding);
  },
  onUnRecoverableConfigFileDiagnostic: () => {},
};

function programs() {
  const made = [];
  const covered = new Set();
  // A solution-style config ("files": [] with "references", as Nx, Angular
  // and Vite workspaces write) holds no file itself: its referenced
  // configs (tsconfig.app.json, say), which configs() does not find by
  // name, are read after it.
  const queue = configs();
  const seen = new Set(queue);
  while (queue.length > 0) {
    const config = queue.shift();
    if (!fs.existsSync(config)) continue;
    const parsed = ts.getParsedCommandLineOfConfigFile(config, { allowJs: true }, configHost);
    if (!parsed) {
      emit({ error: relative(config) });
      continue;
    }
    for (const reference of parsed.projectReferences || []) {
      let target = reference.path;
      if (!target.endsWith(".json")) target = path.join(target, "tsconfig.json");
      target = path.resolve(target);
      if (!seen.has(target)) {
        seen.add(target);
        queue.push(target);
      }
    }
    const names = parsed.fileNames.filter((f) => wanted.has(relative(f)));
    if (names.length === 0) continue;
    names.forEach((f) => covered.add(relative(f)));
    made.push([relative(config), names, withUnbuilt({ ...parsed.options, ...QUIET })]);
  }
  const rest = [...wanted]
    .filter((f) => !covered.has(f))
    .map((f) => path.join(root, f));
  if (rest.length > 0) {
    made.push([
      "",
      rest,
      withUnbuilt({
        allowJs: true,
        jsx: ts.JsxEmit.Preserve,
        module: ts.ModuleKind.ESNext,
        moduleResolution: ts.ModuleResolutionKind.Bundler,
        target: ts.ScriptTarget.ESNext,
        ...QUIET,
      }),
    ]);
  }
  return made;
}

// The tables of the files read last: the readers ask for a file's table
// at every name they report, and building one walks the whole text (a
// megabyte-long bundle took minutes). Only a few are kept, as a table holds
// four bytes per character.
const offsetTables = new Map();
const OFFSET_TABLES_KEPT = 8;

function byteOffsets(text, fileName) {
  const made = offsetTables.get(fileName);
  if (made && made.text === text) return made.offset;
  const offset = offsetTable(text, fileName);
  offsetTables.delete(fileName);
  offsetTables.set(fileName, { text, offset });
  if (offsetTables.size > OFFSET_TABLES_KEPT) {
    offsetTables.delete(offsetTables.keys().next().value);
  }
  return offset;
}

function offsetTable(text, fileName) {
  // UTF-16 position -> UTF-8 byte offset; the compiler drops a BOM.
  let bom = false;
  try {
    const head = fs.readFileSync(fileName).subarray(0, 3);
    bom = head.length === 3 && head[0] === 0xef && head[1] === 0xbb && head[2] === 0xbf;
  } catch (error) {
    bom = false;
  }
  // eslint-disable-next-line no-control-regex
  if (/^[\u0000-\u007f]*$/.test(text)) return bom ? (pos) => pos + 3 : (pos) => pos;
  const table = new Uint32Array(text.length + 1);
  let bytes = 0;
  for (let i = 0; i < text.length; i++) {
    table[i] = bytes;
    const code = text.charCodeAt(i);
    if (code < 0x80) bytes += 1;
    else if (code < 0x800) bytes += 2;
    else if (code >= 0xd800 && code <= 0xdbff) {
      bytes += 4;
      table[++i] = bytes; // the low surrogate
      continue;
    } else bytes += 3;
  }
  table[text.length] = bytes;
  return bom ? (pos) => table[pos] + 3 : (pos) => table[pos];
}

// Names a module's `export *` declarations give more than once: the
// compiler reports them (TS2308) and ECMAScript exports none of them.
const AMBIGUOUS = new Map();
function ambiguous(program, file) {
  if (!AMBIGUOUS.has(file.fileName)) {
    const names = new Set();
    if (file.statements.some((s) => ts.isExportDeclaration(s) && !s.exportClause)) {
      for (const diagnostic of program.getSemanticDiagnostics(file)) {
        if (diagnostic.code !== 2308) continue;
        const text = ts.flattenDiagnosticMessageText(diagnostic.messageText, "\n");
        const match = /member named '([^']+)'/.exec(text);
        if (match) names.add(match[1]);
      }
    }
    AMBIGUOUS.set(file.fileName, names);
  }
  return AMBIGUOUS.get(file.fileName);
}

// {program: Map(object literal -> Set of member names code writes)}.
const WRITES = new WeakMap();
function analyze(program, checker, file, seen) {
  // {parameter declaration: argument node} while a call's value is read.
  const bound = new Map();
  let failures = 0;
  const offset = byteOffsets(file.text, file.fileName);
  const out = relative(file.fileName);
  function unwrap(node) {
    while (
      ts.isParenthesizedExpression(node) ||
      ts.isAsExpression(node) ||
      ts.isSatisfiesExpression(node) ||
      ts.isTypeAssertionExpression(node) ||
      ts.isNonNullExpression(node)
    ) {
      node = node.expression;
    }
    return node;
  }
  function join(parts) {
    if (!parts.some((p) => p !== null)) return null;
    return parts.map((p) => (p === null ? PLACEHOLDER : p)).join("");
  }
  function valueOf(node, depth) {
    if (!node || depth > MAX_DEPTH) return null;
    node = unwrap(node);
    if (ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node)) {
      return node.text;
    }
    if (ts.isTemplateExpression(node)) {
      const parts = [node.head.text];
      for (const span of node.templateSpans) {
        parts.push(valueOf(span.expression, depth + 1), span.literal.text);
      }
      return join(parts);
    }
    if (ts.isBinaryExpression(node) && node.operatorToken.kind === ts.SyntaxKind.PlusToken) {
      return join([valueOf(node.left, depth + 1), valueOf(node.right, depth + 1)]);
    }
    if (
      ts.isIdentifier(node) ||
      ts.isPropertyAccessExpression(node) ||
      (ts.isElementAccessExpression(node) && ts.isStringLiteral(node.argumentExpression))
    ) {
      return named(node, depth);
    }
    return null;
  }
  function named(node, depth) {
    const symbol = resolved(node);
    if (symbol === null) return null;
    const declaration = symbol && (symbol.valueDeclaration || (symbol.declarations || [])[0]);
    if (declaration) {
      if (ts.isParameter(declaration) && bound.has(declaration)) {
        return valueOf(bound.get(declaration), depth + 1);
      }
      if (ts.isEnumMember(declaration)) {
        const value = checker.getConstantValue(declaration);
        return typeof value === "string" ? value : null;
      }
      if (
        ts.isVariableDeclaration(declaration) &&
        ts.getCombinedNodeFlags(declaration) & ts.NodeFlags.Const &&
        declaration.initializer &&
        ts.isIdentifier(declaration.name)
      ) {
        return valueOf(declaration.initializer, depth + 1);
      }
      if (
        ts.isVariableDeclaration(declaration) &&
        !declaration.initializer &&
        ts.isIdentifier(declaration.name) &&
        ts.getCombinedModifierFlags(declaration) & ts.ModifierFlags.Ambient
      ) {
        const value = defined(relative(node.getSourceFile().fileName), declaration.name.text);
        if (value !== null) return value;
      }
      if (
        ts.isPropertyAssignment(declaration) &&
        constObject(declaration.parent) &&
        !written(declaration.parent, propertyKey(declaration.name))
      ) {
        return valueOf(declaration.initializer, depth + 1);
      }
    }
    const type = checker.getTypeAtLocation(node);
    if (type && type.isStringLiteral()) return type.value;
    // A member the checker types only by an interface or a spread: read
    // it from the object literal the code builds (config.api.prefix of
    // export default {...config} where config: Config = {api: {...}}).
    const name = memberName(node);
    if (name === null) return null;
    const member = memberOf(objectOf(node.expression, depth + 1), name, depth + 1);
    return member ? valueOf(member, depth + 1) : null;
  }
  function memberName(node) {
    if (ts.isPropertyAccessExpression(node)) return node.name.text;
    if (ts.isElementAccessExpression(node) && ts.isStringLiteral(node.argumentExpression)) {
      return node.argumentExpression.text;
    }
    return null;
  }
  // The object literal an expression holds, for a const's or a module's
  // default export's literal (constObject): through const names, imports,
  // default exports and members of such literals; null otherwise.
  function objectOf(node, depth) {
    if (!node || depth > MAX_DEPTH) return null;
    node = unwrap(node);
    if (ts.isObjectLiteralExpression(node)) return constObject(node) ? node : null;
    if (ts.isIdentifier(node)) {
      const symbol = resolved(node);
      const declaration = symbol && (symbol.valueDeclaration || (symbol.declarations || [])[0]);
      if (!declaration) return null;
      if (
        ts.isVariableDeclaration(declaration) &&
        ts.getCombinedNodeFlags(declaration) & ts.NodeFlags.Const &&
        declaration.initializer &&
        ts.isIdentifier(declaration.name)
      ) {
        return objectOf(declaration.initializer, depth + 1);
      }
      if (ts.isExportAssignment(declaration)) return objectOf(declaration.expression, depth + 1);
      return null;
    }
    const name = memberName(node);
    if (name === null) return null;
    return objectOf(memberOf(objectOf(node.expression, depth + 1), name, depth + 1), depth + 1);
  }
  // The expression an object literal gives its member ``name``: the last
  // property of that name, or what a spread after it gives. A spread or a
  // computed name the code does not fix may hold the member: no value.
  function memberOf(literal, name, depth) {
    if (!literal || depth > MAX_DEPTH || written(literal, name)) return null;
    const properties = literal.properties;
    for (let i = properties.length - 1; i >= 0; i--) {
      const property = properties[i];
      if (ts.isSpreadAssignment(property)) {
        const spread = objectOf(property.expression, depth + 1);
        if (spread === null) return null;
        const found = memberOf(spread, name, depth + 1);
        if (found !== null) return found;
        if (spreadHas(spread, name, depth + 1)) return null;
        continue;
      }
      const key = property.name;
      if (!key) return null;
      if (ts.isComputedPropertyName(key)) return null;
      if (!(ts.isIdentifier(key) || ts.isStringLiteral(key)) || key.text !== name) continue;
      if (ts.isPropertyAssignment(property)) return property.initializer;
      if (ts.isShorthandPropertyAssignment(property)) return property.name;
      return null;
    }
    return null;
  }
  function propertyKey(name) {
    return ts.isIdentifier(name) || ts.isStringLiteral(name) || ts.isNumericLiteral(name)
      ? name.text
      : null;
  }
  // Whether code anywhere in the program writes member ``name`` of the
  // object a const literal builds (obj.a = x, obj.a += x, obj.a++, delete
  // obj.a, obj[key] = x for any key): the literal's value is then not the
  // member's. Collected once per program.
  function written(literal, name) {
    let writes = WRITES.get(program);
    if (writes === undefined) {
      writes = new Map();
      WRITES.set(program, writes);
      const note = (target) => {
        target = unwrap(target);
        let member = null;
        if (ts.isPropertyAccessExpression(target)) member = target.name.text;
        else if (ts.isElementAccessExpression(target)) {
          member = ts.isStringLiteral(target.argumentExpression)
            ? target.argumentExpression.text
            : "*";
        } else return;
        let object = null;
        try {
          object = objectOf(target.expression, 0);
        } catch (error) {
          failures += 1;
        }
        if (object === null) return;
        if (!writes.has(object)) writes.set(object, new Set());
        writes.get(object).add(member);
      };
      const walk = (node) => {
        if (
          ts.isBinaryExpression(node) &&
          node.operatorToken.kind >= ts.SyntaxKind.FirstAssignment &&
          node.operatorToken.kind <= ts.SyntaxKind.LastAssignment
        ) {
          note(node.left);
        } else if (
          (ts.isPrefixUnaryExpression(node) || ts.isPostfixUnaryExpression(node)) &&
          (node.operator === ts.SyntaxKind.PlusPlusToken ||
            node.operator === ts.SyntaxKind.MinusMinusToken)
        ) {
          note(node.operand);
        } else if (ts.isDeleteExpression(node)) {
          note(node.expression);
        }
        ts.forEachChild(node, walk);
      };
      for (const source of program.getSourceFiles()) {
        if (!source.isDeclarationFile && !source.fileName.includes("/node_modules/")) walk(source);
      }
    }
    const names = writes.get(literal);
    return names !== undefined && (names.has(name) || names.has("*"));
  }
  // Whether a literal names ``name`` in a way memberOf gives no expression
  // for (a method or accessor, a computed name, an unknown spread).
  function spreadHas(literal, name, depth) {
    if (depth > MAX_DEPTH) return true;
    return literal.properties.some((property) => {
      if (ts.isSpreadAssignment(property)) {
        const spread = objectOf(property.expression, depth + 1);
        return spread === null || spreadHas(spread, name, depth + 1);
      }
      const key = property.name;
      return !key || ts.isComputedPropertyName(key) || key.text === name;
    });
  }
  // The string literals a name or member access may hold where the
  // checker narrowed it (a switch case or equality test on it): its type
  // there is a union of string literals that its declared type is not
  // (string, or a wider union). Null otherwise: a declared union is every
  // value the code allows, not one the code chose.
  function alternatives(node) {
    if (!(ts.isIdentifier(node) || ts.isPropertyAccessExpression(node))) return null;
    const literals = (type) => {
      const parts = type && type.isUnion() ? type.types : [type];
      const values = [];
      for (const part of parts) {
        if (!part || !part.isStringLiteral()) return null;
        values.push(part.value);
      }
      return values;
    };
    const here = literals(checker.getTypeAtLocation(node));
    if (!here || here.length < 2) return null;
    // Declared as text (string, possibly optional) or as a wider union of
    // literals; a type parameter's constraint is every value its callers
    // may pass, which they fold themselves.
    const declaredType = declared(node, 0);
    if (!declaredType) return null;
    let text = false;
    const allowed = new Set();
    for (const part of declaredType.isUnion() ? declaredType.types : [declaredType]) {
      if (part.flags & ts.TypeFlags.String) text = true;
      else if (part.isStringLiteral()) allowed.add(part.value);
      else if (!(part.flags & (ts.TypeFlags.Undefined | ts.TypeFlags.Null))) return null;
    }
    if (!text && !(allowed.size > new Set(here).size && here.every((v) => allowed.has(v)))) {
      return null;
    }
    return [...new Set(here)].sort();
  }
  // The type a name or member access has as declared, before the checker
  // narrows it where it is read (a member access: the member of the
  // declared type of what it is read from).
  function declared(node, depth) {
    if (depth > MAX_DEPTH || typeof checker.getTypeOfSymbol !== "function") return null;
    node = unwrap(node);
    if (ts.isIdentifier(node)) {
      const symbol = checker.getSymbolAtLocation(node);
      return symbol ? checker.getTypeOfSymbol(symbol) : null;
    }
    if (ts.isPropertyAccessExpression(node)) {
      const holder = declared(node.expression, depth + 1);
      const member = holder && checker.getPropertyOfType(holder, node.name.text);
      return member ? checker.getTypeOfSymbol(member) : null;
    }
    return checker.getTypeAtLocation(node);
  }
  // The symbol a name or member access refers to, through imports and
  // re-exports; null for a name a module's export * gives ambiguously
  // (which has no value), undefined when the checker gives none.
  function resolved(node) {
    let symbol = checker.getSymbolAtLocation(
      ts.isElementAccessExpression(node) ? node.argumentExpression : node,
    );
    if (symbol && symbol.flags & ts.SymbolFlags.Alias) {
      // Each import or re-export on the way: a name that a module's
      // export * gives ambiguously has no value.
      let step = symbol;
      for (let i = 0; step && step.flags & ts.SymbolFlags.Alias && i < MAX_DEPTH; i++) {
        for (const declaration of step.declarations || []) {
          const holder = ts.findAncestor(
            declaration,
            (n) => ts.isImportDeclaration(n) || ts.isExportDeclaration(n),
          );
          const specifier = holder && holder.moduleSpecifier;
          const target = specifier && checker.getSymbolAtLocation(specifier);
          const source = target && target.valueDeclaration;
          const name = (declaration.propertyName || declaration.name || {}).text;
          if (source && ts.isSourceFile(source) && name && ambiguous(program, source).has(name)) {
            return null;
          }
        }
        try {
          step = checker.getImmediateAliasedSymbol(step);
        } catch (error) {
          step = undefined;
        }
      }
      try {
        symbol = checker.getAliasedSymbol(symbol);
      } catch (error) {
        symbol = undefined;
      }
    }
    return symbol;
  }
  // The name an environment read gives (process.env.NAME,
  // process.env["NAME"], import.meta.env.NAME), else null. process is
  // Node's global: no declaration of it in the repository's own files.
  function environmentName(node) {
    node = unwrap(node);
    let owner, name;
    if (ts.isPropertyAccessExpression(node)) {
      owner = node.expression;
      name = node.name.text;
    } else if (ts.isElementAccessExpression(node) && ts.isStringLiteral(node.argumentExpression)) {
      owner = node.expression;
      name = node.argumentExpression.text;
    } else {
      return null;
    }
    owner = unwrap(owner);
    if (!ts.isPropertyAccessExpression(owner) || owner.name.text !== "env") return null;
    const object = owner.expression;
    if (ts.isMetaProperty(object)) return name;
    if (!ts.isIdentifier(object) || object.text !== "process") return null;
    const symbol = checker.getSymbolAtLocation(object);
    const own = ((symbol && symbol.declarations) || []).some((d) => {
      const where = relative(d.getSourceFile().fileName);
      return !where.startsWith("..") && !where.split("/").includes("node_modules");
    });
    return own ? null : name;
  }
  // The single expression a function returns: an arrow's expression body,
  // or the one return statement of a body with no other statements. A
  // function with parameters counts only for ``call``, a call of it with
  // arguments: each plain parameter then has the value of its argument
  // there (``bound``), unknown text where that has none, so a path helper
  // (id) => `/a/${id}` gives "/a/<unknown>".
  function returned(declaration, call) {
    if (!declaration) return null;
    if (ts.isVariableDeclaration(declaration)) {
      if (!(ts.getCombinedNodeFlags(declaration) & ts.NodeFlags.Const)) return null;
      declaration = declaration.initializer && unwrap(declaration.initializer);
    } else if (ts.isPropertyAssignment(declaration)) {
      // A member of a const object: a: () => "/a".
      if (!constObject(declaration.parent)) return null;
      declaration = unwrap(declaration.initializer);
    }
    if (
      !declaration ||
      !(
        ts.isFunctionDeclaration(declaration) ||
        ts.isArrowFunction(declaration) ||
        ts.isFunctionExpression(declaration) ||
        // A static method: Class.name() calls that declaration, which no
        // instance overrides.
        (ts.isMethodDeclaration(declaration) &&
          (ts.getCombinedModifierFlags(declaration) & ts.ModifierFlags.Static) !== 0) ||
        // A method of a const object: a() { return "/a"; }.
        (ts.isMethodDeclaration(declaration) &&
          ts.isObjectLiteralExpression(declaration.parent) &&
          constObject(declaration.parent))
      ) ||
      (declaration.parameters.length > 0 && !call) ||
      !declaration.body
    ) {
      return null;
    }
    if (call) {
      declaration.parameters.forEach((parameter, i) => {
        if (ts.isIdentifier(parameter.name) && !parameter.dotDotDotToken && i < call.arguments.length) {
          bound.set(parameter, call.arguments[i]);
        }
      });
    }
    if (!ts.isBlock(declaration.body)) return declaration.body;
    const statements = declaration.body.statements;
    if (statements.length !== 1 || !ts.isReturnStatement(statements[0])) return null;
    return statements[0].expression || null;
  }
  // What an expression reads from the environment: {env, fallback} for a
  // read, or a read with a fallback (read || text, read ?? text), through
  // const names, imports and calls of functions without parameters that
  // return one; null otherwise. fallback is null when the code gives none.
  function environmentOf(node, depth) {
    if (!node || depth > MAX_DEPTH) return null;
    node = unwrap(node);
    const name = environmentName(node);
    if (name !== null) return { env: name, fallback: null };
    if (
      ts.isBinaryExpression(node) &&
      (node.operatorToken.kind === ts.SyntaxKind.BarBarToken ||
        node.operatorToken.kind === ts.SyntaxKind.QuestionQuestionToken)
    ) {
      // The read may come through a name (ENV.BASE || "/api"); a fallback
      // given there already is the one it takes.
      const left = environmentOf(node.left, depth + 1);
      if (left === null) return null;
      if (left.fallback !== null) return left;
      const fallback = valueOf(node.right, depth + 1);
      return fallback === null ? null : { env: left.env, fallback };
    }
    if (ts.isCallExpression(node) && node.arguments.length === 0) {
      const target = called(node);
      return target ? environmentOf(target, depth + 1) : null;
    }
    if (ts.isIdentifier(node) || ts.isPropertyAccessExpression(node)) {
      const symbol = resolved(node);
      const declaration = symbol && (symbol.valueDeclaration || (symbol.declarations || [])[0]);
      if (
        declaration &&
        ts.isVariableDeclaration(declaration) &&
        ts.getCombinedNodeFlags(declaration) & ts.NodeFlags.Const &&
        declaration.initializer &&
        ts.isIdentifier(declaration.name)
      ) {
        return environmentOf(declaration.initializer, depth + 1);
      }
      // A member of a const object no code writes (ENV = {BASE:
      // import.meta.env.VITE_BASE}), as the value folds read it.
      if (
        declaration &&
        ts.isPropertyAssignment(declaration) &&
        constObject(declaration.parent) &&
        !written(declaration.parent, propertyKey(declaration.name))
      ) {
        return environmentOf(declaration.initializer, depth + 1);
      }
    }
    return null;
  }
  // The expression a call of a function without parameters returns, for a
  // call with no arguments of a function the compiler resolves.
  function called(call, parameters) {
    // ``parameters``: the call's arguments bind the function's parameters.
    const callee = unwrap(call.expression);
    if (!ts.isIdentifier(callee) && !ts.isPropertyAccessExpression(callee)) return null;
    const symbol = resolved(callee);
    if (!symbol) return null;
    return returned(symbol.valueDeclaration || (symbol.declarations || [])[0], parameters ? call : null);
  }
  function constObject(literal) {
    // An object literal initializing a const or exported as a module's
    // default (nested literals too): no code can bind another object there.
    let node = literal;
    while (ts.isObjectLiteralExpression(node)) {
      let parent = node.parent;
      while (
        ts.isParenthesizedExpression(parent) ||
        ts.isAsExpression(parent) ||
        ts.isSatisfiesExpression(parent)
      ) {
        parent = parent.parent;
      }
      if (ts.isPropertyAssignment(parent)) {
        node = parent.parent;
        continue;
      }
      if (ts.isExportAssignment(parent)) return true;
      return (
        ts.isVariableDeclaration(parent) &&
        (ts.getCombinedNodeFlags(parent) & ts.NodeFlags.Const) !== 0
      );
    }
    return false;
  }
  // -- Configuration packages: node-config ("config") and convict ------
  //
  // A read of a setting by its key path: node-config's config.get("a.b"),
  // config.a.b and config["a"].b, and convict's conf.get("a.b") and
  // conf.getProperties().a.b, where the package is what the compiler
  // resolves the name to (an import or require of the package, through
  // const names and the repository's own re-exports), never the name as
  // written. The path continues through a const holding a part
  // (const q = config.get("queues"); q.data), an object destructuring of
  // one (const { data } = config.get("queues")), and a readonly field
  // initialized with one or assigned once in its class's constructor.
  const compilerOptions = program.getCompilerOptions();
  const packages = new Map();
  // The package a module specifier names: its text when the compiler
  // resolves it to no file of the repository (an installed package, or
  // one not installed here), else null.
  function packageNamed(specifier) {
    if (!specifier || !ts.isStringLiteralLike(specifier)) return null;
    const text = specifier.text;
    if (text.startsWith(".") || text.startsWith("/")) return null;
    const from = specifier.getSourceFile().fileName;
    const key = `${from}\u0000${text}`;
    if (!packages.has(key)) {
      let name = text;
      const found = ts.resolveModuleName(text, from, compilerOptions, ts.sys).resolvedModule;
      if (found && !found.isExternalLibraryImport) {
        const target = relative(found.resolvedFileName);
        if (!target.startsWith("..") && !target.split("/").includes("node_modules")) name = null;
      }
      packages.set(key, name);
    }
    return packages.get(key);
  }
  function isRequire(node) {
    return (
      ts.isCallExpression(node) &&
      ts.isIdentifier(node.expression) &&
      node.expression.text === "require" &&
      node.arguments.length === 1 &&
      ts.isStringLiteralLike(node.arguments[0])
    );
  }
  function isConst(declaration) {
    return (
      ts.isVariableDeclaration(declaration) &&
      (ts.getCombinedNodeFlags(declaration) & ts.NodeFlags.Const) !== 0 &&
      declaration.initializer !== undefined
    );
  }
  // The package whose module object an expression is: a default or
  // namespace import, import x = require(...) or require(...) of it,
  // through const names and the repository's re-exports; null otherwise.
  function packageObject(node, depth) {
    if (!node || depth > MAX_DEPTH) return null;
    node = unwrap(node);
    if (isRequire(node)) return packageNamed(node.arguments[0]);
    if (!ts.isIdentifier(node)) return null;
    let symbol = checker.getSymbolAtLocation(node);
    for (let i = 0; symbol && i < MAX_DEPTH; i++) {
      const declarations = symbol.declarations || [];
      if (declarations.length !== 1) return null;
      const declaration = declarations[0];
      if (ts.isImportClause(declaration) && declaration.name) {
        const found = packageNamed(declaration.parent.moduleSpecifier);
        if (found !== null) return found;
      } else if (ts.isNamespaceImport(declaration)) {
        const found = packageNamed(declaration.parent.parent.moduleSpecifier);
        if (found !== null) return found;
      } else if (ts.isImportEqualsDeclaration(declaration)) {
        const reference = declaration.moduleReference;
        if (ts.isExternalModuleReference(reference)) {
          const found = packageNamed(reference.expression);
          if (found !== null) return found;
        }
      } else if (ts.isVariableDeclaration(declaration)) {
        return isConst(declaration) && ts.isIdentifier(declaration.name)
          ? packageObject(declaration.initializer, depth + 1)
          : null;
      } else if (ts.isExportAssignment(declaration)) {
        return packageObject(declaration.expression, depth + 1);
      }
      if (!(symbol.flags & ts.SymbolFlags.Alias)) return null;
      try {
        symbol = checker.getImmediateAliasedSymbol(symbol);
      } catch (error) {
        return null;
      }
    }
    return null;
  }
  // An object literal an expression is, directly or as a const's.
  function objectLiteral(node, depth) {
    if (!node || depth > MAX_DEPTH) return null;
    node = unwrap(node);
    if (ts.isObjectLiteralExpression(node)) return node;
    if (!ts.isIdentifier(node) && !ts.isPropertyAccessExpression(node)) return null;
    const symbol = resolved(node);
    const declaration = symbol && symbol.valueDeclaration;
    return declaration && isConst(declaration) && ts.isIdentifier(declaration.name)
      ? objectLiteral(declaration.initializer, depth + 1)
      : null;
  }
  // The convict(schema) call of the convict package an expression is the
  // instance of, directly or as a const's (through imports); null otherwise.
  function convictCall(node, depth) {
    if (!node || depth > MAX_DEPTH) return null;
    node = unwrap(node);
    if (ts.isCallExpression(node)) {
      return node.arguments.length >= 1 && packageObject(node.expression, depth + 1) === "convict"
        ? node
        : null;
    }
    if (!ts.isIdentifier(node) && !ts.isPropertyAccessExpression(node)) return null;
    const symbol = resolved(node);
    const declaration = symbol && symbol.valueDeclaration;
    return declaration && isConst(declaration) && ts.isIdentifier(declaration.name)
      ? convictCall(declaration.initializer, depth + 1)
      : null;
  }
  // Methods and members of node-config's config object, not settings.
  const NODE_CONFIG_MEMBERS = new Set(["get", "has", "util"]);
  function configSource(node, depth) {
    if (packageObject(node, depth) === "config") return { kind: "config", path: [] };
    const call = convictCall(node, depth);
    return call ? { kind: "convict", call, path: [] } : null;
  }
  function propertyName(name) {
    return name && (ts.isIdentifier(name) || ts.isStringLiteralLike(name)) ? name.text : null;
  }
  // The single assignment `this.NAME = value` among the statements of the
  // constructor of the class declaring a readonly field, else null.
  function constructorAssigned(field) {
    const name = propertyName(field.name);
    const owner = field.parent;
    if (name === null || !owner || !ts.isClassLike(owner)) return null;
    const constructors = owner.members.filter(
      (m) => ts.isConstructorDeclaration(m) && m.body,
    );
    if (constructors.length !== 1) return null;
    const found = [];
    for (const statement of constructors[0].body.statements) {
      if (!ts.isExpressionStatement(statement)) continue;
      const expression = statement.expression;
      if (
        ts.isBinaryExpression(expression) &&
        expression.operatorToken.kind === ts.SyntaxKind.EqualsToken &&
        ts.isPropertyAccessExpression(expression.left) &&
        expression.left.expression.kind === ts.SyntaxKind.ThisKeyword &&
        expression.left.name.text === name
      ) {
        found.push(expression.right);
      }
    }
    return found.length === 1 ? found[0] : null;
  }
  // -- @nestjs/config ---------------------------------------------------
  //
  // The package and exported name an imported name stands for, through the
  // repository's own re-exports; null otherwise.
  function importedName(name) {
    let symbol = checker.getSymbolAtLocation(name);
    for (let i = 0; symbol && i < MAX_DEPTH; i++) {
      for (const declaration of symbol.declarations || []) {
        if (ts.isImportSpecifier(declaration)) {
          const found = packageNamed(declaration.parent.parent.parent.moduleSpecifier);
          if (found !== null) {
            return { package: found, name: (declaration.propertyName || declaration.name).text };
          }
        }
      }
      if (!(symbol.flags & ts.SymbolFlags.Alias)) return null;
      try {
        symbol = checker.getImmediateAliasedSymbol(symbol);
      } catch (error) {
        return null;
      }
    }
    return null;
  }
  const NEST_CONFIG = "@nestjs/config";
  function isNestConfigClass(node) {
    node = unwrap(node);
    if (ts.isExpressionWithTypeArguments(node)) node = node.expression;
    if (!ts.isIdentifier(node)) return false;
    const found = importedName(node);
    return found !== null && found.package === NEST_CONFIG && found.name === "ConfigService";
  }
  // Whether an expression is an instance of @nestjs/config's ConfigService:
  // by the type the compiler gives it (the package installed), else by its
  // declared type or a const the Nest container's get(ConfigService) gives.
  function isNestConfigService(node, depth) {
    if (!node || depth > MAX_DEPTH) return false;
    node = unwrap(node);
    const type = checker.getTypeAtLocation(node);
    const symbol = type && (type.getSymbol() || type.aliasSymbol);
    if (
      symbol &&
      symbol.name === "ConfigService" &&
      (symbol.declarations || []).some((d) =>
        d.getSourceFile().fileName.includes(`/node_modules/${NEST_CONFIG}/`),
      )
    ) {
      return true;
    }
    if (!ts.isIdentifier(node) && !ts.isPropertyAccessExpression(node)) return false;
    const held = resolved(node);
    const declaration = held && held.valueDeclaration;
    if (!declaration) return false;
    if (
      declaration.type &&
      ts.isTypeReferenceNode(declaration.type) &&
      isNestConfigClass(declaration.type.typeName)
    ) {
      return true;
    }
    if (isConst(declaration) && ts.isIdentifier(declaration.name)) {
      let initializer = unwrap(declaration.initializer);
      if (ts.isAwaitExpression(initializer)) initializer = unwrap(initializer.expression);
      if (
        ts.isCallExpression(initializer) &&
        initializer.arguments.length === 1 &&
        ts.isPropertyAccessExpression(unwrap(initializer.expression)) &&
        unwrap(initializer.expression).name.text === "get" &&
        isNestConfigClass(initializer.arguments[0])
      ) {
        return true;
      }
      return isNestConfigService(declaration.initializer, depth + 1);
    }
    return false;
  }
  // {namespace: [object literal, ...]} of the repository's registerAs
  // calls: the object a factory returns (its body, or its one return).
  let nestNamespaces = null;
  function nestNamespace(name) {
    if (nestNamespaces === null) {
      nestNamespaces = new Map();
      const walk = (node) => {
        if (
          ts.isCallExpression(node) &&
          node.arguments.length === 2 &&
          ts.isIdentifier(unwrap(node.expression))
        ) {
          const found = importedName(unwrap(node.expression));
          const namespace = valueOf(node.arguments[0], 1);
          const factory = unwrap(node.arguments[1]);
          if (
            found !== null &&
            found.package === NEST_CONFIG &&
            found.name === "registerAs" &&
            namespace !== null &&
            !namespace.includes(PLACEHOLDER) &&
            (ts.isArrowFunction(factory) || ts.isFunctionExpression(factory))
          ) {
            let returned = null;
            if (!ts.isBlock(factory.body)) {
              returned = factory.body;
            } else {
              const returns = [];
              const find = (n) => {
                if (ts.isFunctionLike(n)) return;
                if (ts.isReturnStatement(n)) returns.push(n.expression);
                ts.forEachChild(n, find);
              };
              ts.forEachChild(factory.body, find);
              returned = returns.length === 1 ? returns[0] : null;
            }
            const literal = returned ? objectLiteral(returned, 0) : null;
            if (!nestNamespaces.has(namespace)) nestNamespaces.set(namespace, []);
            nestNamespaces.get(namespace).push(literal);
          }
        }
        ts.forEachChild(node, walk);
      };
      for (const source of program.getSourceFiles()) {
        if (!source.isDeclarationFile && !source.fileName.includes("/node_modules/")) walk(source);
      }
    }
    const found = nestNamespaces.get(name);
    return found && found.length === 1 ? found[0] : undefined;
  }
  // {variable, fallback, declared} of the setting ConfigService's key path
  // names: the property of the object registerAs gives its first part
  // (a literal, or an environment read and its fallback), else the
  // environment variable a single-part key names (with a text default the
  // call gives); null when not known.
  function nestSetting(parts, fallback) {
    const literal = nestNamespace(parts[0]);
    if (literal === undefined) {
      return parts.length === 1 ? { variable: parts[0], fallback, declared: null } : null;
    }
    let node = literal;
    const rest = parts.slice(1);
    for (let i = 0; i < rest.length; i++) {
      if (node === null || !ts.isObjectLiteralExpression(node)) return null;
      if (node.properties.some((p) => ts.isSpreadAssignment(p) || propertyName(p.name) === null)) {
        return null;
      }
      const found = node.properties.filter((p) => propertyName(p.name) === rest[i]);
      if (found.length !== 1) return null;
      const property = found[0];
      const value = ts.isPropertyAssignment(property)
        ? property.initializer
        : ts.isShorthandPropertyAssignment(property)
          ? property.name
          : null;
      if (value === null) return null;
      node = i === rest.length - 1 ? value : objectLiteral(value, 0);
    }
    if (node === null || ts.isObjectLiteralExpression(node) || parts.length < 2) return null;
    const declared = relative(literal.getSourceFile().fileName);
    const read = environmentOf(node, 1);
    if (read !== null) return { variable: read.env, fallback: read.fallback, declared };
    const text = valueOf(node, 1);
    return text === null ? null : { variable: null, fallback: text, declared };
  }
  // {kind, path, call} of a configuration read, else null.
  function configPath(node, depth) {
    if (!node || depth > MAX_DEPTH) return null;
    node = unwrap(node);
    if (ts.isCallExpression(node)) {
      const callee = unwrap(node.expression);
      if (!ts.isPropertyAccessExpression(callee)) return null;
      if (
        (callee.name.text === "get" || callee.name.text === "getOrThrow") &&
        node.arguments.length >= 1 &&
        node.arguments.length <= 2 &&
        isNestConfigService(callee.expression, depth + 1)
      ) {
        const key = valueOf(node.arguments[0], depth + 1);
        if (key === null || key === "" || key.includes(PLACEHOLDER)) return null;
        const second = node.arguments[1];
        const fallback =
          callee.name.text === "get" && second && !ts.isObjectLiteralExpression(unwrap(second))
            ? valueOf(second, depth + 1)
            : null;
        return { kind: "nest", path: key.split("."), fallback };
      }
      const source = configSource(callee.expression, depth + 1);
      if (source === null) return null;
      const method = callee.name.text;
      if (method === "get" && node.arguments.length === 1) {
        const key = valueOf(node.arguments[0], depth + 1);
        if (key === null || key === "" || key.includes(PLACEHOLDER)) return null;
        return { ...source, path: key.split(".") };
      }
      if (source.kind === "convict" && method === "getProperties" && node.arguments.length === 0) {
        return source;
      }
      return null;
    }
    if (
      ts.isPropertyAccessExpression(node) ||
      (ts.isElementAccessExpression(node) && ts.isStringLiteralLike(node.argumentExpression))
    ) {
      const name = ts.isPropertyAccessExpression(node)
        ? node.name.text
        : node.argumentExpression.text;
      const source = configSource(node.expression, depth + 1);
      if (source !== null) {
        // node-config's settings are properties of the config object;
        // a convict instance has only methods.
        return source.kind === "config" && !NODE_CONFIG_MEMBERS.has(name)
          ? { ...source, path: [name] }
          : null;
      }
      const base = configPath(node.expression, depth + 1);
      if (base !== null) return { ...base, path: [...base.path, name] };
      if (!ts.isPropertyAccessExpression(node)) return null;
    }
    if (!ts.isIdentifier(node) && !ts.isPropertyAccessExpression(node)) return null;
    const symbol = resolved(node);
    const declaration = symbol && symbol.valueDeclaration;
    if (!declaration) return null;
    if (isConst(declaration) && ts.isIdentifier(declaration.name)) {
      return configPath(declaration.initializer, depth + 1);
    }
    if (ts.isBindingElement(declaration)) {
      // const { a, b: c } = <read>
      const pattern = declaration.parent;
      const holder = pattern && pattern.parent;
      const key = propertyName(declaration.propertyName || declaration.name);
      if (
        key === null ||
        declaration.dotDotDotToken ||
        declaration.initializer ||
        !ts.isObjectBindingPattern(pattern) ||
        !holder ||
        !isConst(holder)
      ) {
        return null;
      }
      const base = configPath(holder.initializer, depth + 1);
      return base === null ? null : { ...base, path: [...base.path, key] };
    }
    if (
      ts.isPropertyDeclaration(declaration) &&
      (ts.getCombinedModifierFlags(declaration) & ts.ModifierFlags.Readonly) !== 0 &&
      (ts.getCombinedModifierFlags(declaration) & ts.ModifierFlags.Static) === 0
    ) {
      const value = declaration.initializer || constructorAssigned(declaration);
      return value ? configPath(value, depth + 1) : null;
    }
    return null;
  }
  // The schema entry convict's key path names: {variable, fallback} of a
  // setting (an object with a default), null for anything else. A schema
  // with spreads or computed keys is not read.
  function convictSetting(call, parts) {
    let node = objectLiteral(call.arguments[0], 0);
    const isSetting = (literal) =>
      literal.properties.some((p) => propertyName(p.name) === "default");
    for (const part of parts) {
      if (node === null || isSetting(node)) return null;
      if (node.properties.some((p) => !ts.isPropertyAssignment(p) || propertyName(p.name) === null)) {
        return null;
      }
      const found = node.properties.filter((p) => propertyName(p.name) === part);
      if (found.length !== 1) return null;
      node = objectLiteral(found[0].initializer, 0);
    }
    if (node === null || !isSetting(node)) return null;
    const value = (name) => {
      const property = node.properties.find((p) => propertyName(p.name) === name);
      return property && ts.isPropertyAssignment(property)
        ? valueOf(property.initializer, 1)
        : null;
    };
    return { variable: value("env"), fallback: value("default") };
  }
  // Whether the file declaring a convict instance changes its values
  // beyond the schema in a way known before it runs: load or loadFile of
  // anything but files named by a value chosen at runtime (`${env}.json`),
  // or set.
  const convictChanged = new Map();
  function convictOverridden(call) {
    if (convictChanged.has(call)) return convictChanged.get(call);
    let changed = false;
    const runtimeNamed = (argument) => {
      argument = unwrap(argument);
      if (ts.isArrayLiteralExpression(argument)) return argument.elements.every(runtimeNamed);
      const value = valueOf(argument, 1);
      if (value === null) return false;
      const name = value.split("/").pop();
      return name.includes(PLACEHOLDER);
    };
    const walk = (node) => {
      if (changed) return;
      if (ts.isCallExpression(node) && ts.isPropertyAccessExpression(node.expression)) {
        const method = node.expression.name.text;
        if (
          (method === "load" || method === "loadFile" || method === "set") &&
          convictCall(node.expression.expression, 1) === call &&
          (method === "set" || node.arguments.length !== 1 || !runtimeNamed(node.arguments[0]))
        ) {
          changed = true;
          return;
        }
      }
      ts.forEachChild(node, walk);
    };
    walk(call.getSourceFile());
    convictChanged.set(call, changed);
    return changed;
  }
  function emitConfig(node) {
    let found = null;
    try {
      found = configPath(node, 0);
      if (found !== null && found.path.length > 0) {
        if (found.kind === "config") {
          emit({
            file: out,
            start: offset(node.getStart(file)),
            end: offset(node.end),
            setting: found.path.join("."),
            package: "config",
          });
          return true;
        }
        if (found.kind === "nest") {
          const setting = nestSetting(found.path, found.fallback);
          if (setting === null || (setting.variable === null && setting.fallback === null)) {
            return false;
          }
          emit({
            file: out,
            start: offset(node.getStart(file)),
            end: offset(node.end),
            setting: found.path.join("."),
            package: NEST_CONFIG,
            variable: setting.variable,
            fallback: setting.fallback,
            declared: setting.declared,
          });
          return true;
        }
        const setting = convictOverridden(found.call)
          ? null
          : convictSetting(found.call, found.path);
        if (setting !== null && (setting.variable !== null || setting.fallback !== null)) {
          emit({
            file: out,
            start: offset(node.getStart(file)),
            end: offset(node.end),
            setting: found.path.join("."),
            package: "convict",
            variable: setting.variable,
            fallback: setting.fallback,
            declared: relative(found.call.getSourceFile().fileName),
          });
          return true;
        }
      }
    } catch (error) {
      failures += 1;
    }
    return false;
  }
  function emitEnvironment(node) {
    let found = null;
    try {
      found = environmentOf(node, 0);
    } catch (error) {
      failures += 1;
    }
    if (found !== null && environmentName(node) === null) {
      emit({
        file: out,
        start: offset(node.getStart(file)),
        end: offset(node.end),
        env: found.env,
        fallback: found.fallback,
      });
    }
  }
  function visit(node) {
    if (ts.isCallExpression(node) && node.arguments.length > 0) {
      // A configuration package's getter: config.get("a.b").
      const key = `${node.getStart(file)}:${node.end}`;
      if (!seen.has(key)) {
        seen.add(key);
        // A path helper of a const object or a const function: its
        // parameters read as unknown text, and only a value holding some
        // known text counts.
        let value = null;
        try {
          const target = called(node, true);
          value = target ? valueOf(target, 1) : null;
        } catch (error) {
          failures += 1;
        }
        bound.clear();
        if (value !== null && value.replaceAll(PLACEHOLDER, "") !== "") {
          emit({ file: out, start: offset(node.getStart(file)), end: offset(node.end), value });
        } else {
          emitConfig(node);
        }
      }
    }
    if (ts.isCallExpression(node) && node.arguments.length === 0) {
      // A getter: a function without parameters returning one value.
      const key = `${node.getStart(file)}:${node.end}`;
      if (!seen.has(key)) {
        seen.add(key);
        let value = null;
        try {
          const target = called(node);
          value = target ? valueOf(target, 1) : null;
        } catch (error) {
          failures += 1;
        }
        if (value !== null) {
          emit({ file: out, start: offset(node.getStart(file)), end: offset(node.end), value });
        } else if (!emitConfig(node)) {
          emitEnvironment(node);
        }
      }
    }
    if (
      (ts.isIdentifier(node) && isValue(node)) ||
      ts.isPropertyAccessExpression(node) ||
      ts.isElementAccessExpression(node)
    ) {
      const key = `${node.getStart(file)}:${node.end}`;
      if (!seen.has(key)) {
        seen.add(key);
        let value = null;
        try {
          value = named(node, 0);
        } catch (error) {
          // The checker gave up on this name (a stack overflow on a
          // bundled library, say): it has no value.
          failures += 1;
        }
        let choices = null;
        if (value === null) {
          try {
            choices = alternatives(node);
          } catch (error) {
            failures += 1;
          }
        }
        if (value !== null) {
          emit({ file: out, start: offset(node.getStart(file)), end: offset(node.end), value });
        } else if (choices !== null) {
          emit({
            file: out,
            start: offset(node.getStart(file)),
            end: offset(node.end),
            alternatives: choices,
          });
        } else if (!emitConfig(node)) {
          emitEnvironment(node);
        }
      }
      if (ts.isPropertyAccessExpression(node)) {
        emitAssigned(node);
        visit(node.expression);
        return;
      }
    }
    ts.forEachChild(node, visit);
  }
  // A member the compiler declares by an assignment in another file
  // (CommonJS `exports.name = ...`, `module.exports.name = ...`): the line
  // of that assignment, which an index may name only as a local.
  function emitAssigned(node) {
    let symbol;
    try {
      symbol = checker.getSymbolAtLocation(node.name);
      for (let i = 0; symbol && symbol.flags & ts.SymbolFlags.Alias && i < MAX_DEPTH; i++) {
        symbol = checker.getAliasedSymbol(symbol);
      }
    } catch (error) {
      failures += 1;
      return;
    }
    const declaration = symbol && symbol.valueDeclaration;
    if (!declaration) return;
    const assignment = ts.isBinaryExpression(declaration)
      ? declaration
      : ts.isPropertyAccessExpression(declaration) && ts.isBinaryExpression(declaration.parent)
        ? declaration.parent
        : null;
    if (
      !assignment ||
      assignment.operatorToken.kind !== ts.SyntaxKind.EqualsToken ||
      ts.getAssignmentDeclarationKind(assignment) !== ts.AssignmentDeclarationKind.ExportsProperty
    ) {
      return;
    }
    const source = assignment.getSourceFile();
    if (source === file) return;
    const at = source.getLineAndCharacterOfPosition(assignment.getStart(source));
    emit({
      file: out,
      start: offset(node.name.getStart(file)),
      end: offset(node.name.end),
      assigned: { file: relative(source.fileName), line: at.line + 1 },
    });
  }
  function isValue(node) {
    const parent = node.parent;
    if (!parent) return false;
    if (ts.isPropertyAccessExpression(parent) && parent.name === node) return false;
    if ((ts.isImportSpecifier(parent) || ts.isExportSpecifier(parent)) && parent.propertyName === node) {
      return false;
    }
    if (
      (ts.isVariableDeclaration(parent) ||
        ts.isParameter(parent) ||
        ts.isFunctionDeclaration(parent) ||
        ts.isClassDeclaration(parent) ||
        ts.isPropertyAssignment(parent) ||
        ts.isPropertyDeclaration(parent) ||
        ts.isMethodDeclaration(parent) ||
        ts.isEnumMember(parent) ||
        ts.isBindingElement(parent) ||
        ts.isImportSpecifier(parent) ||
        ts.isExportSpecifier(parent) ||
        ts.isImportClause(parent) ||
        ts.isNamespaceImport(parent)) &&
      parent.name === node
    ) {
      return false;
    }
    return !ts.isTypeNode(parent) && !ts.isTypeReferenceNode(parent);
  }
  visit(file);
  declaredTypes(program, checker, file, offset, out);
  if (failures > 0) emit({ file: out, failures });
}

// Types that only wrap the type a value carries: Promise<T>, T[] and the
// like give T. Wrappers are read from the type's written form, the same
// whether or not the checker has the library declaring them.
// Array methods whose callback's first parameter is an element.
const ARRAY_CALLBACKS = new Set([
  "map",
  "flatMap",
  "forEach",
  "filter",
  "find",
  "some",
  "every",
]);

// Builtin types that keep the members of the type they are given.
const MEMBER_KEEPING = new Set(["Partial", "Required", "Readonly"]);
const WRAPPERS = new Set([
  "Promise",
  "PromiseLike",
  "Observable",
  "Array",
  "ReadonlyArray",
  "Readonly",
  "Partial",
  "Required",
]);

// For each property of an object literal in the repository that a
// class, interface or type alias of the repository takes as a member (its
// type is inferred from the literal, as schema libraries infer types from
// schema objects), the type the literal-members index pass names the
// property under, as {file, name, line, column}: the first such type of
// the property's own module, else the first by file and position.
const LITERAL_OWNERS = new WeakMap();
function literalOwners(program, checker) {
  let owners = LITERAL_OWNERS.get(program);
  if (owners) return owners;
  owners = new Map();
  LITERAL_OWNERS.set(program, owners);
  const inRepository = (name) => {
    const where = relative(name);
    return !where.startsWith("..") && !where.split("/").includes("node_modules");
  };
  const files = program
    .getSourceFiles()
    .filter((f) => !f.isDeclarationFile && inRepository(f.fileName))
    .sort((a, b) => (relative(a.fileName) < relative(b.fileName) ? -1 : 1));
  for (const source of files) {
    const bytes = byteOffsets(source.text, source.fileName);
    const visit = (node) => {
      if (
        (ts.isClassDeclaration(node) ||
          ts.isInterfaceDeclaration(node) ||
          ts.isTypeAliasDeclaration(node)) &&
        node.name
      ) {
        let properties = [];
        try {
          const symbol = checker.getSymbolAtLocation(node.name);
          properties = symbol
            ? checker.getPropertiesOfType(checker.getDeclaredTypeOfSymbol(symbol))
            : [];
        } catch (error) {
          properties = [];
        }
        let owner = null;
        for (const property of properties) {
          const declarations = property.declarations || [];
          if (declarations.length !== 1) continue;
          const declaration = declarations[0];
          if (
            !(
              ts.isPropertyAssignment(declaration) ||
              ts.isShorthandPropertyAssignment(declaration)
            ) ||
            !ts.isObjectLiteralExpression(declaration.parent) ||
            (owners.has(declaration) &&
              (owners.get(declaration).file === relative(declaration.getSourceFile().fileName) ||
                relative(source.fileName) !== relative(declaration.getSourceFile().fileName))) ||
            !inRepository(declaration.getSourceFile().fileName)
          ) {
            continue;
          }
          if (owner === null) {
            const start = node.name.getStart(source);
            const at = source.getLineAndCharacterOfPosition(start);
            const lineStart = source.getPositionOfLineAndCharacter(at.line, 0);
            owner = {
              file: relative(source.fileName),
              name: node.name.text,
              line: at.line + 1,
              column: bytes(start) - bytes(lineStart),
            };
          }
          owners.set(declaration, owner);
        }
      }
      ts.forEachChild(node, visit);
    };
    visit(source);
  }
  return owners;
}

function declaredTypes(program, checker, file, offset, out) {
  // For each parameter type and return type written on a decorated method
  // (a NestJS handler, say), the declarations in the repository of the
  // named types it carries: {file, start, end, types: [{file, name, line,
  // column}], unresolved}, line 1-based and column in UTF-8 bytes of the
  // name; unresolved counts the written names the compiler resolves to no
  // declaration at all.
  let unresolved = 0;
  // The repository's declarations of the class, interface, alias or enum a
  // written type name names, as {file, name, line, column}; and whether the
  // compiler resolves it to any declaration at all.
  function writtenDeclarations(typeName) {
    let symbol = checker.getSymbolAtLocation(typeName);
    if (symbol && symbol.flags & ts.SymbolFlags.Alias) {
      try {
        symbol = checker.getAliasedSymbol(symbol);
      } catch (error) {
        symbol = undefined;
      }
    }
    const declarations = ((symbol && symbol.declarations) || []).filter(
      (d) =>
        (ts.isClassDeclaration(d) ||
          ts.isInterfaceDeclaration(d) ||
          ts.isTypeAliasDeclaration(d) ||
          ts.isEnumDeclaration(d)) &&
        d.name,
    );
    const local = declarations
      .filter((d) => {
        const where = relative(d.getSourceFile().fileName);
        return !where.startsWith("..") && !where.split("/").includes("node_modules");
      })
      .map((d) => {
        const source = d.getSourceFile();
        const at = source.getLineAndCharacterOfPosition(d.name.getStart(source));
        const lineStart = source.getPositionOfLineAndCharacter(at.line, 0);
        const bytes = byteOffsets(source.text, source.fileName);
        return {
          file: relative(source.fileName),
          name: d.name.text,
          line: at.line + 1,
          column: bytes(d.name.getStart(source)) - bytes(lineStart),
        };
      })
      .map((entry, index) =>
        // Kept out of the facts written: what ownerOf needs to see.
        Object.defineProperty(entry, "declaration", { value: declarations[index] }),
      );
    return { local, resolved: declarations.length > 0 };
  }
  // Whether a type alias stands for its type parameter at ``position``
  // itself: its body is that parameter, alone or as a member of a union or
  // intersection (``type Reply<T> = T``, ``type Maybe<T> = T | null``).
  function aliasStandsFor(declaration, position) {
    if (!declaration || !ts.isTypeAliasDeclaration(declaration)) return false;
    const parameter = (declaration.typeParameters || [])[position];
    if (!parameter) return false;
    const target = checker.getSymbolAtLocation(parameter.name);
    const stands = (node, depth) => {
      if (!node || depth > MAX_DEPTH) return false;
      if (ts.isParenthesizedTypeNode(node)) return stands(node.type, depth + 1);
      if (ts.isUnionTypeNode(node) || ts.isIntersectionTypeNode(node)) {
        return node.types.some((t) => stands(t, depth + 1));
      }
      return (
        ts.isTypeReferenceNode(node) &&
        !node.typeArguments &&
        ts.isIdentifier(node.typeName) &&
        target !== undefined &&
        checker.getSymbolAtLocation(node.typeName) === target
      );
    };
    return stands(declaration.type, 0);
  }
  // The type argument of the repository's generic type that a written type
  // sits in, as {file, name, line, at: position}, for the type arguments of
  // a reference naming one declaration of the repository; else the owner
  // around it (``Promise<Page<T>>``: Page's).
  // A type alias that stands for the parameter itself adds no place: the
  // argument stands where the alias is written.
  function ownerOf(local, position, owner) {
    if (local.length !== 1) return owner;
    if (aliasStandsFor(local[0].declaration, position)) return owner;
    const { file, name, line } = local[0];
    return { file, name, line, at: position };
  }
  // The repository's declarations of the named types a written type
  // carries, each with the generic type and position it is a type argument
  // of (`of`) when there is one.
  function named(node, depth, found, owner, inner = []) {
    if (!node || depth > MAX_DEPTH) return;
    if (ts.isParenthesizedTypeNode(node) || ts.isTypeOperatorNode(node)) {
      named(node.type, depth + 1, found, owner, inner);
    } else if (ts.isArrayTypeNode(node)) {
      named(node.elementType, depth + 1, found, owner, inner);
    } else if (ts.isUnionTypeNode(node) || ts.isIntersectionTypeNode(node)) {
      node.types.forEach((t) => named(t, depth + 1, found, owner, inner));
    } else if (ts.isTypeLiteralNode(node)) {
      // An inline object type carries the types of its members, each under
      // the member's name (``inner``) when it has a plain one.
      node.members.forEach((m) => {
        if (!m.type) return;
        const key =
          m.name && (ts.isIdentifier(m.name) || ts.isStringLiteral(m.name)) ? m.name.text : null;
        named(m.type, depth + 1, found, undefined, key === null ? inner : [...inner, key]);
      });
    } else if (ts.isTypeReferenceNode(node)) {
      const written = ts.isIdentifier(node.typeName)
        ? node.typeName.text
        : node.typeName.right.text;
      const { local, resolved } = writtenDeclarations(node.typeName);
      for (const entry of local) {
        found.push({
          ...entry,
          ...(owner ? { of: owner } : {}),
          ...(inner.length > 0 ? { inner } : {}),
        });
      }
      if (local.length === 0 && !resolved && !WRAPPERS.has(written)) {
        // Neither the repository's nor a library's: a name the compiler
        // cannot resolve (a workspace package that is not installed, say).
        unresolved += 1;
      }
      // Type arguments are carried too: Promise<T>, Page<T>, Map<K, V>.
      (node.typeArguments || []).forEach((t, position) =>
        named(t, depth + 1, found, ownerOf(local, position, owner), inner),
      );
    }
  }
  // The type parameter of a function, method, arrow function, class,
  // interface or type alias that a written type name stands for, or null.
  function typeParameterOf(name) {
    const symbol = checker.getSymbolAtLocation(name);
    const declaration = ((symbol && symbol.declarations) || []).find((d) =>
      ts.isTypeParameterDeclaration(d),
    );
    if (!declaration || !declaration.parent) return null;
    const holder = declaration.parent;
    const held =
      ts.isFunctionDeclaration(holder) ||
      ts.isMethodDeclaration(holder) ||
      ts.isArrowFunction(holder) ||
      ts.isFunctionExpression(holder) ||
      ts.isClassDeclaration(holder) ||
      ts.isClassExpression(holder) ||
      ts.isInterfaceDeclaration(holder) ||
      ts.isTypeAliasDeclaration(holder);
    return held && holder.typeParameters ? declaration : null;
  }
  // The type parameters of a function or class that a written type is,
  // or is written with: its type arguments, array elements, union and
  // intersection members (`Page<T>`, `T[]`, `T | null`), as
  // {node, parameter}.
  function heldParameters(node, depth, found, owner) {
    if (!node || depth > MAX_DEPTH) return;
    if (ts.isTypeReferenceNode(node)) {
      const parameter = node.typeArguments ? null : typeParameterOf(node.typeName);
      if (parameter) {
        found.push({ node, parameter, owner });
        return;
      }
      const { local } = node.typeArguments
        ? writtenDeclarations(node.typeName)
        : { local: [] };
      (node.typeArguments || []).forEach((t, position) =>
        heldParameters(t, depth + 1, found, ownerOf(local, position, owner)),
      );
    } else if (ts.isArrayTypeNode(node)) {
      heldParameters(node.elementType, depth + 1, found, owner);
    } else if (ts.isUnionTypeNode(node) || ts.isIntersectionTypeNode(node)) {
      node.types.forEach((t) => heldParameters(t, depth + 1, found, owner));
    } else if (ts.isParenthesizedTypeNode(node)) {
      heldParameters(node.type, depth + 1, found, owner);
    }
  }
  // The types of the repository an object type no declaration of the
  // repository names (one inferred from a schema object, or a spread of
  // one) takes its members from: the owners (literalOwners) of the
  // object literal properties that declare them.
  function shapeDeclared(type, found) {
    if (!type || !(type.flags & ts.TypeFlags.Object)) return false;
    let properties = [];
    try {
      properties = checker.getPropertiesOfType(type);
    } catch (error) {
      return false;
    }
    const owners = literalOwners(program, checker);
    const seen = new Set();
    for (const property of properties) {
      const declarations = property.declarations || [];
      if (declarations.length !== 1) continue;
      const owner = owners.get(declarations[0]);
      if (!owner || seen.has(owner)) continue;
      seen.add(owner);
      found.push({ ...owner });
    }
    return seen.size > 0;
  }
  // The repository's declarations a checker type names: each member of a
  // union, else its own declaration, else those of its type arguments
  // (an array's elements, a Promise's value), else the types its members
  // are taken from (shapeDeclared).
  function typeDeclared(type, depth, found) {
    if (!type || depth > MAX_DEPTH) return;
    if (type.isUnion() || type.isIntersection()) {
      type.types.forEach((t) => typeDeclared(t, depth + 1, found));
      return;
    }
    if (declared(type.aliasSymbol || type.getSymbol(), found)) return;
    if (type.flags & ts.TypeFlags.Object && type.objectFlags & ts.ObjectFlags.Reference) {
      checker.getTypeArguments(type).forEach((a) => typeDeclared(a, depth + 1, found));
      return;
    }
    shapeDeclared(type, found);
  }
  // What a class gives the type parameters of the generic class it
  // extends, as the checker instantiates them (defaults filled in):
  // {class: {file, start, end}, args: [{types: [declarations]} or
  // {parameter: index of the class's own type parameter}, ...]}, or null.
  function classBase(node) {
    const clause = (node.heritageClauses || []).find(
      (c) => c.token === ts.SyntaxKind.ExtendsKeyword,
    );
    const written = clause && clause.types[0];
    if (!written) return null;
    const base = checker.getTypeAtLocation(written);
    const target = base && (base.target || base);
    const declaration = ((target && target.symbol && target.symbol.declarations) || []).find(
      (d) => ts.isClassDeclaration(d) || ts.isClassExpression(d),
    );
    if (!declaration || !declaration.typeParameters) return null;
    const source = declaration.getSourceFile();
    const where = relative(source.fileName);
    if (where.startsWith("..") || where.split("/").includes("node_modules")) return null;
    if (!(base.objectFlags & ts.ObjectFlags.Reference)) return null;
    const own = (node.typeParameters || []).map((p) => checker.getSymbolAtLocation(p.name));
    const bytes = byteOffsets(source.text, source.fileName);
    return {
      class: { file: where, start: bytes(declaration.getStart(source)), end: bytes(declaration.end) },
      args: checker
        .getTypeArguments(base)
        .slice(0, declaration.typeParameters.length)
        .map((argument) => {
          if (argument.flags & ts.TypeFlags.TypeParameter) {
            const index = own.indexOf(argument.symbol);
            return index >= 0 ? { parameter: index } : { types: [] };
          }
          const found = [];
          try {
            typeDeclared(argument, 0, found);
          } catch (error) {
            // Read as naming nothing.
          }
          return { types: found };
        }),
    };
  }
  // The repository's declarations of a symbol's class, interface, type
  // alias or enum, as named() records them.
  function declared(symbol, found) {
    if (symbol && symbol.flags & ts.SymbolFlags.Alias) {
      try {
        symbol = checker.getAliasedSymbol(symbol);
      } catch (error) {
        return false;
      }
    }
    const local = ((symbol && symbol.declarations) || []).filter((d) => {
      if (
        !(
          ts.isClassDeclaration(d) ||
          ts.isInterfaceDeclaration(d) ||
          ts.isTypeAliasDeclaration(d) ||
          ts.isEnumDeclaration(d)
        ) ||
        !d.name
      ) {
        return false;
      }
      const where = relative(d.getSourceFile().fileName);
      return !where.startsWith("..") && !where.split("/").includes("node_modules");
    });
    for (const d of local) {
      const source = d.getSourceFile();
      const at = source.getLineAndCharacterOfPosition(d.name.getStart(source));
      const lineStart = source.getPositionOfLineAndCharacter(at.line, 0);
      const bytes = byteOffsets(source.text, source.fileName);
      found.push({
        file: relative(source.fileName),
        name: d.name.text,
        line: at.line + 1,
        column: bytes(d.name.getStart(source)) - bytes(lineStart),
      });
    }
    return local.length > 0;
  }
  // The types a value carries: the type written where its name or member
  // is declared, else the checker's type of it (a class instance, a value
  // inferred from a call); object and array literals carry the types of
  // their members and elements, `x as T` carries T.
  function carried(expression, depth, found) {
    let node = expression;
    if (!node || depth > MAX_DEPTH) return;
    while (ts.isParenthesizedExpression(node) || ts.isNonNullExpression(node)) {
      node = node.expression;
    }
    if (ts.isAsExpression(node) || ts.isSatisfiesExpression(node)) {
      named(node.type, depth + 1, found);
      return;
    }
    if (ts.isObjectLiteralExpression(node)) {
      for (const p of node.properties) {
        if (ts.isPropertyAssignment(p)) carried(p.initializer, depth + 1, found);
        else if (ts.isShorthandPropertyAssignment(p)) carried(p.name, depth + 1, found);
        else if (ts.isSpreadAssignment(p)) carried(p.expression, depth + 1, found);
      }
      return;
    }
    if (ts.isArrayLiteralExpression(node)) {
      node.elements.forEach((e) => carried(e, depth + 1, found));
      return;
    }
    if (ts.isElementAccessExpression(node)) {
      // rs[0] carries what rs's elements carry.
      carried(node.expression, depth + 1, found);
      return;
    }
    if (ts.isIdentifier(node)) {
      // r in rs.map((r) => ...): an array method's callback parameter
      // carries what rs carries (whose written type may be one the checker
      // cannot type).
      const symbol = checker.getSymbolAtLocation(node);
      const parameter = symbol && symbol.valueDeclaration;
      if (
        parameter &&
        ts.isParameter(parameter) &&
        !parameter.type &&
        parameter.parent.parameters[0] === parameter &&
        (ts.isArrowFunction(parameter.parent) ||
          ts.isFunctionExpression(parameter.parent)) &&
        ts.isCallExpression(parameter.parent.parent) &&
        parameter.parent.parent.arguments[0] === parameter.parent &&
        ts.isPropertyAccessExpression(parameter.parent.parent.expression) &&
        ARRAY_CALLBACKS.has(parameter.parent.parent.expression.name.text)
      ) {
        carried(parameter.parent.parent.expression.expression, depth + 1, found);
        return;
      }
    }
    if (ts.isIdentifier(node) || ts.isPropertyAccessExpression(node)) {
      const parent = node.parent;
      const symbol =
        parent && ts.isShorthandPropertyAssignment(parent) && parent.name === node
          ? checker.getShorthandAssignmentValueSymbol(parent)
          : checker.getSymbolAtLocation(node);
      const declaration = symbol && symbol.valueDeclaration;
      if (declaration && declaration.type) {
        const kind = declaration.type.kind;
        if (kind === ts.SyntaxKind.AnyKeyword || kind === ts.SyntaxKind.UnknownKeyword) {
          // Written as any: what it carries is not known.
          unresolved += 1;
          return;
        }
        named(declaration.type, depth + 1, found);
        return;
      }
    }
    if (ts.isNewExpression(node)) {
      declared(checker.getSymbolAtLocation(node.expression), found);
      return;
    }
    const type = checker.getTypeAtLocation(node);
    if (type.flags & (ts.TypeFlags.Any | ts.TypeFlags.Unknown)) {
      // The checker cannot type it (any, or a name it cannot resolve).
      unresolved += 1;
      return;
    }
    (type.isUnion() ? type.types : [type]).forEach((t) => {
      if (declared(t.aliasSymbol || t.getSymbol(), found)) return;
      if (t.flags & ts.TypeFlags.Object && t.objectFlags & ts.ObjectFlags.Reference) {
        checker.getTypeArguments(t).forEach((a) => {
          if (!declared(a.aliasSymbol || a.getSymbol(), found)) shapeDeclared(a, found);
        });
        return;
      }
      shapeDeclared(t, found);
    });
  }
  // What a call sends: the data of `.emit(pattern, data)` and
  // `.send(pattern, data)` (a NestJS ClientProxy's), and what
  // `JSON.stringify(value)` serializes (a kafkajs message's value), and the
  // body a router library's reply object sends (SENT_METHODS,
  // SENT_PROPERTIES). Which calls are a broker's, or a handler's reply
  // object's, is told where the sites are read (messaging.py,
  // script_replies.py).
  function sent(node) {
    if (
      ts.isBinaryExpression(node) &&
      node.operatorToken.kind === ts.SyntaxKind.EqualsToken &&
      ts.isPropertyAccessExpression(node.left) &&
      SENT_PROPERTIES.has(node.left.name.text)
    ) {
      return node.right;
    }
    if (!ts.isCallExpression(node) || !ts.isPropertyAccessExpression(node.expression)) {
      return undefined;
    }
    const name = node.expression.name.text;
    if ((name === "emit" || name === "send") && node.arguments.length >= 2) {
      return node.arguments[1];
    }
    if (SENT_METHODS.has(name) && node.arguments.length >= 1) {
      // A reply object's method sending its first argument: res.json(body).
      return node.arguments[0];
    }
    const owner = node.expression.expression;
    if (
      name === "stringify" &&
      ts.isIdentifier(owner) &&
      owner.text === "JSON" &&
      node.arguments.length >= 1
    ) {
      return node.arguments[0];
    }
    return undefined;
  }
  // The object literal an expression's value is written as, where no
  // type is written for it: the literal itself, the initializer of a
  // variable declared without a type, or what a function of the
  // repository declared without a return type returns (each return
  // statement's value, the first that is such a literal); else null.
  function literalSource(node, depth, seen) {
    return writtenLiteral(node, depth, seen) || typedLiteral(node);
  }
  // The object literal of the repository the compiler types an
  // expression (or the elements of the array it is) as, where that type
  // is the literal's own anonymous type: what `rows.map((r) => ({...}))`
  // gives, or a function's inferred return.
  function typedLiteral(node) {
    if (!node) return null;
    let type;
    try {
      type = checker.getTypeAtLocation(node);
    } catch (error) {
      return null;
    }
    if (type && checker.isArrayType && checker.isArrayType(type)) {
      type = checker.getTypeArguments(type)[0];
    }
    const symbol = type && type.getSymbol();
    if (!symbol || !(symbol.flags & ts.SymbolFlags.ObjectLiteral)) return null;
    const declaration = (symbol.declarations || [])[0];
    if (!declaration || !ts.isObjectLiteralExpression(declaration)) return null;
    const where = relative(declaration.getSourceFile().fileName);
    if (where.startsWith("..") || where.split("/").includes("node_modules")) return null;
    return declaration;
  }
  function writtenLiteral(node, depth, seen) {
    if (!node || depth > 4) return null;
    while (
      ts.isParenthesizedExpression(node) ||
      ts.isAwaitExpression(node) ||
      ts.isNonNullExpression(node)
    ) {
      node = node.expression;
    }
    if (ts.isObjectLiteralExpression(node)) return node;
    if (ts.isIdentifier(node)) {
      let symbol = checker.getSymbolAtLocation(node);
      if (symbol && symbol.flags & ts.SymbolFlags.Alias) symbol = checker.getAliasedSymbol(symbol);
      const declaration = symbol && symbol.valueDeclaration;
      if (
        declaration &&
        ts.isVariableDeclaration(declaration) &&
        !declaration.type &&
        declaration.initializer &&
        !seen.has(declaration)
      ) {
        seen.add(declaration);
        return literalSource(declaration.initializer, depth + 1, seen);
      }
      return null;
    }
    if (ts.isCallExpression(node)) {
      let symbol = checker.getSymbolAtLocation(node.expression);
      if (symbol && symbol.flags & ts.SymbolFlags.Alias) symbol = checker.getAliasedSymbol(symbol);
      let declaration = symbol && symbol.valueDeclaration;
      if (
        declaration &&
        ts.isVariableDeclaration(declaration) &&
        declaration.initializer &&
        (ts.isArrowFunction(declaration.initializer) ||
          ts.isFunctionExpression(declaration.initializer))
      ) {
        declaration = declaration.initializer;
      }
      if (
        !declaration ||
        !(
          ts.isFunctionDeclaration(declaration) ||
          ts.isMethodDeclaration(declaration) ||
          ts.isArrowFunction(declaration) ||
          ts.isFunctionExpression(declaration)
        ) ||
        declaration.type ||
        !declaration.body ||
        seen.has(declaration)
      ) {
        return null;
      }
      const where = relative(declaration.getSourceFile().fileName);
      if (where.startsWith("..") || where.split("/").includes("node_modules")) return null;
      seen.add(declaration);
      if (!ts.isBlock(declaration.body)) return literalSource(declaration.body, depth + 1, seen);
      let found = null;
      const visit = (child) => {
        if (found) return;
        if (ts.isFunctionLike(child)) return;
        if (ts.isReturnStatement(child) && child.expression) {
          found = literalSource(child.expression, depth + 1, seen);
          return;
        }
        ts.forEachChild(child, visit);
      };
      ts.forEachChild(declaration.body, visit);
      return found;
    }
    return null;
  }
  // The fields code reads off the value of a call the compiler types as
  // any (an untyped reply): the member paths read off the variable it
  // initializes (`const res = await f(); res.data.id`), the names it is
  // destructured into, or a member read off the call itself; an array
  // method's callback parameter reads the elements under the same path.
  // A shape as shapeOf gives it, at the call, each key at its first read;
  // null when nothing is read.
  function replyReads(call) {
    let outer = call;
    while (
      outer.parent &&
      (ts.isAwaitExpression(outer.parent) || ts.isParenthesizedExpression(outer.parent))
    ) {
      outer = outer.parent;
    }
    const type = checker.getTypeAtLocation(outer);
    if (!type || !(type.flags & ts.TypeFlags.Any)) return null;
    const source = call.getSourceFile();
    const bytes = byteOffsets(source.text, source.fileName);
    const place = (n) => {
      const start = n.getStart(source);
      const at = source.getLineAndCharacterOfPosition(start);
      return {
        line: at.line + 1,
        column: bytes(start) - bytes(source.getPositionOfLineAndCharacter(at.line, 0)),
      };
    };
    const root = { keys: new Map() };
    const add = (holder, name, at) => {
      if (!holder.keys.has(name)) holder.keys.set(name, { name, at, keys: new Map() });
      return holder.keys.get(name);
    };
    // Reads of the expression `node` under `holder`, up its member chain.
    const chain = (node, holder, depth) => {
      if (depth > 6) return;
      let current = node;
      let target = holder;
      for (;;) {
        const parent = current.parent;
        if (!parent) return;
        if (ts.isNonNullExpression(parent) || ts.isParenthesizedExpression(parent)) {
          current = parent;
          continue;
        }
        let name = null;
        let nameNode = null;
        if (ts.isPropertyAccessExpression(parent) && parent.expression === current) {
          name = parent.name.text;
          nameNode = parent.name;
        } else if (
          ts.isElementAccessExpression(parent) &&
          parent.expression === current &&
          ts.isStringLiteral(parent.argumentExpression)
        ) {
          name = parent.argumentExpression.text;
          nameNode = parent.argumentExpression;
        } else if (ts.isElementAccessExpression(parent) && parent.expression === current) {
          // rs[0]: an element, read under the same path.
          current = parent;
          continue;
        }
        if (name === null) {
          if (ts.isVariableDeclaration(parent) && parent.initializer === current) {
            bound(parent.name, target, depth + 1);
          }
          return;
        }
        if (ts.isCallExpression(parent.parent) && parent.parent.expression === parent) {
          // A method called on it, not a field: an array method's callback
          // reads the elements.
          const callback = parent.parent.arguments[0];
          if (
            ARRAY_CALLBACKS.has(name) &&
            callback &&
            (ts.isArrowFunction(callback) || ts.isFunctionExpression(callback)) &&
            callback.parameters.length > 0
          ) {
            bound(callback.parameters[0].name, target, depth + 1);
          }
          return;
        }
        target = add(target, name, place(nameNode));
        current = parent;
      }
    };
    // Reads of what a name (or a destructuring pattern) is bound to.
    const bound = (name, holder, depth) => {
      if (depth > 6) return;
      if (ts.isIdentifier(name)) {
        const symbol = checker.getSymbolAtLocation(name);
        if (!symbol) return;
        let scope = name.parent;
        while (scope && !ts.isFunctionLike(scope) && !ts.isSourceFile(scope)) scope = scope.parent;
        if (!scope) return;
        const visitName = (n) => {
          if (ts.isIdentifier(n) && n !== name && n.text === name.text) {
            if (checker.getSymbolAtLocation(n) === symbol) chain(n, holder, depth);
          }
          ts.forEachChild(n, visitName);
        };
        visitName(scope);
        return;
      }
      if (ts.isObjectBindingPattern(name)) {
        for (const element of name.elements) {
          if (element.dotDotDotToken) continue;
          const key = element.propertyName || element.name;
          if (!(ts.isIdentifier(key) || ts.isStringLiteral(key))) continue;
          bound(element.name, add(holder, key.text, place(key)), depth + 1);
        }
        return;
      }
      if (ts.isArrayBindingPattern(name)) {
        for (const element of name.elements) {
          if (ts.isBindingElement(element) && !element.dotDotDotToken) {
            bound(element.name, holder, depth + 1);
          }
        }
      }
    };
    chain(outer, root, 0);
    if (root.keys.size === 0) return null;
    const file = relative(source.fileName);
    const shaped = (holder, at) => ({
      file,
      ...at,
      keys: [...holder.keys.values()].map((k) =>
        k.keys.size > 0
          ? { name: k.name, ...k.at, shape: shaped(k, k.at) }
          : { name: k.name, ...k.at, types: [] }
      ),
      spreads: [],
    });
    const shape = shaped(root, place(outer));
    // Where the called function is declared (its name), for a call of a
    // function that returns a request.
    try {
      let symbol = checker.getSymbolAtLocation(
        ts.isPropertyAccessExpression(call.expression) ? call.expression.name : call.expression
      );
      if (symbol && symbol.flags & ts.SymbolFlags.Alias) symbol = checker.getAliasedSymbol(symbol);
      const declaration = symbol && symbol.valueDeclaration;
      const nameNode = declaration && declaration.name;
      if (nameNode && ts.isIdentifier(nameNode)) {
        const home = nameNode.getSourceFile();
        const where = relative(home.fileName);
        if (!where.startsWith("..") && !where.split("/").includes("node_modules")) {
          const homeBytes = byteOffsets(home.text, home.fileName);
          const start = nameNode.getStart(home);
          const at = home.getLineAndCharacterOfPosition(start);
          shape.callee = {
            file: where,
            line: at.line + 1,
            column: homeBytes(start) - homeBytes(home.getPositionOfLineAndCharacter(at.line, 0)),
          };
        }
      }
    } catch (error) {
      // the callee is not known
    }
    return shape;
  }
  // An object literal's shape: {file, line, column, keys: [{name, line,
  // column, shape | types}], spreads: [declarations]}, lines 1-based and
  // columns in UTF-8 bytes. A key whose value is itself such a literal has
  // its shape; any other key the types its value carries; a spread the
  // types of what it spreads (their members travel beside the keys).
  function shapeOf(literal, depth, seen) {
    if (depth > 4 || seen.has(literal)) return null;
    seen.add(literal);
    const source = literal.getSourceFile();
    const bytes = byteOffsets(source.text, source.fileName);
    const place = (n) => {
      const start = n.getStart(source);
      const at = source.getLineAndCharacterOfPosition(start);
      return {
        line: at.line + 1,
        column: bytes(start) - bytes(source.getPositionOfLineAndCharacter(at.line, 0)),
      };
    };
    const keys = [];
    const spreads = [];
    for (const property of literal.properties) {
      if (ts.isSpreadAssignment(property)) {
        try {
          carried(property.expression, 0, spreads);
        } catch (error) {
          // not resolved: nothing spread is known
        }
        continue;
      }
      if (
        !(ts.isPropertyAssignment(property) || ts.isShorthandPropertyAssignment(property)) ||
        !(ts.isIdentifier(property.name) || ts.isStringLiteral(property.name))
      ) {
        continue;
      }
      const valueNode = ts.isPropertyAssignment(property) ? property.initializer : property.name;
      const entry = { name: property.name.text, ...place(property.name) };
      const inner = literalSource(valueNode, depth + 1, new Set());
      const shape = inner ? shapeOf(inner, depth + 1, seen) : null;
      if (shape) {
        entry.shape = shape;
      } else {
        const types = [];
        try {
          carried(valueNode, 0, types);
        } catch (error) {
          // not resolved: the key carries nothing known
        }
        entry.types = types;
      }
      keys.push(entry);
    }
    return { file: relative(source.fileName), ...place(literal), keys, spreads };
  }
  // A request body read through a member path of RECEIVED (`req.body`,
  // `c.req.valid("json")`): the expression typed for it, the read itself
  // or, where the code says what it is, the cast around it (`req.body as
  // T`) or the variable declared with a written type it initializes
  // (`const b: T = req.body`); else undefined.
  function received(node) {
    if (RECEIVED.length === 0) return undefined;
    const members = (expression) => {
      const path = [];
      while (ts.isPropertyAccessExpression(expression)) {
        path.unshift(expression.name.text);
        expression = expression.expression;
      }
      return ts.isIdentifier(expression) ? path : null;
    };
    const same = (a, b) => a.length === b.length && a.every((m, i) => m === b[i]);
    const matched = RECEIVED.some(([path, argument]) => {
      if (argument === null) {
        if (!ts.isPropertyAccessExpression(node)) return false;
        if (ts.isCallExpression(node.parent) && node.parent.expression === node) return false;
        const found = members(node);
        return found !== null && same(found, path);
      }
      if (!ts.isCallExpression(node) || node.arguments.length !== 1) return false;
      const given = node.arguments[0];
      const found = members(node.expression);
      return (
        found !== null &&
        same(found, path) &&
        ts.isStringLiteralLike(given) &&
        given.text === argument
      );
    });
    if (!matched) return undefined;
    let typed = node;
    while (
      typed.parent &&
      (ts.isAsExpression(typed.parent) ||
        ts.isSatisfiesExpression(typed.parent) ||
        ts.isParenthesizedExpression(typed.parent) ||
        ts.isNonNullExpression(typed.parent) ||
        ts.isAwaitExpression(typed.parent))
    ) {
      typed = typed.parent;
    }
    const holder = typed.parent;
    if (
      holder &&
      ts.isVariableDeclaration(holder) &&
      holder.initializer === typed &&
      holder.type &&
      ts.isIdentifier(holder.name)
    ) {
      return holder.name;
    }
    return typed;
  }
  // The 1-based line of a node's start.
  function lineOf(node) {
    return file.getLineAndCharacterOfPosition(node.getStart(file)).line + 1;
  }
  // The fields of a class, an interface or an object type alias: for each
  // property with a written type (a class's parameter properties too), the
  // repository's declarations of the named types it carries, as named()
  // reads them; and the declarations of the classes and interfaces it
  // extends or implements (name null).
  function fields(node) {
    if (!node.name) return;
    const members = [];
    const field = (name, at, type) => {
      const found = [];
      const held = [];
      unresolved = 0;
      try {
        named(type, 0, found);
        heldParameters(type, 0, held);
      } catch (error) {
        unresolved += 1;
      }
      // The type parameters of the declaration itself the field is written
      // with (`items: T[]`): what each use of the type gives them.
      const parameters = held
        .filter(({ parameter }) => parameter.parent === node)
        .map(({ parameter }) => node.typeParameters.indexOf(parameter));
      if (found.length > 0 || unresolved > 0 || parameters.length > 0) {
        members.push({
          name,
          line: lineOf(at),
          types: found,
          unresolved,
          ...(parameters.length > 0 ? { parameters } : {}),
        });
      }
    };
    for (const clause of node.heritageClauses || []) {
      for (const base of clause.types) {
        const found = [];
        try {
          declared(checker.getSymbolAtLocation(base.expression), found);
        } catch (error) {
          // not resolved: no base
        }
        (base.typeArguments || []).forEach((t) => named(t, 0, found));
        if (found.length > 0) {
          members.push({ name: null, line: lineOf(base), types: found, unresolved: 0 });
        }
      }
    }
    const list = ts.isTypeAliasDeclaration(node)
      ? ts.isTypeLiteralNode(node.type)
        ? node.type.members
        : []
      : node.members;
    for (const member of list) {
      if (
        (ts.isPropertyDeclaration(member) || ts.isPropertySignature(member)) &&
        member.type &&
        member.name &&
        (ts.isIdentifier(member.name) ||
          ts.isStringLiteral(member.name) ||
          ts.isNumericLiteral(member.name))
      ) {
        const static_ = (ts.getModifiers(member) || []).some(
          (m) => m.kind === ts.SyntaxKind.StaticKeyword,
        );
        if (!static_) field(member.name.text, member, member.type);
      } else if (ts.isConstructorDeclaration(member)) {
        for (const p of member.parameters) {
          if (
            ts.isParameterPropertyDeclaration(p, member) &&
            p.type &&
            ts.isIdentifier(p.name)
          ) {
            field(p.name.text, p, p.type);
          }
        }
      }
    }
    if (members.length > 0) {
      emit({ file: out, name: node.name.text, line: lineOf(node.name), fields: members });
    }
  }
  function visit(node) {
    if (
      ts.isClassDeclaration(node) ||
      ts.isInterfaceDeclaration(node) ||
      ts.isTypeAliasDeclaration(node)
    ) {
      fields(node);
    }
    // A value sent is typed at its own place; a request body read at the
    // read, typed as received() says.
    // A value written as an object literal no written type names (in
    // place, held by a variable, or returned by a function the repository
    // declares without a return type) is carried as that literal's shape:
    // its keys, and what each key's value carries, under the key.
    const value = sent(node);
    const read = value ? undefined : received(node);
    if (value || read) {
      let found = [];
      let shape = null;
      unresolved = 0;
      try {
        const literal = value ? literalSource(value, 0, new Set()) : null;
        // A literal written where a declared type is expected of it is
        // that type's value.
        const expected = literal && checker.getContextualType(literal);
        const typed = [];
        if (expected && declared(expected.aliasSymbol || expected.getSymbol(), typed)) {
          found = typed;
        } else {
          shape = literal ? shapeOf(literal, 0, new Set()) : null;
          if (!shape) carried(value || read, 0, found);
        }
      } catch (error) {
        unresolved += 1;
        found = [];
      }
      const at = value || node;
      if (found.length > 0 || unresolved > 0 || shape) {
        emit({
          file: out,
          start: offset(at.getStart(file)),
          end: offset(at.end),
          types: found,
          unresolved,
          ...(shape ? { shape } : {}),
        });
      }
    }
    if (
      (ts.isFunctionDeclaration(node) ||
        ts.isMethodDeclaration(node) ||
        ts.isArrowFunction(node) ||
        ts.isFunctionExpression(node)) &&
      node.body
    ) {
      // What a function returns: its written return type, else the types
      // its return statements cast their value to (`return x as T`). Read
      // for the functions that make a request, whose return is the reply.
      const found = [];
      unresolved = 0;
      try {
        if (node.type) {
          named(node.type, 0, found);
        } else if (ts.isBlock(node.body)) {
          const returns = (n) => {
            if (n !== node.body && ts.isFunctionLike(n)) return;
            if (ts.isReturnStatement(n) && n.expression) {
              let e = n.expression;
              while (ts.isParenthesizedExpression(e) || ts.isAwaitExpression(e)) {
                e = e.expression;
              }
              if (ts.isAsExpression(e) || ts.isSatisfiesExpression(e)) named(e.type, 0, found);
            }
            ts.forEachChild(n, returns);
          };
          ts.forEachChild(node.body, returns);
        } else {
          let e = node.body;
          while (ts.isParenthesizedExpression(e) || ts.isAwaitExpression(e)) e = e.expression;
          if (ts.isAsExpression(e) || ts.isSatisfiesExpression(e)) named(e.type, 0, found);
        }
      } catch (error) {
        unresolved += 1;
      }
      if (found.length > 0) {
        emit({
          file: out,
          returns: { start: offset(node.getStart(file)), end: offset(node.end) },
          types: found,
        });
      }
      // A written return type that is one of the function's own type
      // parameters, also inside a Promise (`fetcher<T>(): Promise<T>`):
      // each caller's type argument at that position is what it returns.
      let returned = node.type;
      while (
        returned &&
        ts.isTypeReferenceNode(returned) &&
        returned.typeArguments &&
        returned.typeArguments.length === 1 &&
        ts.isIdentifier(returned.typeName) &&
        (returned.typeName.text === "Promise" || returned.typeName.text === "PromiseLike")
      ) {
        returned = returned.typeArguments[0];
      }
      const parameter =
        returned && ts.isTypeReferenceNode(returned) && !returned.typeArguments
          ? typeParameterOf(returned.typeName)
          : null;
      if (parameter && parameter.parent === node) {
        emit({
          file: out,
          return_parameter: { start: offset(node.getStart(file)), end: offset(node.end) },
          index: node.typeParameters.indexOf(parameter),
        });
      }
      // What a function takes: the repository types its parameters'
      // written types name. Read for the functions that make a request
      // with a body, which they are given to send.
      const taken = [];
      unresolved = 0;
      for (const parameter of node.parameters) {
        try {
          if (parameter.type) named(parameter.type, 0, taken);
        } catch (error) {
          unresolved += 1;
        }
      }
      if (taken.length > 0) {
        emit({
          file: out,
          takes: { start: offset(node.getStart(file)), end: offset(node.end) },
          types: taken,
        });
      }
      // The parameters written as a type parameter of the function or a
      // class around it, also through a builtin that keeps its members
      // (`payload: Partial<UpdateType>`): what each caller or subclass gives
      // that parameter is what the function is given.
      const parameters = [];
      for (const parameter of node.parameters) {
        let written = parameter.type;
        while (
          written &&
          ts.isTypeReferenceNode(written) &&
          written.typeArguments &&
          written.typeArguments.length === 1 &&
          ts.isIdentifier(written.typeName) &&
          MEMBER_KEEPING.has(written.typeName.text)
        ) {
          written = written.typeArguments[0];
        }
        const held =
          written && ts.isTypeReferenceNode(written) && !written.typeArguments
            ? typeParameterOf(written.typeName)
            : null;
        if (held) {
          parameters.push({
            holder: { start: offset(held.parent.getStart(file)), end: offset(held.parent.end) },
            index: held.parent.typeParameters.indexOf(held),
          });
        }
      }
      if (parameters.length > 0) {
        emit({
          file: out,
          takes_parameters: { start: offset(node.getStart(file)), end: offset(node.end) },
          parameters,
        });
      }
    }
    if ((ts.isClassDeclaration(node) || ts.isClassExpression(node)) && node.heritageClauses) {
      let base = null;
      try {
        base = classBase(node);
      } catch (error) {
        base = null;
      }
      if (base) {
        emit({
          file: out,
          class_base: { start: offset(node.getStart(file)), end: offset(node.end) },
          base,
        });
      }
    }
    if (ts.isCallExpression(node)) {
      // What code reads off an untyped reply (a call typed any).
      let reads = null;
      try {
        reads = replyReads(node);
      } catch (error) {
        reads = null;
      }
      if (reads) {
        emit({
          file: out,
          read_shape: { start: offset(node.getStart(file)), end: offset(node.end) },
          shape: reads,
        });
      }
    }
    if (
      (ts.isCallExpression(node) || ts.isNewExpression(node)) &&
      node.typeArguments &&
      node.typeArguments.length > 0
    ) {
      // A call written with type arguments (`http.get<Order>(url)`): the
      // repository types the first one names, read for the calls that
      // make a request, whose first type argument is the reply (later ones
      // are errors, configuration).
      const found = [];
      unresolved = 0;
      try {
        named(node.typeArguments[0], 0, found);
      } catch (error) {
        unresolved += 1;
      }
      if (found.length > 0) {
        emit({
          file: out,
          typed_call: { start: offset(node.getStart(file)), end: offset(node.end) },
          types: found,
        });
      }
      // Every type argument by position, for the callers of a function
      // that passes its own type parameter on (`get<T>(url)` calling
      // `axios.get<T>(url)`): the caller's argument at T's position is
      // the one the inner call is made with.
      const args = node.typeArguments.map((argument) => {
        const types = [];
        try {
          named(argument, 0, types);
        } catch (error) {
          // Read as naming nothing.
        }
        return types;
      });
      // The type argument the called function returns, when its written
      // return type is one of its own type parameters (`fetcher<TData>():
      // Promise<TData>`): what a request made inside the call's arguments
      // takes its reply as.
      let reply = null;
      try {
        const signature = checker.getResolvedSignature(node);
        const declaration = signature && signature.declaration;
        let returned = declaration && declaration.type;
        while (
          returned &&
          ts.isTypeReferenceNode(returned) &&
          returned.typeArguments &&
          returned.typeArguments.length === 1 &&
          ts.isIdentifier(returned.typeName) &&
          (returned.typeName.text === "Promise" || returned.typeName.text === "PromiseLike")
        ) {
          returned = returned.typeArguments[0];
        }
        const parameter =
          returned && ts.isTypeReferenceNode(returned) && !returned.typeArguments
            ? typeParameterOf(returned.typeName)
            : null;
        if (parameter && parameter.parent === declaration) {
          reply = declaration.typeParameters.indexOf(parameter);
        }
      } catch (error) {
        reply = null;
      }
      if (args.some((types) => types.length > 0)) {
        emit({
          file: out,
          typed_args: { start: offset(node.getStart(file)), end: offset(node.end) },
          args,
          reply,
        });
      }
      // The type parameters of a function or class around the call that
      // its type arguments are written with (`axios.get<T>(url)` inside
      // `get<T>(url)`, or wrapped: `get<Page<T>>(url)`), by position: what
      // each caller, or each subclass, gives at that parameter is the type
      // the call is made with. A wrapped argument also names the types it
      // is written with (`args`).
      const parameters = node.typeArguments.map((argument) => {
        const held = [];
        heldParameters(argument, 0, held);
        if (held.length === 0) return null;
        const bare = held.length === 1 && held[0].node === argument;
        return {
          wrapped: !bare,
          held: held.map(({ parameter, owner }) => ({
            holder: {
              start: offset(parameter.parent.getStart(file)),
              end: offset(parameter.parent.end),
            },
            index: parameter.parent.typeParameters.indexOf(parameter),
            ...(owner ? { of: owner } : {}),
          })),
        };
      });
      if (parameters.some((parameter) => parameter)) {
        emit({
          file: out,
          type_parameter_args: {
            start: offset(node.getStart(file)),
            end: offset(node.end),
          },
          parameters,
        });
      }
    }
    if (
      (ts.isMethodDeclaration(node) || ts.isConstructorDeclaration(node)) &&
      ts.canHaveDecorators(node)
    ) {
      const decorated =
        (ts.getDecorators(node) || []).length > 0 ||
        node.parameters.some((p) => (ts.getDecorators(p) || []).length > 0);
      if (decorated) {
        const written = node.parameters.map((p) => p.type);
        if (node.type) written.push(node.type);
        for (const type of written) {
          if (!type) continue;
          const found = [];
          unresolved = 0;
          try {
            named(type, 0, found);
          } catch (error) {
            unresolved += 1;
          }
          if (found.length > 0 || unresolved > 0) {
            emit({
              file: out,
              start: offset(type.getStart(file)),
              end: offset(type.end),
              types: found,
              unresolved,
            });
          }
        }
      }
    }
    ts.forEachChild(node, visit);
  }
  visit(file);
}

// The module an identifier is bound to, as the checker resolves it: an
// import (namespace, default or named) or a const/var initialized with
// require("m"), through local aliases. {module, name}: name is the
// imported name, null for the module itself; null when not bound to one.
function moduleOf(checker, node, depth) {
  if (!node || depth > 6) return null;
  if (ts.isPropertyAccessExpression(node)) {
    const base = moduleOf(checker, node.expression, depth + 1);
    return base && base.name === null ? { module: base.module, name: node.name.text } : null;
  }
  if (!ts.isIdentifier(node)) return null;
  const symbol = checker.getSymbolAtLocation(node);
  const declaration = symbol && symbol.declarations && symbol.declarations[0];
  if (!declaration) return null;
  if (ts.isNamespaceImport(declaration) || ts.isImportClause(declaration)) {
    const spec = declaration.parent.parent.moduleSpecifier || (declaration.parent && declaration.parent.moduleSpecifier);
    const literal = ts.isImportClause(declaration) ? declaration.parent.moduleSpecifier : spec;
    if (!literal || !ts.isStringLiteral(literal)) return null;
    return { module: literal.text, name: ts.isImportClause(declaration) ? "default" : null };
  }
  if (ts.isImportSpecifier(declaration)) {
    const literal = declaration.parent.parent.parent.moduleSpecifier;
    if (!literal || !ts.isStringLiteral(literal)) return null;
    return { module: literal.text, name: (declaration.propertyName || declaration.name).text };
  }
  if (ts.isVariableDeclaration(declaration) && declaration.initializer) {
    const init = declaration.initializer;
    if (
      ts.isCallExpression(init) &&
      ts.isIdentifier(init.expression) &&
      init.expression.text === "require" &&
      init.arguments.length === 1 &&
      ts.isStringLiteral(init.arguments[0])
    ) {
      return ts.isIdentifier(declaration.name) ? { module: init.arguments[0].text, name: null } : null;
    }
    if (ts.isIdentifier(init) || ts.isPropertyAccessExpression(init)) {
      return moduleOf(checker, init, depth + 1);
    }
  }
  return null;
}

const PROTOBUF_ES = "@bufbuild/protobuf";
const CODEGEN = new Set(["@bufbuild/protobuf/codegenv1", "@bufbuild/protobuf/codegenv2"]);

// The protobuf types generated code declares, from the generators' own
// registrations:
//   - protoc-gen-js (google-protobuf; grpc-web and grpc-tools use it):
//     goog.exportSymbol("proto.<full name>", ...), goog bound to
//     require("google-protobuf");
//   - protobuf-es 2: const f = fileDesc("<base64 FileDescriptorProto>"),
//     and const XSchema = messageDesc(f, i, ...) / enumDesc(f, i, ...),
//     whose indexes walk the descriptor; type X = Message<"<full name>">;
//   - protobuf-es 1: a class extending Message with
//     static readonly typeName = "<full name>", and
//     proto3.util.setEnumType(E, "<full name>", ...);
//   - ts-proto: export const protobufPackage = "<package>".
function protoFacts(checker, file, out) {
  function line(node) {
    return file.getLineAndCharacterOfPosition(node.getStart(file)).line + 1;
  }
  function declared(node) {
    // The declaration an identifier or type reference names: (file, name, line).
    const symbol = node && checker.getSymbolAtLocation(node);
    let target = symbol;
    if (target && target.flags & ts.SymbolFlags.Alias) target = checker.getAliasedSymbol(target);
    // A name that is both a value and a type (protobuf-es's erasable
    // enums: export const E = {...} and export type E) is its type here.
    const declarations = (target && target.declarations) || [];
    const declaration =
      declarations.find(
        (d) =>
          ts.isTypeAliasDeclaration(d) ||
          ts.isInterfaceDeclaration(d) ||
          ts.isEnumDeclaration(d) ||
          ts.isClassDeclaration(d),
      ) || declarations[0];
    if (!declaration || !declaration.name) return null;
    const source = declaration.getSourceFile();
    return {
      file: relative(source.fileName),
      name: declaration.name.getText(source),
      line: source.getLineAndCharacterOfPosition(declaration.name.getStart(source)).line + 1,
    };
  }
  function emitProto(item) {
    emit({ file: out, proto: item });
  }
  function indexes(args) {
    const path = [];
    for (const arg of args) {
      if (!ts.isNumericLiteral(arg)) return null;
      path.push(Number(arg.text));
    }
    return path;
  }
  function visit(node) {
    if (ts.isCallExpression(node) && ts.isPropertyAccessExpression(node.expression)) {
      const method = node.expression.name.text;
      const base = moduleOf(checker, node.expression.expression, 0);
      const first = node.arguments[0];
      if (
        method === "exportSymbol" &&
        base &&
        base.module === "google-protobuf" &&
        base.name === null &&
        first &&
        ts.isStringLiteral(first) &&
        first.text.startsWith("proto.")
      ) {
        emitProto({ generator: "protoc-gen-js", full: first.text.slice(6), line: line(node) });
      }
      if (method === "setEnumType" && node.arguments.length >= 2 && ts.isStringLiteral(node.arguments[1])) {
        const util = node.expression.expression;
        const owner = ts.isPropertyAccessExpression(util) ? moduleOf(checker, util.expression, 0) : null;
        const target = declared(first);
        if (owner && owner.module === PROTOBUF_ES && target) {
          emitProto({ generator: "protobuf-es", full: node.arguments[1].text, kind: "enum", ...target });
        }
      }
    }
    if (ts.isVariableDeclaration(node) && ts.isIdentifier(node.name) && node.initializer) {
      const init = node.initializer;
      if (ts.isCallExpression(init)) {
        const callee = moduleOf(checker, init.expression, 0);
        if (callee && CODEGEN.has(callee.module)) {
          const [first, ...rest] = init.arguments;
          if (callee.name === "fileDesc" && first && ts.isStringLiteral(first)) {
            emitProto({ generator: "protobuf-es", descriptor: first.text, name: node.name.text, line: line(node.name) });
          }
          if ((callee.name === "messageDesc" || callee.name === "enumDesc") && first && ts.isIdentifier(first)) {
            const path = indexes(rest);
            const owner = declared(first);
            if (path && owner) {
              const kind = callee.name === "messageDesc" ? "message" : "enum";
              const item = { generator: "protobuf-es", kind, owner, path, name: node.name.text, line: line(node.name) };
              // GenMessage<X> / GenEnum<X>: the generated type X too.
              const type = node.type;
              if (type && ts.isTypeReferenceNode(type) && type.typeArguments && type.typeArguments.length >= 1) {
                const argument = type.typeArguments[0];
                const named = ts.isTypeReferenceNode(argument) ? declared(argument.typeName) : null;
                if (named) item.type = named;
              }
              emitProto(item);
            }
          }
        }
      }
      if (
        ts.isStringLiteral(init) &&
        node.name.text === "protobufPackage" &&
        ts.isVariableDeclarationList(node.parent) &&
        node.parent.flags & ts.NodeFlags.Const &&
        ts.isVariableStatement(node.parent.parent) &&
        (node.parent.parent.modifiers || []).some((m) => m.kind === ts.SyntaxKind.ExportKeyword)
      ) {
        emitProto({ generator: "ts-proto", package: init.text, line: line(node.name) });
      }
    }
    if (ts.isTypeAliasDeclaration(node)) {
      const parts = ts.isIntersectionTypeNode(node.type) ? node.type.types : [node.type];
      for (const part of parts) {
        if (!ts.isTypeReferenceNode(part) || !part.typeArguments || part.typeArguments.length !== 1) continue;
        const ref = moduleOf(checker, part.typeName, 0);
        const argument = part.typeArguments[0];
        if (
          ref &&
          ref.module === PROTOBUF_ES &&
          ref.name === "Message" &&
          ts.isLiteralTypeNode(argument) &&
          ts.isStringLiteral(argument.literal)
        ) {
          emitProto({ generator: "protobuf-es", kind: "message", full: argument.literal.text, name: node.name.text, line: line(node.name), file: out });
        }
      }
    }
    if (ts.isClassDeclaration(node) && node.name) {
      const extendsMessage = (node.heritageClauses || []).some(
        (clause) =>
          clause.token === ts.SyntaxKind.ExtendsKeyword &&
          clause.types.some((t) => {
            const ref = moduleOf(checker, t.expression, 0);
            return ref && ref.module === PROTOBUF_ES && ref.name === "Message";
          }),
      );
      if (extendsMessage) {
        for (const member of node.members) {
          if (
            ts.isPropertyDeclaration(member) &&
            member.name &&
            ts.isIdentifier(member.name) &&
            member.name.text === "typeName" &&
            (member.modifiers || []).some((m) => m.kind === ts.SyntaxKind.StaticKeyword) &&
            member.initializer &&
            ts.isStringLiteral(member.initializer)
          ) {
            emitProto({ generator: "protobuf-es", kind: "message", full: member.initializer.text, name: node.name.text, line: line(node.name), file: out });
          }
        }
      }
    }
    ts.forEachChild(node, visit);
  }
  visit(file);
}

// The members of object type literals that a type alias writes inside an
// intersection or union (`type T = Base & { name: string }`): scip-typescript
// gives a type literal a global symbol only where it is the alias's whole
// type, and names these members with a symbol local to each file, so the
// files reading one cannot be told to read the same member. For each such
// member, its declaration and each name the checker resolves to it (a
// member access, an object literal property its contextual type gives, a
// destructuring property name) are printed as {"file", "member": {"line",
// "character", "end", "file", "alias", "aliasLine", "aliasCharacter",
// "name", "declares"}}, "declares" true at the declaration, with 0-based
// lines and UTF-16 characters as SCIP counts them.
// A name written in more than one literal of one alias is left out.
function literalMembers(checker, file, out) {
  const owner = (signature) => {
    const literal = signature.parent;
    if (!literal || !ts.isTypeLiteralNode(literal)) return null;
    let node = literal.parent;
    let nested = false;
    while (
      node &&
      (ts.isIntersectionTypeNode(node) || ts.isUnionTypeNode(node) || ts.isParenthesizedTypeNode(node))
    ) {
      if (!ts.isParenthesizedTypeNode(node)) nested = true;
      node = node.parent;
    }
    if (!nested || !node || !ts.isTypeAliasDeclaration(node)) return null;
    let count = 0;
    const walk = (type) => {
      if (ts.isParenthesizedTypeNode(type)) return walk(type.type);
      if (ts.isIntersectionTypeNode(type) || ts.isUnionTypeNode(type)) return type.types.forEach(walk);
      if (ts.isTypeLiteralNode(type)) {
        for (const m of type.members) {
          if (m.name && m.name.getText() === signature.name.getText()) count += 1;
        }
      }
    };
    walk(node.type);
    return count === 1 ? node : null;
  };
  const declarationOf = (symbol) => {
    if (!symbol) return null;
    if (symbol.flags & ts.SymbolFlags.Alias) return null;
    const found = (symbol.declarations || []).filter(
      (d) => ts.isPropertySignature(d) && d.name && (ts.isIdentifier(d.name) || ts.isStringLiteral(d.name)),
    );
    if (found.length !== 1) return null;
    const alias = owner(found[0]);
    return alias ? [found[0], alias] : null;
  };
  const print = (name, found, declares) => {
    const [signature, alias] = found;
    const source = signature.getSourceFile();
    const declared = relative(source.fileName);
    if (declared.startsWith("..") || declared.split("/").includes("node_modules")) return;
    const at = file.getLineAndCharacterOfPosition(name.getStart(file));
    const aliasAt = source.getLineAndCharacterOfPosition(alias.name.getStart(source));
    const text = ts.isStringLiteral(signature.name) ? signature.name.text : signature.name.getText(source);
    emit({
      file: out,
      member: {
        line: at.line,
        character: at.character,
        end: at.character + (name.getEnd() - name.getStart(file)),
        file: declared,
        alias: alias.name.text,
        aliasLine: aliasAt.line,
        aliasCharacter: aliasAt.character,
        name: text,
        declares,
      },
    });
  };
  const visit = (node) => {
    let name = null;
    let symbol = null;
    if (ts.isPropertySignature(node) && node.name) {
      const found = owner(node);
      if (found && (ts.isIdentifier(node.name) || ts.isStringLiteral(node.name))) {
        print(node.name, [node, found], true);
      }
    } else if (ts.isPropertyAccessExpression(node)) {
      name = node.name;
      symbol = checker.getSymbolAtLocation(name);
    } else if ((ts.isPropertyAssignment(node) || ts.isShorthandPropertyAssignment(node)) && ts.isIdentifier(node.name)) {
      const literal = node.parent;
      const type = literal && ts.isObjectLiteralExpression(literal) ? checker.getContextualType(literal) : null;
      name = node.name;
      symbol = type ? checker.getPropertyOfType(type, node.name.text) : null;
    } else if (ts.isBindingElement(node) && ts.isObjectBindingPattern(node.parent)) {
      const written = node.propertyName || node.name;
      if (ts.isIdentifier(written)) {
        name = written;
        const type = checker.getTypeAtLocation(node.parent);
        symbol = type ? checker.getPropertyOfType(type, written.text) : null;
      }
    }
    if (name && symbol) {
      const found = declarationOf(symbol);
      if (found) print(name, found, false);
    }
    ts.forEachChild(node, visit);
  };
  visit(file);
}

// The members of the classes, interfaces and type aliases a file declares
// whose declaration is a property of an object literal of the repository,
// as the checker works the type out from a value (a class built from a
// schema object, `type T = Infer<typeof schema>`): each as {owner: the
// type's name and the place of its name, file, line, character, end of
// the property's name, name}. And each name of the file the checker
// resolves to such a property (a member read, a destructured name, a
// property of an object literal it types), as {read: its place, of: the
// property's place}: the indexer may give properties of one name in
// several literals of a file one symbol. Lines are 0-based and characters
// UTF-16, as SCIP counts them.
function derivedMembers(checker, file, out) {
  const place = (node) => {
    const source = node.getSourceFile();
    const at = source.getLineAndCharacterOfPosition(node.getStart(source));
    return { file: relative(source.fileName), line: at.line, character: at.character };
  };
  const literalProperty = (symbol) => {
    if (!symbol || symbol.flags & ts.SymbolFlags.Alias) return null;
    const declarations = symbol.declarations || [];
    if (declarations.length !== 1) return null;
    const declaration = declarations[0];
    if (
      !(ts.isPropertyAssignment(declaration) || ts.isShorthandPropertyAssignment(declaration)) ||
      !ts.isObjectLiteralExpression(declaration.parent) ||
      !(ts.isIdentifier(declaration.name) || ts.isStringLiteral(declaration.name))
    ) {
      return null;
    }
    const where = place(declaration.name);
    if (where.file.startsWith("..") || where.file.split("/").includes("node_modules")) return null;
    return [declaration, where];
  };
  const read = (name, symbol) => {
    const found = literalProperty(symbol);
    if (!found || found[0].name === name) return;
    const at = place(name);
    emit({
      file: out,
      derived_read: {
        line: at.line,
        character: at.character,
        end: at.character + (name.getEnd() - name.getStart(file)),
        of: found[1],
      },
    });
  };
  const visit = (node) => {
    try {
      if (ts.isPropertyAccessExpression(node)) {
        read(node.name, checker.getSymbolAtLocation(node.name));
      } else if (
        (ts.isPropertyAssignment(node) || ts.isShorthandPropertyAssignment(node)) &&
        ts.isIdentifier(node.name) &&
        ts.isObjectLiteralExpression(node.parent)
      ) {
        const type = checker.getContextualType(node.parent);
        if (type) read(node.name, checker.getPropertyOfType(type, node.name.text));
      } else if (ts.isBindingElement(node) && ts.isObjectBindingPattern(node.parent)) {
        const written = node.propertyName || node.name;
        if (ts.isIdentifier(written)) {
          const type = checker.getTypeAtLocation(node.parent);
          if (type) read(written, checker.getPropertyOfType(type, written.text));
        }
      }
    } catch (error) {
      // not resolved: no read
    }
    if (
      (ts.isClassDeclaration(node) || ts.isInterfaceDeclaration(node) || ts.isTypeAliasDeclaration(node)) &&
      node.name
    ) {
      let properties = [];
      try {
        const symbol = checker.getSymbolAtLocation(node.name);
        properties = symbol ? checker.getPropertiesOfType(checker.getDeclaredTypeOfSymbol(symbol)) : [];
      } catch (error) {
        properties = [];
      }
      const owner = { name: node.name.text, ...place(node.name) };
      for (const property of properties) {
        const found = literalProperty(property);
        if (!found) continue;
        const [declaration, where] = found;
        const name = declaration.name;
        emit({
          file: out,
          derived: {
            owner,
            ...where,
            end: where.character + (name.getEnd() - name.getStart(name.getSourceFile())),
            name: ts.isStringLiteral(name) ? name.text : name.getText(name.getSourceFile()),
          },
        });
      }
    }
    ts.forEachChild(node, visit);
  };
  visit(file);
}

// The keys of the file's object literals that name a member of a type as a
// condition on it, not a value for it: the literal's contextual type maps
// each member of the declared type to a value type (a query filter's
// `T[P] | FindOperator<T[P]>`, a selector's `Condition<T[P]>`), and the
// value type its key takes is not one the member could hold (null and
// undefined aside, as an optional member admits them), or is `any` where
// the member's is not (a selector type that drops the member's type). A literal building
// the type itself, or a partial of it (`Partial<T>`, `DeepPartial<T>`),
// gives values the member can hold: those keys are writes. Each as {line,
// character, end} of the key, 0-based lines and UTF-16 characters.
function conditionKeys(checker, file, out) {
  if (typeof checker.isTypeAssignableTo !== "function") return;
  // The member a property of a type derived from a declared type stands
  // for (a mapped type's member, or a union's of them): the one symbol its
  // declarations declare, when that is not the property itself.
  const origin = (symbol) => {
    const declarations = (symbol && symbol.declarations) || [];
    const members = new Set();
    for (const declaration of declarations) {
      if (!declaration.name) return null;
      const declared = checker.getSymbolAtLocation(declaration.name);
      if (!declared) return null;
      members.add(declared);
    }
    if (members.size !== 1) return null;
    const member = [...members][0];
    return member === symbol ? null : member;
  };
  const visit = (node) => {
    try {
      if (
        (ts.isPropertyAssignment(node) || ts.isShorthandPropertyAssignment(node)) &&
        (ts.isIdentifier(node.name) || ts.isStringLiteral(node.name)) &&
        ts.isObjectLiteralExpression(node.parent)
      ) {
        const type = checker.getContextualType(node.parent);
        const property = type && checker.getPropertyOfType(type, node.name.text);
        const member = origin(property);
        const declaration = member && (member.declarations || [])[0];
        const declared = declaration && relative(declaration.getSourceFile().fileName);
        if (declared && !declared.startsWith("..") && !declared.split("/").includes("node_modules")) {
          const takes = checker.getNonNullableType(checker.getTypeOfSymbol(property));
          const holds = checker.getNonNullableType(checker.getTypeOfSymbol(member));
          const erased = takes.flags & ts.TypeFlags.Any && !(holds.flags & ts.TypeFlags.Any);
          if (erased || !checker.isTypeAssignableTo(takes, holds)) {
            const at = file.getLineAndCharacterOfPosition(node.name.getStart(file));
            emit({
              file: out,
              condition: {
                line: at.line,
                character: at.character,
                end: at.character + (node.name.getEnd() - node.name.getStart(file)),
              },
            });
          }
        }
      }
    } catch (error) {
      // not resolved: left to the syntax
    }
    ts.forEachChild(node, visit);
  };
  visit(file);
}

const MODE = process.env.TSFACTS_MODE || "";

const done = new Set();
for (const [config, names, options] of programs()) {
  const program = ts.createProgram({ rootNames: names, options });
  const checker = program.getTypeChecker();
  for (const file of program.getSourceFiles()) {
    const rel = relative(file.fileName);
    if (!wanted.has(rel) || done.has(rel)) continue;
    done.add(rel);
    if (MODE === "literal-members") {
      literalMembers(checker, file, rel);
      derivedMembers(checker, file, rel);
      conditionKeys(checker, file, rel);
      continue;
    }
    emit({ file: rel, program: config });
    for (const statement of file.statements) {
      const specifier = statement.moduleSpecifier;
      if (!specifier || !ts.isStringLiteral(specifier)) continue;
      const found = ts.resolveModuleName(specifier.text, file.fileName, options, ts.sys)
        .resolvedModule;
      if (!found || found.isExternalLibraryImport) continue;
      const target = relative(found.resolvedFileName);
      if (!target.startsWith("..") && !target.split("/").includes("node_modules")) {
        emit({ file: rel, module: specifier.text, resolved: target });
      }
    }
    analyze(program, checker, file, new Set());
    protoFacts(checker, file, rel);
  }
}
