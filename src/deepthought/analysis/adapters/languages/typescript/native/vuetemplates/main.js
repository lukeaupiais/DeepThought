// The members the templates of Vue single-file components read, as Vue's
// own language tools type them
// (deepthought.analysis.adapters.languages.typescript.templates.vue).
//
// @vue/language-core writes each component as the TypeScript vue-tsc
// checks: its script, and every expression of its template in the scope
// the template gives it (props, the bindings of <script setup> or of the
// Options API, v-for and slot variables, refs unwrapped). @volar/typescript
// serves that code to the TypeScript compiler in place of the component.
// Each identifier of the written code that the source map leads back into
// the <template> block is resolved by the type checker; a property or
// method an interface, type literal or class of the project declares is a
// read of it.
//
// argv: the pinned vue-tsc package directory (its dependencies
// @vue/language-core, @volar/typescript and typescript beside it), the
// directory to read (the workspace, or the copy its packages are installed
// into).
// stdout: {"version": vue-tsc's version, "typescript": the compiler's
// version, "reads": [{"file", "line", "column", "name", "kind", "where",
// "at"}], "configs": [the tsconfig files read], "errors": [...]}.
// ``line`` is 1-based and ``column`` the 0-based UTF-16 column of the name
// in the component; ``where`` and ``at`` the file and 1-based line of the
// declaration's name; ``kind`` "property" or "method". Paths are relative
// to the directory read, with "/" separators.
"use strict";
const fs = require("fs");
const path = require("path");

const vueTsc = path.resolve(process.argv[2]);
const root = path.resolve(process.argv[3]);
const beside = path.dirname(vueTsc);
const vue = require(path.join(beside, "@vue", "language-core"));
const { proxyCreateProgram } = require(path.join(beside, "@volar", "typescript"));

// The project's own compiler when it installs one (as vue-tsc runs), else
// the one installed beside vue-tsc.
function compiler() {
  try {
    return require(require.resolve("typescript", { paths: [root] }));
  } catch (error) {
    return require(path.join(beside, "typescript"));
  }
}
const ts = compiler();

const SKIP = new Set(["node_modules", ".git", "dist", "build", "coverage"]);
const VUE_EXTENSION = [
  { extension: "vue", isMixedContent: true, scriptKind: ts.ScriptKind.Deferred },
];
const PROPERTY = new Set([
  ts.SyntaxKind.PropertySignature,
  ts.SyntaxKind.PropertyDeclaration,
  ts.SyntaxKind.GetAccessor,
  ts.SyntaxKind.SetAccessor,
]);
const METHOD = new Set([ts.SyntaxKind.MethodDeclaration, ts.SyntaxKind.MethodSignature]);

function relative(file) {
  return path.relative(root, file).split(path.sep).join("/");
}

function inside(file) {
  const where = relative(file);
  return !where.startsWith("..") && !path.isAbsolute(where) && !where.split("/").includes("node_modules");
}

// tsconfig.json and jsconfig.json files of the workspace (tsconfig.*.json
// too), outside installed packages and build output.
function configFiles(directory, found) {
  let entries;
  try {
    entries = fs.readdirSync(directory, { withFileTypes: true });
  } catch (error) {
    return found;
  }
  for (const entry of entries.sort((a, b) => (a.name < b.name ? -1 : 1))) {
    const full = path.join(directory, entry.name);
    if (entry.isDirectory()) {
      if (!SKIP.has(entry.name) && !entry.name.startsWith(".")) configFiles(full, found);
    } else if (/^(tsconfig(\..+)?|jsconfig)\.json$/.test(entry.name)) {
      found.push(full);
    }
  }
  return found;
}

function components(directory, found) {
  let entries;
  try {
    entries = fs.readdirSync(directory, { withFileTypes: true });
  } catch (error) {
    return found;
  }
  for (const entry of entries.sort((a, b) => (a.name < b.name ? -1 : 1))) {
    const full = path.join(directory, entry.name);
    if (entry.isDirectory()) {
      if (!SKIP.has(entry.name) && !entry.name.startsWith(".")) components(full, found);
    } else if (entry.name.endsWith(".vue")) {
      found.push(full);
    }
  }
  return found;
}

// [config path or null, parsed command line, Vue options] for each project
// holding components; components no tsconfig includes are read with the
// defaults vue-tsc uses without one.
function projects(errors) {
  const found = [];
  const covered = new Set();
  for (const config of configFiles(root, [])) {
    try {
      const read = ts.readConfigFile(config, ts.sys.readFile);
      if (read.error) continue;
      const parsed = ts.parseJsonConfigFileContent(
        read.config, ts.sys, path.dirname(config), undefined, config, undefined, VUE_EXTENSION,
      );
      const vueFiles = parsed.fileNames.filter((f) => f.endsWith(".vue") && !covered.has(f));
      if (!vueFiles.length) continue;
      vueFiles.forEach((f) => covered.add(f));
      const vueOptions = vue.createParsedCommandLine(ts, ts.sys, config).vueOptions;
      found.push([config, parsed, vueOptions, vueFiles]);
    } catch (error) {
      errors.push(`${relative(config)}: ${error.message}`);
    }
  }
  const rest = components(root, []).filter((f) => !covered.has(f));
  if (rest.length) {
    const options = { allowJs: true, checkJs: false, jsx: ts.JsxEmit.Preserve, strict: false };
    const vueOptions = vue.createParsedCommandLineByJson(ts, ts.sys, root, {}).vueOptions;
    found.push([null, { fileNames: rest, options }, vueOptions, rest]);
  }
  return found;
}

