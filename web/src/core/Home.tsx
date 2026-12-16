import type { ELK } from 'elkjs/lib/elk-api';
import { useEffect, useMemo, useState } from 'react';
import type { HostBridge } from './bridge';
import type { GraphClient } from './client';
import { CodePane, type CodeSpot } from './CodePane';
import { LiveBar, LiveContext, useLive } from './Live';
import { Panel, repoName } from './Panel';
import { Search, type Jump } from './Search';
import type { Repository } from './view';

export interface HomeProps {
  client: GraphClient;
  bridge: HostBridge;
  elk: ELK;
  /** Where the host's cursor is, if it follows one: the picture follows it. */
  cursor?: { path: string; line: number } | null;
  /** The system to show, when the host knows it (its open workspace). */
  repo?: string;
}

/**
 * The first page of the viewer: one indexed system, drawn from the top
 * level down with the same drawn levels as the side panel beside the code
 * (System, Area, Service, Folder, Code). A wide screen shows the same
 * picture larger, with where it sits in the system and what its middle box
 * does beside it.
 *
 * A host with no editor of its own (a browser tab, the desktop app) gets
 * the code beside the picture instead: opening a file shows it in the code
 * pane, and picking a line there moves the picture to it, as an editor's
 * cursor would.
 */
export function Home({ client, bridge, elk, cursor, repo: given }: HomeProps) {
  const [repos, setRepos] = useState<Repository[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [chosen, setChosen] = useState<string | null>(() => given ?? new URLSearchParams(window.location.search).get('repo'));
  const [wide, setWide] = useState(() => window.innerWidth >= 1000);
  // The code pane (hosts with no editor): what it shows, and the line picked
  // in it that the picture follows, as it would an editor's cursor.
  const [code, setCode] = useState<CodeSpot | null>(null);
  const [follow, setFollow] = useState<CodeSpot | null>(null);
  // Go to anything: Ctrl-K or Cmd-K, or / outside a text field.
  const [searching, setSearching] = useState(false);
  const [jump, setJump] = useState<(Jump & { at: number }) | null>(null);
  useEffect(() => {
    const on = (e: KeyboardEvent) => {
      const typing = e.target instanceof HTMLElement && /^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName);
      if (((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') || (e.key === '/' && !typing)) {
        e.preventDefault();
        setSearching(true);
      }
    };
    window.addEventListener('keydown', on);
    return () => window.removeEventListener('keydown', on);
  }, []);
  const shown = useMemo<HostBridge>(
    () =>
      bridge.canOpenFiles
        ? bridge
        : { canOpenFiles: true, storage: bridge.storage, openFile: (path, line) => setCode({ path, line: line ?? 1 }) },
    [bridge],
  );
  useEffect(() => {
    const on = () => setWide(window.innerWidth >= 1000);
    window.addEventListener('resize', on);
    return () => window.removeEventListener('resize', on);
  }, []);
  const chosenRepo = repos?.length ? (repos.find((r) => r.repo_url === chosen) ?? repos[0]).repo_url : null;
  // With a watched workspace the picture follows each save, in place.
  const live = useLive(client, chosenRepo);
  useEffect(() => {
    client
      .repositories()
      .then(setRepos)
      .catch((e: Error) => setError(e.message));
  }, [client]);
  if (error) return <p className="dt-error dt-center">{error}</p>;
  if (!repos) return <p className="dt-muted dt-center">Loading…</p>;
  if (!repos.length)
    return <p className="dt-muted dt-center">No system has been indexed yet. Run deepthought-graph index on a repository first.</p>;
  const repo = repos.find((r) => r.repo_url === chosen) ?? repos[0];
  const snapshot = live.snapshot ?? repo.snapshot_id;
  const pick = (url: string) => {
    setChosen(url);
    setCode(null);
    setFollow(null);
    setJump(null);
    const params = new URLSearchParams(window.location.search);
    params.set('repo', url);
    window.history.replaceState(null, '', `?${params}`);
  };
  return (
    <div className={['dt-home', wide && 'is-wide', code && 'has-code'].filter(Boolean).join(' ')}>
      <header className="dt-home-top">
        <span className="dt-home-brand">DeepThought</span>
        {repos.length > 1 ? (
          <select aria-label="System" value={repo.repo_url} onChange={(e) => pick(e.target.value)}>
            {repos.map((r) => (
              <option key={r.repo_url} value={r.repo_url}>
                {repoName(r.repo_url)}
              </option>
            ))}
          </select>
        ) : (
          <span className="dt-home-repo">{repoName(repo.repo_url)}</span>
        )}
        <button type="button" className="dt-home-search" onClick={() => setSearching(true)} title="Go to anything (Ctrl-K)">
          Go to… <kbd>Ctrl K</kbd>
        </button>
      </header>
      {searching && (
        <Search
          client={client}
          repo={repo.repo_url}
          snapshot={snapshot}
          onClose={() => setSearching(false)}
          onPick={(to) => {
            setJump({ ...to, at: Date.now() });
            if (to.to === 'code') shown.openFile(to.path, to.line);
          }}
        />
      )}
      <LiveBar live={live} />
      <LiveContext.Provider value={{ snapshot: live.snapshot, marks: live.changes?.marks ?? null, lines: live.changes?.lines ?? null }}>
      <div className="dt-home-body">
        <Panel
          key={live.snapshot ? repo.repo_url : `${repo.repo_url}\n${snapshot}`}
          client={client}
          bridge={shown}
          elk={elk}
          repo={repo.repo_url}
          snapshot={snapshot}
          start={{ level: 'system' }}
          cursor={bridge.canOpenFiles ? cursor : (follow ?? undefined)}
          onCode={bridge.canOpenFiles ? undefined : setCode}
          jump={jump}
          wide={wide}
        />
        {code && (
          <CodePane
            client={client}
            repo={repo.repo_url}
            snapshot={snapshot}
            spot={code}
            onLine={(line) => {
              setCode({ path: code.path, line });
              setFollow({ path: code.path, line });
            }}
            onOpen={(at) => {
              setCode(at);
              setFollow(at);
            }}
            onClose={() => {
              setCode(null);
              setFollow(null);
            }}
          />
        )}
      </div>
      </LiveContext.Provider>
    </div>
  );
}
