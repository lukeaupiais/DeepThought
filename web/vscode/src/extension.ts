import { spawn, type ChildProcess } from 'node:child_process';
import * as fs from 'node:fs';
import * as path from 'node:path';
import * as vscode from 'vscode';

/**
 * The VS Code host for the DeepThought viewer. It shows the shared viewer
 * core in a webview panel and the Lens in a side view that follows the
 * cursor, relays both pages' requests to a local view service
 * (`deepthought-graph view`, started here when none is running), and opens
 * the code places the pages link to in editor tabs.
 */

let panel: vscode.WebviewPanel | undefined;
let service: ChildProcess | undefined;
let output: vscode.OutputChannel | undefined;

function settings() {
  const config = vscode.workspace.getConfiguration('deepthought.viewer');
  return {
    serverUrl: config.get<string>('serverUrl', 'http://127.0.0.1:8765').replace(/\/+$/, ''),
    command: config.get<string>('command', 'deepthought-graph'),
    repository: config.get<string>('repository', ''),
    plans: config.get<string>('plans', '.deepthought/plans'),
  };
}

async function getJson(url: string, timeoutMs = 30000): Promise<{ ok: boolean; status: number; body: unknown }> {
  const response = await fetch(url, { signal: AbortSignal.timeout(timeoutMs) });
  let body: unknown;
  try {
    body = await response.json();
  } catch {
    body = { error: `the view service answered ${response.status} without JSON` };
  }
  return { ok: response.ok, status: response.status, body };
}

async function answering(serverUrl: string): Promise<boolean> {
  try {
    return (await getJson(`${serverUrl}/api/repositories`, 2000)).ok;
  } catch {
    return false;
  }
}

/** A running view service: the configured one, or one started here. */
async function ensureService(): Promise<string> {
  const { serverUrl, command } = settings();
  if (await answering(serverUrl)) return serverUrl;
  const address = new URL(serverUrl);
  if (!['127.0.0.1', 'localhost'].includes(address.hostname)) {
    throw new Error(`No view service answers at ${serverUrl}.`);
  }
  if (!service || service.exitCode !== null) {
    output ??= vscode.window.createOutputChannel('DeepThought');
    const cwd = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
    const args = ['view', '--port', address.port || '8765'];
    const plans = cwd ? path.resolve(cwd, settings().plans) : undefined;
    if (plans && fs.existsSync(plans)) args.push('--plans', plans);
    service = spawn(command, args, { cwd, env: process.env });
    service.stdout?.on('data', (chunk) => output?.append(String(chunk)));
    service.stderr?.on('data', (chunk) => output?.append(String(chunk)));
    service.on('error', (error) => output?.appendLine(`Could not start ${command}: ${error.message}`));
  }
  for (let waited = 0; waited < 20000; waited += 500) {
    if (await answering(serverUrl)) return serverUrl;
    if (service.exitCode !== null) break;
    await new Promise((resolve) => setTimeout(resolve, 500));
  }
  output?.show(true);
  throw new Error(
    `The view service did not start. Check the DeepThought output, the ` +
      `deepthought.viewer.command setting and the DEEPTHOUGHT_NEO4J_* environment.`,
  );
}

/** The workspace file a repository path names, if one exists. */
function workspaceFile(relative: string): vscode.Uri | undefined {
  for (const folder of vscode.workspace.workspaceFolders ?? []) {
    const candidate = path.join(folder.uri.fsPath, relative);
    if (fs.existsSync(candidate)) return vscode.Uri.file(candidate);
  }
  return undefined;
}

async function openFile(relative: string, line: number | null) {
  const uri = workspaceFile(relative);
  if (!uri) {
    void vscode.window.showWarningMessage(`${relative} is not in this workspace.`);
    return;
  }
  const at = new vscode.Position(Math.max(0, (line ?? 1) - 1), 0);
  await vscode.window.showTextDocument(uri, {
    viewColumn: vscode.ViewColumn.One,
    selection: new vscode.Range(at, at),
    preserveFocus: false,
  });
}

