// The TypeScript checker's view of what a class implements
// (deepthought.ts_implements): for each class method, the interface or type
// members of the same name that the types in its ``implements`` clause give
// it, through type aliases and mapped types (``implements
// WithContext<Server>``, ``Partial<Server>``), which scip-typescript does
// not record. Nothing is emitted.
//
// argv: path of the pinned typescript package's lib/typescript.js.
// stdin: {"root": absolute workspace, "files": [workspace-relative files],
//   "packages": {name: {"dir", "entry", "out", "source"}}}: the workspace's
//   own packages (workspace-relative directory, source entry file, and the
//   tsconfig outDir/rootDir), for imports the compiler cannot resolve
//   because the package is not installed or not built (``@scope/pkg/lib/x``
//   is ``src/x.ts`` of the package).
// stdout: one JSON object per (class method, implemented member):
//   {"file", "line", "character": where the class method's name is
//    written (0-based, UTF-16), "name",
//    "base": {"file": absolute path, "line", "character"} of the member's
//    name}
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


const groups = new Map();
for (const relative of input.files) {
  const file = canonical(path.join(root, relative));
  const project = projectOf(file);
  const key = project ? project.config : "";
  if (!groups.has(key)) groups.set(key, { project, files: [] });
  groups.get(key).files.push({ relative, absolute: file });
}

const packages = input.packages || {};
const EXTENSIONS = [".ts", ".tsx", ".d.ts", "/index.ts", "/index.tsx", "/index.d.ts"];

function workspaceModule(specifier) {
  // A workspace package's source for a bare specifier, or undefined.
  if (specifier.startsWith(".") || path.isAbsolute(specifier)) return undefined;
  const parts = specifier.split("/");
  const size = specifier.startsWith("@") ? 2 : 1;
  const found = packages[parts.slice(0, size).join("/")];
  if (!found) return undefined;
  let target;
  const rest = parts.slice(size).join("/");
  if (!rest) {
    if (!found.entry) return undefined;
    target = path.join(root, found.entry);
  } else {
    let relative = path.join(found.dir, rest);
    if (found.out && found.source) {
      if (relative === found.out || relative.startsWith(found.out + "/")) {
        relative = found.source + relative.slice(found.out.length);
      }
    }
    target = path.join(root, relative);
  }
  if (/\.(d\.ts|ts|tsx)$/.test(target) && fs.existsSync(target)) return target;
  const bare = target.replace(/\.(js|d\.ts|ts)$/, "");
  for (const extension of EXTENSIONS) {
    if (fs.existsSync(bare + extension)) return bare + extension;
  }
  return undefined;
}

function hostFor(options) {
  const host = ts.createCompilerHost(options, true);
  const cache = ts.createModuleResolutionCache(
    host.getCurrentDirectory(),
    (name) => name,
    options,
  );
  host.resolveModuleNameLiterals = (literals, containing, redirected, opts) =>
    literals.map((literal) => {
      const resolved = ts.resolveModuleName(
        literal.text,
        containing,
        opts,
        host,
        cache,
        redirected,
      );
      if (resolved.resolvedModule) return resolved;
      const file = workspaceModule(literal.text);
      if (!file) return resolved;
      return {
        resolvedModule: {
          resolvedFileName: file,
          extension: file.endsWith(".d.ts")
            ? ts.Extension.Dts
            : file.endsWith(".tsx")
              ? ts.Extension.Tsx
              : ts.Extension.Ts,
          isExternalLibraryImport: false,
        },
      };
    });
  return host;
}

const out = [];
for (const key of [...groups.keys()].sort()) {
  const { project, files } = groups.get(key);
  const options = project ? project.options : INFERRED;
  const program = ts.createProgram({
    rootNames: [...new Set(files.map((f) => f.absolute))].sort(),
    options,
    host: hostFor(options),
  });
  const checker = program.getTypeChecker();
  for (const { relative, absolute } of files) {
    const source = program.getSourceFile(absolute);
    if (!source) continue;
    (function visit(node) {
      if (ts.isClassLike(node) && node.heritageClauses) {
        const methods = new Map();
        for (const member of node.members) {
          if (ts.isMethodDeclaration(member) && member.name) {
            const name = member.name.getText(source);
            if (!methods.has(name)) methods.set(name, member);
          }
        }
        for (const clause of node.heritageClauses) {
          if (clause.token !== ts.SyntaxKind.ImplementsKeyword) continue;
          for (const expression of clause.types) {
            const type = checker.getTypeAtLocation(expression);
            for (const property of type.getProperties()) {
              const method = methods.get(property.getName());
              if (!method) continue;
              for (const declaration of property.declarations || []) {
                if (
                  !ts.isMethodSignature(declaration) &&
                  !ts.isPropertySignature(declaration) &&
                  !ts.isMethodDeclaration(declaration)
                )
                  continue;
                if (declaration === method) continue;
                const at = source.getLineAndCharacterOfPosition(
                  method.name.getStart(source),
                );
                out.push(
                  JSON.stringify({
                    file: relative,
                    line: at.line,
                    character: at.character,
                    name: property.getName(),
                    base: site(declaration),
                  }),
                );
              }
            }
          }
        }
      }
      ts.forEachChild(node, visit);
    })(source);
  }
}
process.stdout.write(out.join("\n") + (out.length ? "\n" : ""));
