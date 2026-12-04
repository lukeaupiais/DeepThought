// Drives the built extension (out/extension.js) through a stand-in for the
// VS Code API: activation, both commands, the webview page and the messages
// between the page, the extension and a view service. Run after
// `npm run build:vscode`: node --test vscode/test
const assert = require('node:assert/strict');
const fs = require('node:fs');
const http = require('node:http');
const Module = require('node:module');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');

function fakeVscode(workspace, serverUrl) {
  const state = {
    commands: {},
    panels: [],
    shown: [],
    messages: [],
    errors: [],
    editor: undefined,
    views: {},
    listeners: { selection: [], editor: [] },
  };
  class Position {
    constructor(line, character) {
      Object.assign(this, { line, character });
    }
  }
  class Range {
    constructor(start, end) {
      Object.assign(this, { start, end });
    }
  }
  const Uri = {
    file: (fsPath) => ({ fsPath, scheme: 'file', toString: () => `file://${fsPath}` }),
    joinPath: (base, ...parts) => Uri.file(path.join(base.fsPath, ...parts)),
  };
  const folder = { uri: Uri.file(workspace), name: 'repo', index: 0 };
  const webview = (sink) => {
    let receive;
    return {
      html: '',
      options: {},
      cspSource: 'vscode-resource:',
      asWebviewUri: (uri) => ({ toString: () => `vscode-resource:${uri.fsPath}` }),
      onDidReceiveMessage(listener) {
        receive = listener;
        return { dispose() {} };
      },
      postMessage: async (message) => sink.push(message),
      send: (message) => receive(message),
    };
  };
  const vscode = {
    Position,
    Range,
    Uri,
    ViewColumn: { One: 1, Beside: -2 },
    commands: {
      registerCommand(id, run) {
        state.commands[id] = run;
        return { dispose() {} };
      },
    },
    workspace: {
      workspaceFolders: [folder],
      getWorkspaceFolder: (uri) => (uri.fsPath.startsWith(workspace) ? folder : undefined),
      getConfiguration: () => ({
        get: (key, fallback) =>
          ({ serverUrl, command: 'deepthought-graph-missing', repository: '' })[key] ?? fallback,
      }),
    },
    window: {
      get activeTextEditor() {
        return state.editor;
      },
      createOutputChannel: () => ({ append() {}, appendLine() {}, show() {}, dispose() {} }),
      showErrorMessage: (text) => state.errors.push(text),
      showWarningMessage: (text) => state.errors.push(text),
      showInformationMessage: (text) => state.errors.push(text),
      showTextDocument: async (uri, options) => state.shown.push({ path: uri.fsPath, line: options.selection.start.line }),
      registerWebviewViewProvider(id, provider) {
        state.views[id] = provider;
        return { dispose() {} };
      },
      onDidChangeTextEditorSelection(listener) {
        state.listeners.selection.push(listener);
        return { dispose() {} };
      },
      onDidChangeActiveTextEditor(listener) {
        state.listeners.editor.push(listener);
        return { dispose() {} };
      },
      /** Show a Lens view the way VS Code does when the person opens it. */
      openView(id) {
        const messages = [];
        const view = {
          visible: true,
          messages,
          webview: webview(messages),
          onDidChangeVisibility() {
            return { dispose() {} };
          },
          onDidDispose() {
            return { dispose() {} };
          },
        };
        state.views[id].resolveWebviewView(view);
        return view;
      },
      createWebviewPanel(viewType, title, column, options) {
        let receive;
        const panel = {
          viewType,
          title,
          options,
          visible: true,
          revealed: 0,
          webview: {
            html: '',
            cspSource: 'vscode-resource:',
            asWebviewUri: (uri) => ({ toString: () => `vscode-resource:${uri.fsPath}` }),
            onDidReceiveMessage(listener) {
              receive = listener;
              return { dispose() {} };
            },
            postMessage: async (message) => state.messages.push(message),
          },
          reveal() {
            panel.revealed += 1;
          },
          onDidDispose() {
            return { dispose() {} };
          },
          send: (message) => receive(message),
        };
        state.panels.push(panel);
        return panel;
      },
    },
  };
  return { vscode, state };
}

function fakeService() {
  const requests = [];
  const server = http.createServer((request, response) => {
    requests.push(request.url);
    const url = new URL(request.url, 'http://x');
    const send = (status, body) => {
      response.writeHead(status, { 'Content-Type': 'application/json' });
      response.end(JSON.stringify(body));
    };
    if (url.pathname === '/api/repositories') {
      return send(200, { repositories: [{ repo_url: 'shop', snapshot_id: 'rev-1' }] });
    }
    if (url.pathname === '/api/locate') {
      if (url.searchParams.get('path') !== 'svc/app.py') return send(400, { error: 'not in the map' });
      return send(200, { component: 'shop::svc::component', path: 'svc/app.py', box: `decl@${url.searchParams.get('line')}` });
    }
    return send(404, { error: 'no such endpoint' });
  });
  return new Promise((resolve) =>
    server.listen(0, '127.0.0.1', () => resolve({ server, requests, url: `http://127.0.0.1:${server.address().port}` })),
  );
}

