// The TypeScript checker's view of method calls
// (deepthought.analysis.adapters.languages.typescript.receivers): for each
// call, the declaration the call resolves to and the type arguments of its
// receiver's type. Nothing is emitted.
//
// argv: path of the pinned typescript package's lib/typescript.js.
// stdin: {"root": absolute workspace, "calls": [{"file", "line",
// "character"}]}, each the position (0-based, UTF-16) where a call's method
// name is written in a workspace-relative file.
// stdout: one JSON object per call the checker resolves:
//   {"file", "line", "character",
//    "owner": the name of the class or interface declaring the method,
//    "owner_file": absolute path of the file declaring it, symbolic links
//      resolved,
//    "receiver": [declaration sites of the receiver type's type arguments],
//    "receiver_parameters": [the site of a class's name, with "index", for
//      each receiver type argument that is that class's type parameter],
//    "argument": [declaration sites of the first argument's type],
//    "project": workspace-relative tsconfig.json or jsconfig.json, or null}
// stdin may also hold "classes" (positions of class names, as calls) and
// "owners" (positions of generic class names): for each class extending an
// owner, directly or through generic bases, one object
//   {"kind": "class", "file", "line", "character",
//    "owner": the owner's name site,
//    "arguments": [[declaration sites of the classes each of the owner's
//      type parameters is given]]}.
// A declaration site is {"file": absolute path, "line", "character"} of the
// declaration's name; a type argument that is no named class or interface
// gives none. Files are grouped into programs by project as
// tsmodules/resolve.js groups them.
"use strict";
const fs = require("fs");
const path = require("path");
const ts = require(process.argv[2]);

const input = JSON.parse(fs.readFileSync(0, "utf8"));
const root = path.resolve(input.root);
const canonical = (p) => path.resolve(p);
const parsed = new Map();

function parse(config) {
  if (!parsed.has(config)) {
    const host = { ...ts.sys, onUnRecoverableConfigFileDiagnostic: () => {} };
    const result = ts.getParsedCommandLineOfConfigFile(config, {}, host);
    parsed.set(config, {
      config,
      options: result.options,
      references: result.projectReferences || [],
      files: new Set(result.fileNames.map(canonical)),
    });
  }
  return parsed.get(config);
}

function including(config, file, seen) {
  if (seen.has(config) || !fs.existsSync(config)) return null;
  seen.add(config);
  const project = parse(config);
  if (project.files.has(file)) return project;
  for (const reference of project.references) {
    let target = reference.path;
    if (!target.endsWith(".json")) target = path.join(target, "tsconfig.json");
    const found = including(canonical(target), file, seen);
    if (found) return found;
  }
  return null;
}

function projectOf(file) {
  let directory = path.dirname(file);
  for (;;) {
    for (const name of ["tsconfig.json", "jsconfig.json"]) {
      const found = including(path.join(directory, name), file, new Set());
      if (found) return found;
    }
    if (directory === root || path.dirname(directory) === directory) break;
    directory = path.dirname(directory);
  }
  return null;
}

const INFERRED = {
  target: ts.ScriptTarget.Latest,
  jsx: ts.JsxEmit.Preserve,
  allowJs: true,
  allowNonTsExtensions: true,
};

function site(declaration) {
  const name = ts.getNameOfDeclaration(declaration) || declaration;
  const source = declaration.getSourceFile();
  const start = source.getLineAndCharacterOfPosition(name.getStart(source));
  return {
    file: fs.realpathSync(source.fileName),
    line: start.line,
    character: start.character,
  };
}

function classSites(type) {
  // The named classes or interfaces a type stands for: the type itself, or
  // the instance type of ``typeof C``.
  if (!type) return [];
  const symbol = type.aliasSymbol || type.getSymbol();
  if (!symbol || !symbol.declarations) return [];
  return symbol.declarations
    .filter((d) => ts.isClassLike(d) || ts.isInterfaceDeclaration(d))
    .map(site);
}

function parameterSites(type) {
  // A type argument that is a type parameter of a class (``Repository<T>``
  // in ``class Store<T>``): the class's name and the parameter's position,
  // which each class binding it (``class Users extends Store<User>``) fills.
  if (!type || !(type.flags & ts.TypeFlags.TypeParameter)) return [];
  const symbol = type.getSymbol();
  return ((symbol && symbol.declarations) || [])
    .filter((d) => ts.isTypeParameterDeclaration(d) && ts.isClassLike(d.parent))
    .filter((d) => d.parent.name)
    .map((d) => ({ ...site(d.parent), index: d.parent.typeParameters.indexOf(d) }));
}

function ownerArguments(checker, type, owner, seen, bound = new Map()) {
  // The type arguments the receiver's type gives the class or interface
  // declaring the method: its own (``Repository<User>``), or those of the
  // base type it extends (``class UserRepo extends Repository<User>``),
  // through generic subclasses too: ``Scoped<User>`` of
  // ``class Scoped<T> extends Repository<T>`` gives Repository ``User``.
  // ``bound`` maps the type parameters of the types walked so far to the
  // arguments the receiver gave them.
  if (!type || seen.has(type) || seen.size > 16) return [];
  seen.add(type);
  const actual = (t) => bound.get(t) || t;
  if (type.isUnion && type.isUnion()) {
    return type.types.flatMap((t) => ownerArguments(checker, t, owner, seen, bound));
  }
  const symbol = type.getSymbol();
  if (
    symbol === owner &&
    type.flags & ts.TypeFlags.Object &&
    type.objectFlags & ts.ObjectFlags.Reference
  ) {
    return checker.getTypeArguments(type).map(actual);
  }
  if (!(type.flags & ts.TypeFlags.Object)) return [];
  const reference = type.objectFlags & ts.ObjectFlags.Reference;
  const target = reference ? type.target : type;
  if (!(target.objectFlags & (ts.ObjectFlags.Class | ts.ObjectFlags.Interface)))
    return [];
  let inner = bound;
  const parameters = target.typeParameters || [];
  if (reference && parameters.length) {
    const given = checker.getTypeArguments(type);
    inner = new Map(bound);
    parameters.forEach((parameter, i) => {
      if (given[i] && given[i] !== parameter) inner.set(parameter, actual(given[i]));
    });
  }
  return (checker.getBaseTypes(target) || []).flatMap((base) =>
    ownerArguments(checker, base, owner, seen, inner),
  );
}

