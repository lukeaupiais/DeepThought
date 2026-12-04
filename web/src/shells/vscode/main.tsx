import '@xyflow/react/dist/style.css';
import '../../core/styles.css';
import './vscode.css';
import ELK from 'elkjs/lib/elk-api';
import elkWorker from 'elkjs/lib/elk-worker.min.js?raw';
import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { App, HttpGraphClient, type HostBridge, type Transport } from '../../core';

/**
 * The VS Code shell: the core in a webview panel. The extension owns the
 * view service and the editor, so the page talks to both by messages:
 * requests are relayed to the service, file links open editor tabs, and the
 * extension can move the view (for example to the file under the cursor).
 */
interface VsCodeApi {
  postMessage(message: unknown): void;
  getState(): unknown;
  setState(state: unknown): void;
}
declare function acquireVsCodeApi(): VsCodeApi;

type FromExtension =
  | { type: 'response'; id: number; ok: boolean; status: number; body: unknown }
  | { type: 'reveal'; hash: string };

const vscode = acquireVsCodeApi();
const pending = new Map<number, (r: { ok: boolean; status: number; body: unknown }) => void>();
let next = 0;

const transport: Transport = (url) =>
  new Promise((resolve) => {
    const id = ++next;
    pending.set(id, resolve);
    vscode.postMessage({ type: 'request', id, url });
  });

window.addEventListener('message', (event: MessageEvent<FromExtension>) => {
  const message = event.data;
  if (message.type === 'response') {
    pending.get(message.id)?.(message);
    pending.delete(message.id);
  } else if (message.type === 'reveal' && message.hash !== window.location.hash.slice(1)) {
    window.location.hash = message.hash;
  }
});

// The view state lives in the hash; keep it across the panel being hidden.
const saved = (vscode.getState() as { hash?: string } | undefined)?.hash;
const initial = document.body.dataset.hash || saved;
if (initial) window.history.replaceState(null, '', `#${initial}`);
window.addEventListener('hashchange', () => vscode.setState({ hash: window.location.hash.slice(1) }));

const memory = new Map<string, string>();
const bridge: HostBridge = {
  canOpenFiles: true,
  openFile(path, line) {
    vscode.postMessage({ type: 'open', path, line: line ?? null });
  },
  storage: {
    getItem: (key) => memory.get(key) ?? null,
    setItem: (key, value) => void memory.set(key, value),
  },
};

// Layout runs in a worker made from the bundled script, as webviews only
// allow workers from blob URLs.
const workerUrl = URL.createObjectURL(new Blob([elkWorker], { type: 'text/javascript' }));
const elk = new ELK({ workerUrl });

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <App client={new HttpGraphClient('', transport)} bridge={bridge} elk={elk} />
  </StrictMode>,
);