/** A fresh copy of the built extension, bound to a stand-in VS Code API. */
function load(vscode, t) {
  const resolve = Module._resolveFilename;
  Module._resolveFilename = function (request, ...rest) {
    return request === 'vscode' ? 'vscode' : resolve.call(this, request, ...rest);
  };
  require.cache.vscode = { id: 'vscode', filename: 'vscode', loaded: true, exports: vscode };
  t.after(() => (Module._resolveFilename = resolve));
  const file = path.join(__dirname, '..', 'out', 'extension.js');
  delete require.cache[file];
  return require(file);
}

async function settle() {
  for (let i = 0; i < 20; i += 1) await new Promise((resolve) => setImmediate(resolve));
}

test('the extension opens the map, relays requests and opens code', async (t) => {
  const service = await fakeService();
  t.after(() => service.server.close());
  const workspace = fs.mkdtempSync(path.join(os.tmpdir(), 'dt-ext-'));
  fs.mkdirSync(path.join(workspace, 'svc'));
  fs.writeFileSync(path.join(workspace, 'svc', 'app.py'), 'x = 1\n');
  const { vscode, state } = fakeVscode(workspace, `${service.url}/`);

  const extension = load(vscode, t);

  const context = { subscriptions: [], extensionUri: vscode.Uri.file(path.join(__dirname, '..')) };
  extension.activate(context);
  assert.deepEqual(Object.keys(state.commands).sort(), [
    'deepthought.openMap',
    'deepthought.refreshLens',
    'deepthought.showHere',
  ]);
  const views = require('../package.json').contributes.views.explorer.map((v) => v.id);
  assert.deepEqual(views, Object.keys(state.views));
  const declared = require('../package.json').contributes.commands.map((c) => c.command).sort();
  assert.deepEqual(declared, Object.keys(state.commands).sort());

  // Open the map: one panel whose page loads the bundle under a strict policy.
  await state.commands['deepthought.openMap']();
  assert.deepEqual(state.errors, []);
  assert.equal(state.panels.length, 1);
  const [panel] = state.panels;
  assert.equal(panel.options.enableScripts, true);
  const html = panel.webview.html;
  assert.match(html, /default-src 'none'/);
  assert.match(html, /worker-src blob:/);
  assert.doesNotMatch(html, /connect-src/);
  const nonce = html.match(/nonce-([a-z0-9]+)/)[1];
  assert.match(html, new RegExp(`<script type="module" nonce="${nonce}" src="vscode-resource:[^"]+/media/main.js"`));
  assert.match(html, /href="vscode-resource:[^"]+\/media\/main.css"/);
  assert.match(html, /data-hash=""/);

  // The page's requests go through the extension; only /api/ paths are relayed.
  await panel.send({ type: 'request', id: 7, url: '/api/repositories' });
  await panel.send({ type: 'request', id: 8, url: '/api/nowhere' });
  await panel.send({ type: 'request', id: 9, url: 'http://elsewhere/api/x' });
  await settle();
  assert.deepEqual(
    state.messages.map((m) => [m.type, m.id, m.ok, m.status]),
    [
      ['response', 7, true, 200],
      ['response', 8, false, 404],
    ],
  );
  assert.equal(state.messages[0].body.repositories[0].repo_url, 'shop');
  assert.ok(!service.requests.some((r) => r.includes('elsewhere')));

  // File links open an editor at the line; paths outside the workspace warn.
  await panel.send({ type: 'open', path: 'svc/app.py', line: 12 });
  await panel.send({ type: 'open', path: 'gone.py', line: 1 });
  await settle();
  assert.deepEqual(state.shown, [{ path: path.join(workspace, 'svc', 'app.py'), line: 11 }]);
  assert.match(state.errors.pop(), /gone.py is not in this workspace/);

  // Show the code under the cursor: the open panel moves to its place.
  state.editor = {
    document: { uri: vscode.Uri.file(path.join(workspace, 'svc', 'app.py')) },
    selection: { active: { line: 4 } },
  };
  state.messages.length = 0;
  await state.commands['deepthought.showHere']();
  await settle();
  assert.equal(state.panels.length, 1);
  assert.equal(panel.revealed, 1);
  const [reveal] = state.messages;
  assert.equal(reveal.type, 'reveal');
  assert.deepEqual(Object.fromEntries(new URLSearchParams(reveal.hash)), {
    repo: 'shop',
    snapshot: 'rev-1',
    component: 'shop::svc::component',
    path: 'svc/app.py',
    box: 'decl@5',
  });

  // A file the map does not hold says so and still opens the map.
  state.editor.document.uri = vscode.Uri.file(path.join(workspace, 'other.py'));
  await state.commands['deepthought.showHere']();
  await settle();
  assert.match(state.errors.pop(), /not in the map/);
  extension.deactivate();
});

