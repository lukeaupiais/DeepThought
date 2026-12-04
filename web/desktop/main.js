// The DeepThought viewer as a desktop window. It starts its own view service
// (`deepthought-graph view` on a free loopback port), shows the viewer it
// serves, and stops the service when the window closes. The page runs with
// no Node access; only editor links (vscode://, file://, ...) leave the
// window, through the system's handler.
const { app, BrowserWindow, dialog, shell } = require('electron');
const { spawn } = require('node:child_process');
const path = require('node:path');

const READY = /DeepThought viewer at (http:\/\/(?:127\.0\.0\.1|localhost|\[::1\]):\d+\/)/;
// Schemes a page link may hand to the system: editors and local files.
const EXTERNAL = /^(vscode|vscode-insiders|cursor|idea|jetbrains|file):/;

function options(argv) {
  const out = {
    command: process.env.DEEPTHOUGHT_GRAPH || 'deepthought-graph',
    plans: process.env.DEEPTHOUGHT_PLANS || null,
    url: process.env.DEEPTHOUGHT_VIEW_URL || null,
  };
  for (let i = 0; i < argv.length; i += 1) {
    if (argv[i] === '--plans' && argv[i + 1]) out.plans = path.resolve(argv[(i += 1)]);
    else if (argv[i] === '--url' && argv[i + 1]) out.url = argv[(i += 1)];
    else if (argv[i] === '--command' && argv[i + 1]) out.command = argv[(i += 1)];
  }
  return out;
}

/** Start the view service; resolves with the URL it prints when ready. */
function startService({ command, plans }) {
  const args = ['view', '--port', '0'];
  if (plans) args.push('--plans', plans);
  const child = spawn(command, args, { env: process.env, stdio: ['ignore', 'pipe', 'pipe'] });
  let log = '';
  const url = new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error(`no answer from ${command} after 30 s\n${log}`)), 30000);
    child.stderr.on('data', (chunk) => {
      log += chunk;
      const found = READY.exec(log);
      if (found) {
        clearTimeout(timer);
        resolve(found[1]);
      }
    });
    child.stdout.on('data', (chunk) => (log += chunk));
    child.on('error', (error) => {
      clearTimeout(timer);
      reject(new Error(`could not start ${command}: ${error.message}`));
    });
    child.on('exit', (code) => {
      clearTimeout(timer);
      reject(new Error(`${command} stopped (exit ${code})\n${log}`));
    });
  });
  return { child, url };
}

function openWindow(url) {
  const window = new BrowserWindow({
    width: 1440,
    height: 900,
    title: 'DeepThought',
    webPreferences: { contextIsolation: true, sandbox: true, nodeIntegration: false },
  });
  const origin = new URL(url).origin;
  window.webContents.setWindowOpenHandler(({ url: target }) => {
    if (EXTERNAL.test(target)) void shell.openExternal(target);
    return { action: 'deny' };
  });
  window.webContents.on('will-navigate', (event, target) => {
    if (new URL(target).origin !== origin) event.preventDefault();
  });
  void window.loadURL(url);
  return window;
}

let service;

async function main() {
  app.on('window-all-closed', () => app.quit());
  app.on('quit', () => service?.child.kill());
  await app.whenReady();
  const settings = options(process.argv.slice(app.isPackaged ? 1 : 2));
  let url = settings.url;
  if (!url) {
    try {
      service = startService(settings);
      url = await service.url;
    } catch (error) {
      dialog.showErrorBox(
        'DeepThought could not start its view service',
        `${error.message}\n\nInstall the deepthought-graph command (or set DEEPTHOUGHT_GRAPH) ` +
          'and the DEEPTHOUGHT_NEO4J_* settings, then start again.',
      );
      app.exit(1);
      return;
    }
  }
  openWindow(url);
}

// Under Electron, start; under plain Node (the tests), `electron` is only a path.
if (process.versions.electron && app) void main();
module.exports = { options, startService, READY, EXTERNAL };