function page(webview: vscode.Webview, media: vscode.Uri, hash: string, mode: 'map' | 'lens' = 'map'): string {
  const asset = (name: string) => webview.asWebviewUri(vscode.Uri.joinPath(media, name)).toString();
  const nonce = Array.from({ length: 24 }, () => Math.floor(Math.random() * 36).toString(36)).join('');
  const csp = [
    "default-src 'none'",
    `script-src 'nonce-${nonce}'`,
    `style-src ${webview.cspSource} 'unsafe-inline'`,
    `img-src ${webview.cspSource} data:`,
    `font-src ${webview.cspSource}`,
    'worker-src blob:',
  ].join('; ');
  const escaped = hash.replace(/&/g, '&amp;').replace(/"/g, '&quot;');
  return `<!doctype html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<meta http-equiv="Content-Security-Policy" content="${csp}" />
<link rel="stylesheet" href="${asset('main.css')}" />
<title>DeepThought system map</title>
</head>
<body data-hash="${escaped}" data-mode="${mode}">
<div id="root"></div>
<script type="module" nonce="${nonce}" src="${asset('main.js')}"></script>
</body>
</html>`;
}

function openPanel(context: vscode.ExtensionContext, serverUrl: string, hash = '') {
  if (panel) {
    panel.reveal(vscode.ViewColumn.Beside);
    if (hash) void panel.webview.postMessage({ type: 'reveal', hash });
    return;
  }
  const media = vscode.Uri.joinPath(context.extensionUri, 'media');
  panel = vscode.window.createWebviewPanel('deepthought.map', 'System map', vscode.ViewColumn.Beside, {
    enableScripts: true,
    retainContextWhenHidden: true,
    localResourceRoots: [media],
  });
  panel.webview.html = page(panel.webview, media, hash);
  const shown = panel.webview;
  panel.webview.onDidReceiveMessage((message) => answer(shown, async () => serverUrl, message));
  panel.onDidDispose(() => (panel = undefined));
}

/** What both pages may ask of the extension: service reads and opening code. */
async function answer(webview: vscode.Webview, server: () => Promise<string>, message: any) {
  if (message?.type === 'request' && typeof message.url === 'string' && message.url.startsWith('/api/')) {
    let reply;
    try {
      reply = await getJson(`${await server()}${message.url}`);
    } catch (error) {
      reply = { ok: false, status: 0, body: { error: `The view service did not answer: ${String(error)}` } };
    }
    void webview.postMessage({ type: 'response', id: message.id, ...reply });
  } else if (message?.type === 'open' && typeof message.path === 'string') {
    await openFile(message.path, typeof message.line === 'number' ? message.line : null);
  }
}

/** The latest snapshot of the configured repository, or the newest one. */
async function repository(serverUrl: string) {
  const { repository: wanted } = settings();
  const { body } = await getJson(`${serverUrl}/api/repositories`);
  const listed = (body as { repositories: { repo_url: string; snapshot_id: string }[] }).repositories;
  const found = wanted ? listed.find((r) => r.repo_url === wanted) : listed[0];
  if (!found) throw new Error(wanted ? `${wanted} has no complete snapshot.` : 'No repository is indexed yet.');
  return found;
}

/** The active editor's file, relative to its workspace folder, and its 1-based line. */
function cursor(editor = vscode.window.activeTextEditor): { path: string; line: number } | undefined {
  if (!editor || editor.document.uri.scheme !== 'file') return undefined;
  const folder = vscode.workspace.getWorkspaceFolder(editor.document.uri);
  if (!folder) return undefined;
  return {
    path: path.relative(folder.uri.fsPath, editor.document.uri.fsPath).split(path.sep).join('/'),
    line: editor.selection.active.line + 1,
  };
}

/**
 * The Lens side view: the code at the cursor with its flow, the contracts
 * it shares with code elsewhere, and its impact. It follows the cursor,
 * waiting until the cursor rests, and "Show on map" opens the map panel
 * at the same place.
 */
class LensView implements vscode.WebviewViewProvider {
  private view: vscode.WebviewView | undefined;
  private timer: ReturnType<typeof setTimeout> | undefined;
  private last = '';

  constructor(private readonly context: vscode.ExtensionContext) {}

  resolveWebviewView(view: vscode.WebviewView) {
    this.view = view;
    const media = vscode.Uri.joinPath(this.context.extensionUri, 'media');
    view.webview.options = { enableScripts: true, localResourceRoots: [media] };
    view.webview.html = page(view.webview, media, '', 'lens');
    view.webview.onDidReceiveMessage(async (message) => {
      if (message?.type === 'map' && typeof message.hash === 'string') {
        try {
          openPanel(this.context, await ensureService(), message.hash);
        } catch (error) {
          void vscode.window.showErrorMessage(error instanceof Error ? error.message : String(error));
        }
      } else if (message?.type === 'ready') {
        this.last = '';
        void this.follow(true);
      } else {
        await answer(view.webview, ensureService, message);
      }
    });
    view.onDidChangeVisibility(() => view.visible && void this.follow(true));
    view.onDidDispose(() => (this.view = undefined));
  }

  /** Read the code at the cursor, after it rests for a moment. */
  schedule() {
    if (!this.view?.visible || !vscode.workspace.getConfiguration('deepthought.lens').get('follow', true)) return;
    clearTimeout(this.timer);
    this.timer = setTimeout(() => void this.follow(false), 350);
  }

  async follow(force: boolean) {
    const view = this.view;
    const at = cursor();
    if (!view || !at) return;
    const key = `${at.path}:${at.line}`;
    if (!force && key === this.last) return;
    this.last = key;
    try {
      const repo = await repository(await ensureService());
      void view.webview.postMessage({ type: 'cursor', repo: repo.repo_url, snapshot: repo.snapshot_id, ...at });
    } catch (error) {
      void view.webview.postMessage({ type: 'problem', text: error instanceof Error ? error.message : String(error) });
    }
  }
}

/** Where the active editor's file and line sit in the map. */
async function here(serverUrl: string, quiet = false): Promise<string> {
  const editor = vscode.window.activeTextEditor;
  const repo = await repository(serverUrl);
  const start = new URLSearchParams({ repo: repo.repo_url, snapshot: repo.snapshot_id });
  if (!editor) return start.toString();
  const folder = vscode.workspace.getWorkspaceFolder(editor.document.uri);
  if (!folder) return start.toString();
  const relative = path.relative(folder.uri.fsPath, editor.document.uri.fsPath).split(path.sep).join('/');
  const query = new URLSearchParams({
    repo: repo.repo_url,
    snapshot: repo.snapshot_id,
    path: relative,
    line: String(editor.selection.active.line + 1),
  });
  const { ok, body } = await getJson(`${serverUrl}/api/locate?${query}`);
  if (!ok) {
    if (quiet) return start.toString();
    void vscode.window.showInformationMessage(
      (body as { error?: string }).error ?? `${relative} is not in the map.`,
    );
    return start.toString();
  }
  const found = body as { component: string; path: string; box: string | null };
  const hash = new URLSearchParams({ ...Object.fromEntries(start), component: found.component, path: found.path });
  if (found.box) hash.set('box', found.box);
  return hash.toString();
}

/**
 * The open map follows the cursor: once the cursor rests in code the map
 * knows, the map shows that code's place, as "Show here on map" would.
 * Nothing moves while the place is the one already shown, or for code the
 * map does not hold, so the map stays where it was left.
 */
class MapFollower {
  private timer: ReturnType<typeof setTimeout> | undefined;
  private shown = '';

  schedule() {
    if (!panel?.visible || !vscode.workspace.getConfiguration('deepthought.map').get('follow', true)) return;
    if (this.timer) clearTimeout(this.timer);
    this.timer = setTimeout(() => void this.follow(), 500);
  }

  async follow() {
    if (!panel || !vscode.window.activeTextEditor) return;
    try {
      const hash = await here(settings().serverUrl, true);
      if (!new URLSearchParams(hash).get('path') || hash === this.shown) return;
      this.shown = hash;
      void panel.webview.postMessage({ type: 'reveal', hash });
    } catch {
      // The service is gone; the next command starts it again.
    }
  }
}

export function activate(context: vscode.ExtensionContext) {
  const run = (action: (serverUrl: string) => Promise<void>) => async () => {
    try {
      await action(await ensureService());
    } catch (error) {
      void vscode.window.showErrorMessage(error instanceof Error ? error.message : String(error));
    }
  };
  const lens = new LensView(context);
  const map = new MapFollower();
  context.subscriptions.push(
    vscode.window.registerWebviewViewProvider('deepthought.lens', lens),
    vscode.window.onDidChangeTextEditorSelection(() => {
      lens.schedule();
      map.schedule();
    }),
    vscode.window.onDidChangeActiveTextEditor(() => {
      lens.schedule();
      map.schedule();
    }),
    vscode.commands.registerCommand('deepthought.refreshLens', () => lens.follow(true)),
    vscode.commands.registerCommand(
      'deepthought.openMap',
      run(async (serverUrl) => openPanel(context, serverUrl)),
    ),
    vscode.commands.registerCommand(
      'deepthought.showHere',
      run(async (serverUrl) => openPanel(context, serverUrl, await here(serverUrl))),
    ),
  );
}

export function deactivate() {
  service?.kill();
  output?.dispose();
}
