import { useEffect, useState, type ReactNode } from 'react';
import type { GraphClient } from './client';
import type { WorkspaceState } from './view';

const POLL_MS = 2000;

export interface OpenWorkspaceProps {
  client: GraphClient;
  /** The host's workspace folder, as a path on the machine the viewer runs on. */
  path: string;
  /** What to show once the workspace's system is in the graph. */
  children(repo: string): ReactNode;
}

/**
 * The host's open workspace, shown as its system: the viewer names the
 * repository the folder is and, the first time, indexes it while this says
 * so. A failed index shows why, with a button to try again.
 */
export function OpenWorkspace({ client, path, children }: OpenWorkspaceProps) {
  const [state, setState] = useState<WorkspaceState | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [tries, setTries] = useState(0);
  useEffect(() => {
    let live = true;
    let timer = 0;
    const ask = (retry: boolean) =>
      client
        .workspace(path, retry)
        .then((s) => {
          if (!live) return;
          setError(null);
          setState(s);
          if (s.state === 'indexing') timer = window.setTimeout(() => ask(false), POLL_MS);
        })
        .catch((e: Error) => live && setError(e.message));
    ask(tries > 0);
    return () => {
      live = false;
      window.clearTimeout(timer);
    };
  }, [client, path, tries]);
  if (error) return <p className="dt-error dt-center">{error}</p>;
  if (!state) return <p className="dt-muted dt-center">Opening {path.split('/').pop()}…</p>;
  if (state.state === 'ready') return <>{children(state.repo)}</>;
  if (state.state === 'failed')
    return (
      <div className="dt-center">
        <div>
          <p className="dt-error">{state.repo} could not be indexed: {state.error}</p>
          <button type="button" className="dt-linkbtn" onClick={() => setTries((n) => n + 1)}>
            Try again
          </button>
        </div>
      </div>
    );
  return (
    <p className="dt-muted dt-center">
      Indexing {state.repo} for the first time. The picture opens when it is done; a large system can take a few minutes.
    </p>
  );
}
