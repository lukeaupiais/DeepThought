import { ReactFlowProvider } from '@xyflow/react';
import type { ELK } from 'elkjs/lib/elk-api';
import { useEffect, useMemo, useState } from 'react';
import type { HostBridge } from './bridge';
import { Canvas, DASH } from './Canvas';
import type { GraphClient } from './client';
import { BoxInspector, LineInspector } from './Inspector';
import { defaultFilters, layout, visible, type Filters, type Placed } from './layout';
import { EVIDENCE_WORDS, type Repository, type ServiceMap } from './view';

export interface AppProps {
  client: GraphClient;
  bridge: HostBridge;
  elk: ELK;
}

interface Place {
  repo?: string;
  snapshot?: string;
  box?: string;
  line?: string;
}

/** View state lives in the URL hash, so a link opens exactly this view. */
function readHash(): Place {
  const params = new URLSearchParams(window.location.hash.slice(1));
  return Object.fromEntries([...params.entries()].filter(([, v]) => v)) as Place;
}

function writeHash(place: Place) {
  const params = new URLSearchParams();
  for (const [k, v] of Object.entries(place)) if (v) params.set(k, v);
  const next = `#${params.toString()}`;
  if (window.location.hash !== next) window.history.replaceState(null, '', next);
}

const KIND_WORDS: Record<string, string> = {
  USES_CONTRACT_OF: 'uses a contract',
  REQUIRES: 'manifest dependency',
  DEPLOYS: 'deploys',
  SELECTS: 'routes to',
  CONNECTS_TO: 'connects to (config)',
};