function read(project, reads) {
  const [, parsed, vueOptions, vueFiles] = project;
  let language;
  const createProgram = proxyCreateProgram(ts, ts.createProgram, (ts, options) => ({
    languagePlugins: [vue.createVueLanguagePlugin(ts, options.options, vueOptions, (id) => id)],
    setup(made) {
      language = made;
    },
  }));
  const options = { ...parsed.options, noEmit: true };
  // The compiler takes no root file of an extension it does not know (vue-tsc
  // patches it to): a file of the project's own that no file holds imports
  // each component, so every component is read, imported or not.
  const entry = path.join(root, `__deepthought_vue_components_${process.pid}__.ts`);
  const imports = vueFiles
    .map((file) => `import ${JSON.stringify(`./${relative(file)}`)};`)
    .join("\n");
  const host = ts.createCompilerHost(options);
  const getSourceFile = host.getSourceFile;
  host.getSourceFile = (fileName, version, ...rest) =>
    path.resolve(fileName) === entry
      ? ts.createSourceFile(fileName, imports, version)
      : getSourceFile.call(host, fileName, version, ...rest);
  const fileExists = host.fileExists;
  host.fileExists = (fileName) => path.resolve(fileName) === entry || fileExists.call(host, fileName);
  const readFile = host.readFile;
  host.readFile = (fileName) => (path.resolve(fileName) === entry ? imports : readFile.call(host, fileName));
  const program = createProgram({
    rootNames: [...parsed.fileNames.filter((file) => !file.endsWith(".vue")), entry],
    options,
    host,
  });
  const checker = program.getTypeChecker();
  for (const file of vueFiles) {
    const source = program.getSourceFile(file);
    const script = language && language.scripts.get(file);
    if (!source || !script || !script.generated) continue;
    const generated = script.generated;
    const template = generated.root.sfc && generated.root.sfc.template;
    const service = generated.languagePlugin.typescript.getServiceScript(generated.root);
    if (!template || !service) continue;
    const map = language.maps.get(service.code, script);
    const text = script.snapshot.getText(0, script.snapshot.getLength());
    // The compiler's file is the component blanked, then the written code.
    const lead = source.text.length - service.code.snapshot.getLength();
    const starts = [0];
    for (let i = 0; i < text.length; i++) if (text[i] === "\n") starts.push(i + 1);
    const position = (offset) => {
      let low = 0;
      let high = starts.length - 1;
      while (low < high) {
        const middle = (low + high + 1) >> 1;
        if (starts[middle] <= offset) low = middle;
        else high = middle - 1;
      }
      return [low + 1, offset - starts[low]];
    };
    const seen = new Set();
    const visit = (node) => {
      if (ts.isIdentifier(node) || ts.isPrivateIdentifier(node)) {
        const start = node.getStart(source) - lead;
        for (const [at] of map.toSourceLocation(start)) {
          if (at < template.startTagEnd || at >= template.endTagStart) continue;
          if (text.slice(at, at + node.text.length) !== node.text) continue;
          let symbol = checker.getSymbolAtLocation(node);
          if (symbol && symbol.flags & ts.SymbolFlags.Alias) symbol = checker.getAliasedSymbol(symbol);
          for (const declaration of (symbol && symbol.declarations) || []) {
            const kind = PROPERTY.has(declaration.kind)
              ? "property"
              : METHOD.has(declaration.kind)
                ? "method"
                : null;
            const declared = declaration.getSourceFile();
            if (kind === null || !inside(declared.fileName) || declared.fileName.endsWith(".vue")) continue;
            const name = declaration.name || declaration;
            const where = declared.getLineAndCharacterOfPosition(name.getStart(declared)).line + 1;
            const [line, column] = position(at);
            const key = `${at}\u0000${declared.fileName}\u0000${where}`;
            if (seen.has(key)) continue;
            seen.add(key);
            reads.push({
              file: relative(file),
              line,
              column,
              name: node.text,
              kind,
              where: relative(declared.fileName),
              at: where,
            });
          }
          break;
        }
      }
      ts.forEachChild(node, visit);
    };
    visit(source);
  }
}

const errors = [];
const reads = [];
const configs = [];
for (const project of projects(errors)) {
  if (project[0]) configs.push(relative(project[0]));
  try {
    read(project, reads);
  } catch (error) {
    errors.push(`${project[0] ? relative(project[0]) : "(no tsconfig)"}: ${error.message}`);
  }
}
const version = JSON.parse(fs.readFileSync(path.join(vueTsc, "package.json"), "utf8")).version;
process.stdout.write(JSON.stringify({ version, typescript: ts.version, reads, configs, errors }));
