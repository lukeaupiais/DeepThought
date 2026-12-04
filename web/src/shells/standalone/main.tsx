import '@xyflow/react/dist/style.css';
import '../../core/styles.css';
import ELK from 'elkjs/lib/elk-api';
import elkWorkerUrl from 'elkjs/lib/elk-worker.min.js?url';
import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { App, HttpGraphClient, type HostBridge } from '../../core';

/**
 * The standalone shell: a browser tab served by `deepthought-graph view`.
 * A browser cannot open files, so code places show as paths, or as editor
 * links when an editor link template is set, for example
 * `vscode://file/home/me/repo/{path}:{line}` (stored in this browser only).
 */
const EDITOR_KEY = 'deepthought.viewer.editorLink';
const params = new URLSearchParams(window.location.search);
if (params.has('editor')) window.localStorage.setItem(EDITOR_KEY, params.get('editor') ?? '');
const template = window.localStorage.getItem(EDITOR_KEY) || '';

const bridge: HostBridge = {
  canOpenFiles: template.includes('{path}'),
  openFile(path, line) {
    const url = template.replace('{path}', path).replace('{line}', String(line ?? 1));
    window.open(url, '_blank', 'noopener');
  },
  storage: window.localStorage,
};

// Layout runs in a background worker, so a large map never freezes the page.
const elk = new ELK({ workerUrl: elkWorkerUrl });

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <App client={new HttpGraphClient()} bridge={bridge} elk={elk} />
  </StrictMode>,
);