export function App({ client, bridge, elk }: AppProps) {
  const [place, setPlace] = useState<Place>(readHash);
  const [repos, setRepos] = useState<Repository[] | null>(null);
  const [map, setMap] = useState<ServiceMap | null>(null);
  const [filters, setFilters] = useState<Filters | null>(null);
  const [placed, setPlaced] = useState<Placed | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => writeHash(place), [place]);

  useEffect(() => {
    // A pasted or edited link moves the view without a reload.
    const follow = () => setPlace(readHash());
    window.addEventListener('hashchange', follow);
    return () => window.removeEventListener('hashchange', follow);
  }, []);

  useEffect(() => {
    client
      .repositories()
      .then((found) => {
        setRepos(found);
        setPlace((p) =>
          p.repo || !found.length ? p : { repo: found[0].repo_url, snapshot: found[0].snapshot_id },
        );
      })
      .catch((e: Error) => setError(e.message));
  }, [client]);

  useEffect(() => {
    if (!place.repo || !place.snapshot) return;
    setMap(null);
    setPlaced(null);
    setError(null);
    client
      .serviceMap(place.repo, place.snapshot)
      .then((m) => {
        setMap(m);
        setFilters(defaultFilters(m));
      })
      .catch((e: Error) => setError(e.message));
  }, [client, place.repo, place.snapshot]);

  const shown = useMemo(() => (map && filters ? visible(map, filters) : null), [map, filters]);

  useEffect(() => {
    if (!shown) return;
    let live = true;
    layout(elk, shown.boxes, shown.lines)
      .then((p) => live && setPlaced(p))
      .catch((e: Error) => live && setError(`Layout failed: ${e.message}`));
    return () => {
      live = false;
    };
  }, [elk, shown]);

  const names = useMemo(() => new Map(map?.boxes.map((b) => [b.id, b.name]) ?? []), [map]);
  const box = map?.boxes.find((b) => b.id === place.box);
  const line = map?.lines.find((l) => l.id === place.line);

  const toggle = (set: Set<string>, value: string) => {
    const next = new Set(set);
    if (next.has(value)) next.delete(value);
    else next.add(value);
    return next;
  };

  return (
    <div className="dt-app">
      <header className="dt-bar">
        <strong className="dt-title">Service map</strong>
        <select
          aria-label="Repository"
          value={place.repo && place.snapshot ? `${place.repo}\n${place.snapshot}` : ''}
          onChange={(e) => {
            const [repo, snapshot] = e.target.value.split('\n');
            setPlace({ repo, snapshot });
          }}
        >
          {!repos?.length && <option value="">{repos ? 'No analysed repositories' : 'Loading…'}</option>}
          {repos?.map((r) => (
            <option key={r.repo_url} value={`${r.repo_url}\n${r.snapshot_id}`}>
              {r.repo_url}
            </option>
          ))}
        </select>
        {map && filters && (
          <>
            <fieldset className="dt-filter">
              <legend>Lines</legend>
              {[...new Set(map.lines.map((l) => l.kind))].sort().map((kind) => (
                <label key={kind}>
                  <input
                    type="checkbox"
                    checked={filters.kinds.has(kind)}
                    onChange={() => setFilters({ ...filters, kinds: toggle(filters.kinds, kind) })}
                  />
                  {KIND_WORDS[kind] ?? kind}
                </label>
              ))}
            </fieldset>
            <fieldset className="dt-filter">
              <legend>Evidence</legend>
              {['resolved', 'pattern_matched', 'name_matched'].map((type) => (
                <label key={type}>
                  <input
                    type="checkbox"
                    checked={filters.evidence.has(type)}
                    onChange={() => setFilters({ ...filters, evidence: toggle(filters.evidence, type) })}
                  />
                  <svg width="26" height="8" aria-hidden="true">
                    <line x1="0" y1="4" x2="26" y2="4" className="dt-legend-line" strokeDasharray={DASH[type]} />
                  </svg>
                  {EVIDENCE_WORDS[type]}
                </label>
              ))}
            </fieldset>
            <label className="dt-filter">
              <input
                type="checkbox"
                checked={filters.unlinked}
                onChange={() => setFilters({ ...filters, unlinked: !filters.unlinked })}
              />
              boxes with no lines ({map.summary.unconnected_boxes})
            </label>
          </>
        )}
        <span className="dt-grow" />
        {map && shown && (
          <span className="dt-muted dt-small">
            {shown.boxes.length} of {map.boxes.length} boxes · {shown.lines.length} of {map.lines.length} lines ·
            snapshot {map.snapshot_id.slice(0, 12)}
          </span>
        )}
      </header>
      <main className="dt-main">
        <section className="dt-canvas" aria-label="Service map">
          {error && <div className="dt-error dt-center">{error}</div>}
          {!error && !placed && <div className="dt-muted dt-center">Drawing the service map…</div>}
          {!error && placed && shown && shown.boxes.length === 0 && (
            <div className="dt-muted dt-center">
              No components to show. The map draws what build manifests and deploy files declare.
            </div>
          )}
          {placed && shown && shown.boxes.length > 0 && (
            <ReactFlowProvider>
              <Canvas
                boxes={shown.boxes}
                lines={shown.lines}
                placed={placed}
                selected={{ box: place.box, line: place.line }}
                onSelectBox={(id) => setPlace((p) => ({ ...p, box: id, line: undefined }))}
                onSelectLine={(id) => setPlace((p) => ({ ...p, line: id }))}
              />
            </ReactFlowProvider>
          )}
        </section>
        <aside className="dt-inspector" aria-label="Details">
          {line && place.repo && place.snapshot ? (
            <LineInspector
              line={line}
              names={names}
              client={client}
              bridge={bridge}
              repo={place.repo}
              snapshot={place.snapshot}
            />
          ) : box && map ? (
            <BoxInspector
              box={box}
              lines={shown?.lines ?? []}
              names={names}
              bridge={bridge}
              onSelectLine={(id) => setPlace((p) => ({ ...p, line: id }))}
            />
          ) : (
            <div className="dt-inspector-body dt-muted">
              <p>Click a box to see what it uses and what uses it. Click a line to see the code that proves it.</p>
              {map && <p className="dt-small">{map.reading}</p>}
            </div>
          )}
        </aside>
      </main>
    </div>
  );
}
