import type { ELK } from 'elkjs/lib/elk-api';
import { useEffect, useState } from 'react';
import type { HostBridge } from './bridge';
import type { GraphClient } from './client';
import { MainMap } from './MainMap';
import { Panel, type Spot } from './Panel';
import type { DrawnBox, Repository } from './view';

export interface HomeProps {
  client: GraphClient;
  bridge: HostBridge;
  elk: ELK;
}

/** A repository by the name people call it: the last part of its address. */
function repoName(url: string): string {
  return url.replace(/\/+$/, '').split('/').pop() || url;
}

/**
 * The first page of the viewer: one indexed system, drawn from the top
 * level down. The same drawn levels as the side panel beside the code
 * (System, Area, Service, Folder, Code); clicking a box goes one level in.
 */
/** Where the panel opens for a box picked on the map: an area, or a service with its area. */
function startFor(box: DrawnBox | null): Spot {
  if (!box) return { level: 'system' };
  if (box.group === 'area') return { level: 'area', area: box.id };
  return { level: 'service', component: box.open?.component ?? box.id, drawn: box.id, area: box.area };
}

export function Home({ client, bridge, elk }: HomeProps) {
  const [repos, setRepos] = useState<Repository[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [chosen, setChosen] = useState<string | null>(() => new URLSearchParams(window.location.search).get('repo'));
  // A wide screen shows the main map with the panel beside it; a phone shows the panel.
  const [wide, setWide] = useState(() => window.innerWidth >= 1000);
  const [picked, setPicked] = useState<DrawnBox | null>(null);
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
    setPicked(null);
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
      <div className={wide ? 'dt-home-wide' : undefined}>
        {wide && (
          <MainMap
            client={client}
            elk={elk}
            repo={repo.repo_url}
            snapshot={repo.snapshot_id}
            selected={picked?.id ?? null}
            onPick={setPicked}
          />
        )}
        <Panel
          key={`${repo.repo_url}\n${repo.snapshot_id}\n${picked?.id ?? ''}`}
          client={client}
          bridge={bridge}
          elk={elk}
          repo={repo.repo_url}
          snapshot={repo.snapshot_id}
          start={startFor(picked)}
        />
      </div>
    </div>
  );
}
