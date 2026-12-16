import type { ELK } from 'elkjs/lib/elk-api';
import { useEffect, useState } from 'react';
import type { HostBridge } from './bridge';
import type { GraphClient } from './client';
import { Panel, repoName } from './Panel';
import type { Repository } from './view';

export interface HomeProps {
  client: GraphClient;
  bridge: HostBridge;
  elk: ELK;
  /** Where the host's cursor is, if it follows one: the picture follows it. */
  cursor?: { path: string; line: number } | null;
}

/**
 * The first page of the viewer: one indexed system, drawn from the top
 * level down with the same drawn levels as the side panel beside the code
 * (System, Area, Service, Folder, Code). A wide screen shows the same
 * picture larger, with where it sits in the system and what its middle box
 * does beside it.
 */
export function Home({ client, bridge, elk, cursor }: HomeProps) {
  const [repos, setRepos] = useState<Repository[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [chosen, setChosen] = useState<string | null>(() => new URLSearchParams(window.location.search).get('repo'));
  const [wide, setWide] = useState(() => window.innerWidth >= 1000);
  useEffect(() => {
    const on = () => setWide(window.innerWidth >= 1000);
    window.addEventListener('resize', on);
    return () => window.removeEventListener('resize', on);
  }, []);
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
  const pick = (url: string) => {
    setChosen(url);
    const params = new URLSearchParams(window.location.search);
    params.set('repo', url);
    window.history.replaceState(null, '', `?${params}`);
  };
  return (
    <div className={wide ? 'dt-home is-wide' : 'dt-home'}>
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
      </header>
      <Panel
        key={`${repo.repo_url}\n${repo.snapshot_id}`}
        client={client}
        bridge={bridge}
        elk={elk}
        repo={repo.repo_url}
        snapshot={repo.snapshot_id}
        start={{ level: 'system' }}
        cursor={cursor}
        wide={wide}
      />
    </div>
  );
}