test('the Lens follows the cursor once it rests and opens the map', async (t) => {
  const service = await fakeService();
  t.after(() => service.server.close());
  const workspace = fs.mkdtempSync(path.join(os.tmpdir(), 'dt-lens-'));
  fs.mkdirSync(path.join(workspace, 'svc'));
  fs.writeFileSync(path.join(workspace, 'svc', 'app.py'), 'x = 1\n');
  const { vscode, state } = fakeVscode(workspace, `${service.url}/`);
  const extension = load(vscode, t);
  extension.activate({ subscriptions: [], extensionUri: vscode.Uri.file(path.join(__dirname, '..')) });

  const view = vscode.window.openView('deepthought.lens');
  assert.equal(view.webview.options.enableScripts, true);
  assert.match(view.webview.html, /data-mode="lens"/);
  assert.match(view.webview.html, /default-src 'none'/);

  // No editor yet: the page is told nothing.
  await view.webview.send({ type: 'ready' });
  await settle();
  assert.deepEqual(view.messages, []);

  state.editor = {
    document: { uri: vscode.Uri.file(path.join(workspace, 'svc', 'app.py')) },
    selection: { active: { line: 2 } },
  };
  await view.webview.send({ type: 'ready' });
  await settle();
  assert.deepEqual(view.messages.pop(), {
    type: 'cursor',
    repo: 'shop',
    snapshot: 'rev-1',
    path: 'svc/app.py',
    line: 3,
  });

  // Moving the cursor waits for it to rest, and an unchanged place is not re-sent.
  state.editor.selection.active.line = 9;
  state.listeners.selection.forEach((listener) => listener());
  state.listeners.selection.forEach((listener) => listener());
  await settle();
  assert.equal(view.messages.length, 0);
  await new Promise((resolve) => setTimeout(resolve, 450));
  await settle();
  assert.deepEqual(
    view.messages.map((m) => [m.type, m.line]),
    [['cursor', 10]],
  );
  state.listeners.selection.forEach((listener) => listener());
  await new Promise((resolve) => setTimeout(resolve, 450));
  await settle();
  assert.equal(view.messages.length, 1);

  // The page's reads go through the extension, and "Show on map" opens the panel.
  await view.webview.send({ type: 'request', id: 3, url: '/api/repositories' });
  await settle();
  assert.equal(view.messages.pop().status, 200);
  await view.webview.send({ type: 'map', hash: 'repo=shop&snapshot=rev-1&component=c' });
  await settle();
  assert.equal(state.panels.length, 1);
  assert.match(state.panels[0].webview.html, /data-hash="repo=shop&amp;snapshot=rev-1&amp;component=c"/);
  assert.match(state.panels[0].webview.html, /data-mode="map"/);
  extension.deactivate();
});

test('the open map follows the cursor to code it holds', async (t) => {
  const service = await fakeService();
  t.after(() => service.server.close());
  const workspace = fs.mkdtempSync(path.join(os.tmpdir(), 'dt-follow-'));
  fs.mkdirSync(path.join(workspace, 'svc'));
  fs.writeFileSync(path.join(workspace, 'svc', 'app.py'), 'x = 1\n');
  fs.writeFileSync(path.join(workspace, 'other.py'), 'y = 1\n');
  const { vscode, state } = fakeVscode(workspace, `${service.url}/`);
  const extension = load(vscode, t);
  extension.activate({ subscriptions: [], extensionUri: vscode.Uri.file(path.join(__dirname, '..')) });
  const move = async (file, line) => {
    state.editor = { document: { uri: vscode.Uri.file(path.join(workspace, file)) }, selection: { active: { line } } };
    state.listeners.selection.forEach((listener) => listener());
    await new Promise((resolve) => setTimeout(resolve, 600));
    await settle();
  };

  // With no map open, moving the cursor sends nothing.
  await move('svc/app.py', 1);
  assert.equal(state.messages.length, 0);

  await state.commands['deepthought.openMap']();
  await settle();
  await move('svc/app.py', 6);
  assert.deepEqual(state.messages.pop(), {
    type: 'reveal',
    hash: 'repo=shop&snapshot=rev-1&component=shop%3A%3Asvc%3A%3Acomponent&path=svc%2Fapp.py&box=decl%407',
  });
  // The same place is not sent again, and code outside the map leaves it be.
  await move('svc/app.py', 6);
  await move('other.py', 0);
  assert.equal(state.messages.length, 0);
  assert.deepEqual(state.errors, []);
  extension.deactivate();
});
