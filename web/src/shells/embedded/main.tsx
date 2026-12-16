import '../../core/styles.css';
import ELK from 'elkjs/lib/elk-api';
import elkWorkerUrl from 'elkjs/lib/elk-worker.min.js?url';
import { StrictMode, useEffect, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { Home, HttpGraphClient, OpenWorkspace, type HostBridge } from '../../core';

/**
 * The embedded shell: the viewer in a frame of another app, such as an
 * editor or a code page in a web app. The page that frames it is the host,
 * and the two talk by window messages, so any app can host the viewer
 * without code of its own in DeepThought:
 *
 * - the viewer sends `{type: 'deepthought.openFile', path, line}` when a
 *   place in the code is clicked;
 * - the host sends `{type: 'deepthought.cursor', path, line}` when its
 *   cursor moves, and the picture follows it.
 *
 * `?host=ORIGIN` names the framing page's origin. Messages go only to it and
 * are taken only from it; without it the viewer shows paths and follows
 * nothing. `?repo=` picks the system when several are indexed.
 * `?workspace=DIR` names the host's open folder instead: the viewer shows
 * the repository it is, indexing it the first time (`view --workspaces`).
 */
type Cursor = { path: string; line: number };

const params = new URLSearchParams(window.location.search);
const host = params.get('host');
const framed = Boolean(host) && window.parent !== window;
const workspace = params.get('workspace');

const memory = new Map<string, string>();
const bridge: HostBridge = {
  canOpenFiles: framed,
  openFile(path, line) {
    if (framed) window.parent.postMessage({ type: 'deepthought.openFile', path, line: line ?? null }, host!);
  },
  // A framed page may have no storage of its own (third-party storage blocked).
  storage: {
    getItem: (key) => {
      try {
        return window.localStorage.getItem(key);
      } catch {
        return memory.get(key) ?? null;
      }
    },
    setItem: (key, value) => {
      try {
        window.localStorage.setItem(key, value);
      } catch {
        memory.set(key, value);
      }
    },
  },
};

const client = new HttpGraphClient();
// Layout runs in a background worker, so a large map never freezes the host.
const elk = new ELK({ workerUrl: elkWorkerUrl });

function Embedded() {
  const [cursor, setCursor] = useState<Cursor | null>(null);
  useEffect(() => {
    if (!framed) return;
    const listen = (event: MessageEvent) => {
      const message = event.data;
      if (event.source !== window.parent || event.origin !== host) return;
      if (message?.type !== 'deepthought.cursor' || typeof message.path !== 'string') return;
      setCursor({ path: message.path, line: Number(message.line) || 1 });
    };
    window.addEventListener('message', listen);
    window.parent.postMessage({ type: 'deepthought.ready' }, host!);
    return () => window.removeEventListener('message', listen);
  }, []);
  const home = (repo?: string) => <Home client={client} bridge={bridge} elk={elk} cursor={framed ? cursor : undefined} repo={repo} />;
  return workspace ? (
    <OpenWorkspace client={client} path={workspace}>
      {(repo) => home(repo)}
    </OpenWorkspace>
  ) : (
    home()
  );
}

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <Embedded />
  </StrictMode>,
);
