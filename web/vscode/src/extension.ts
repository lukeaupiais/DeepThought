import { spawn, type ChildProcess } from 'node:child_process';
import * as fs from 'node:fs';
import * as path from 'node:path';
import * as vscode from 'vscode';

/**
 * The VS Code host for the DeepThought viewer. It shows the shared viewer
 * core in a webview panel, relays the page's requests to a local view
 * service (`deepthought-graph view`, started here when none is running),
 * and opens the code places the page links to in editor tabs.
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

function page(webview: vscode.Webview, media: vscode.Uri, hash: string): string {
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
<body data-hash="${escaped}">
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
  panel.webview.onDidReceiveMessage(async (message) => {
    if (message?.type === 'request' && typeof message.url === 'string' && message.url.startsWith('/api/')) {
      let reply;
      try {
        reply = await getJson(`${serverUrl}${message.url}`);
      } catch (error) {
        reply = { ok: false, status: 0, body: { error: `The view service did not answer: ${String(error)}` } };
      }
      void panel?.webview.postMessage({ type: 'response', id: message.id, ...reply });
    } else if (message?.type === 'open' && typeof message.path === 'string') {
      await openFile(message.path, typeof message.line === 'number' ? message.line : null);
    }
  });
  panel.onDidDispose(() => (panel = undefined));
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

/** Where the active editor's file and line sit in the map. */
async function here(serverUrl: string): Promise<string> {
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

export function activate(context: vscode.ExtensionContext) {
  const run = (action: (serverUrl: string) => Promise<void>) => async () => {
    try {
      await action(await ensureService());
    } catch (error) {
      void vscode.window.showErrorMessage(error instanceof Error ? error.message : String(error));
    }
  };
  context.subscriptions.push(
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
