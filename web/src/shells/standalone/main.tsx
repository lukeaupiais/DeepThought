import '@xyflow/react/dist/style.css';
import '../../core/styles.css';
import ELK from 'elkjs/lib/elk-api';
import elkWorkerUrl from 'elkjs/lib/elk-worker.min.js?url';
import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { App, Home, HttpGraphClient, Panel, type HostBridge } from '../../core';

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

// The first page draws the system from the top level down (Home).
// ?panel&repo=&snapshot=&path=&line= draws the side panel for that line of
// code on its own, as an editor would beside the code; ?map opens the full
// map of every component and link.
const panel = params.has('panel') && params.get('repo') && params.get('snapshot');
createRoot(document.getElementById('root')!).render(
  <StrictMode>
    {panel ? (
      <div className="dt-panel-page">
        <Panel
          client={new HttpGraphClient()}
          bridge={bridge}
          elk={elk}
          repo={params.get('repo')!}
          snapshot={params.get('snapshot')!}
          cursor={params.get('path') ? { path: params.get('path')!, line: Number(params.get('line') ?? 1) } : null}
        />
      </div>
    ) : params.has('map') ? (
      // The full map of every component and link, for exploring by hand.
      <App client={new HttpGraphClient()} bridge={bridge} elk={elk} />
    ) : (
      <Home client={new HttpGraphClient()} bridge={bridge} elk={elk} />
    )}
  </StrictMode>,
);