function innermost(source, position) {
  let found = source;
  (function visit(node) {
    if (node.getStart(source) <= position && position < node.getEnd()) {
      found = node;
      ts.forEachChild(node, visit);
    }
  })(source);
  return found;
}

const groups = new Map();
// Classes whose bindings of ``input.owners``' type parameters are asked
// for, beside the calls.
const asked = [
  ...input.calls,
  ...(input.classes || []).map((c) => ({ ...c, kind: "class" })),
];
for (const call of asked) {
  const file = canonical(path.join(root, call.file));
  const project = projectOf(file);
  const key = project ? project.config : "";
  if (!groups.has(key)) groups.set(key, { project, calls: [] });
  groups.get(key).calls.push({ ...call, absolute: file });
}

const out = [];

function bindings(program, checker, entry, name) {
  // For a class named at ``entry``: the type arguments it gives each owner
  // class it extends, directly or through generic bases
  // (``class Users extends Store<User>`` gives Store ``User``).
  const declaration = name.parent;
  if (!declaration || !ts.isClassLike(declaration) || declaration.name !== name) return;
  const symbol = checker.getSymbolAtLocation(name);
  if (!symbol) return;
  const type = checker.getDeclaredTypeOfSymbol(symbol);
  for (const owner of owners(program, checker)) {
    if (owner === symbol) continue;
    const given = ownerArguments(checker, type, owner, new Set());
    if (!given.length) continue;
    const ownerDeclaration = owner.declarations.find((d) => ts.isClassLike(d));
    out.push(
      JSON.stringify({
        kind: "class",
        file: entry.file,
        line: entry.line,
        character: entry.character,
        owner: site(ownerDeclaration),
        arguments: given.map(classSites),
      }),
    );
  }
}

const ownerSymbols = new Map();
function owners(program, checker) {
  // The symbols of ``input.owners`` (class names) in this program.
  if (!ownerSymbols.has(program)) {
    const found = [];
    for (const owner of input.owners || []) {
      const source = program.getSourceFile(canonical(path.join(root, owner.file)));
      if (!source) continue;
      let position;
      try {
        position = source.getPositionOfLineAndCharacter(owner.line, owner.character);
      } catch (error) {
        continue;
      }
      const symbol = checker.getSymbolAtLocation(innermost(source, position));
      if (symbol && (symbol.declarations || []).some((d) => ts.isClassLike(d)))
        found.push(symbol);
    }
    ownerSymbols.set(program, found);
  }
  return ownerSymbols.get(program);
}
for (const key of [...groups.keys()].sort()) {
  const { project, calls } = groups.get(key);
  const options = project ? project.options : INFERRED;
  const files = [...new Set(calls.map((c) => c.absolute))].sort();
  const program = ts.createProgram({ rootNames: files, options });
  const checker = program.getTypeChecker();
  for (const call of calls) {
    const source = program.getSourceFile(call.absolute);
    if (!source) continue;
    let position;
    try {
      position = source.getPositionOfLineAndCharacter(call.line, call.character);
    } catch (error) {
      continue;
    }
    const name = innermost(source, position);
    if (call.kind === "class") {
      bindings(program, checker, call, name);
      continue;
    }
    const access = name.parent;
    if (!access || !ts.isPropertyAccessExpression(access) || access.name !== name)
      continue;
    const expression = access.parent;
    if (!expression || !ts.isCallExpression(expression) || expression.expression !== access)
      continue;
    const signature = checker.getResolvedSignature(expression);
    const declaration = signature && signature.getDeclaration();
    if (!declaration || !declaration.parent) continue;
    const owner = declaration.parent;
    const ownerName = owner.name ? owner.name.getText(owner.getSourceFile()) : null;
    if (!ownerName) continue;
    const ownerSymbol = checker.getSymbolAtLocation(owner.name);
    const typeArguments = ownerArguments(
      checker,
      // ``this`` is a type parameter; its apparent type is the class.
      checker.getApparentType(checker.getTypeAtLocation(access.expression)),
      ownerSymbol,
      new Set(),
    );
    const first = expression.arguments[0];
    let argument = [];
    if (first) {
      const symbol = checker.getSymbolAtLocation(first);
      const target =
        symbol && symbol.flags & ts.SymbolFlags.Alias
          ? checker.getAliasedSymbol(symbol)
          : symbol;
      argument = ((target && target.declarations) || [])
        .filter((d) => ts.isClassLike(d))
        .map(site);
    }
    out.push(
      JSON.stringify({
        file: call.file,
        line: call.line,
        character: call.character,
        owner: ownerName,
        owner_file: fs.realpathSync(owner.getSourceFile().fileName),
        receiver: typeArguments.flatMap(classSites),
        receiver_parameters: typeArguments.flatMap(parameterSites),
        argument,
        project: project
          ? path.relative(root, project.config).split(path.sep).join("/")
          : null,
      }),
    );
  }
}
process.stdout.write(out.join("\n") + (out.length ? "\n" : ""));
