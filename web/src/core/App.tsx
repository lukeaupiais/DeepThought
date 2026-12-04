import { ReactFlowProvider } from '@xyflow/react';
import type { ELK } from 'elkjs/lib/elk-api';
import { useEffect, useMemo, useState } from 'react';
import type { HostBridge } from './bridge';
import { Canvas, DASH } from './Canvas';
import type { GraphClient } from './client';
import { BoxInspector, InsideLineInspector, LineInspector, PlanPanel } from './Inspector';
import { Lens } from './Lens';
import { dependents } from './dependents';
import { groupView, type GroupBox, type GroupedLine } from './groups';
import { defaultFilters, layout, visible, type Filters, type Placed } from './layout';
import {
  EVIDENCE_WORDS,
  boxLabel,
  contractKindWords,
  followsAsField,
  type Box,
  type Opening,
  type PlanFile,
  type Repository,
  type View,
} from './view';

export interface AppProps {
  client: GraphClient;
  bridge: HostBridge;
  elk: ELK;
}

interface Place {
  repo?: string;
  snapshot?: string;
  /** Inside a component: the component, the folder or file, the declaration. */
  component?: string;
  path?: string;
  symbol?: string;
  /** A plan drawn on every view. */
  plan?: string;
  /** "data" for the data-flow view; the service map otherwise. */
  view?: string;
  box?: string;
  line?: string;
  /** The code read in the Lens, as file:line. */
  lens?: string;
  /** Folder groups of a large map drawn as their boxes, comma-separated. */
  expand?: string;
  /** "1": the map shows only what stops working with the selected box. */
  down?: string;
  /** The field or column whose path is drawn, over whatever view was open. */
  field?: string;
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
  CALLS: 'calls',
  TYPES: 'uses types',
  DATA: 'uses data',
  IMPORTS: 'imports',
  CONTRACT: 'contracts',
  WRITES: 'writes',
  READS: 'reads',
  PUBLISHES: 'publishes',
  CONSUMES: 'consumes',
  REQUESTS: 'requests',
  HANDLES: 'handles',
  DEFINES: 'defines',
  USES: 'uses a store',
  COPIES: 'copied to',
  STORED_AS: 'stored as',
  SAME_FIELD: 'generated as',
};

export function App({ client, bridge, elk }: AppProps) {
  const [place, setPlace] = useState<Place>(readHash);
  const [repos, setRepos] = useState<Repository[] | null>(null);
  const [plans, setPlans] = useState<PlanFile[]>([]);
  const [map, setMap] = useState<View | null>(null);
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
    client
      .plans()
      .then(setPlans)
      .catch(() => setPlans([]));
  }, [client]);

  useEffect(() => {
    if (!place.repo || !place.snapshot) return;
    let live = true;
    setMap(null);
    setPlaced(null);
    setError(null);
    const at = { component: place.component, path: place.path, symbol: place.symbol };
    (place.field
      ? client.fieldPath(place.repo, place.snapshot, place.field)
      : place.component
      ? client.inside(place.repo, place.snapshot, at, place.plan)
      : place.view === 'data'
        ? client.dataMap(place.repo, place.snapshot)
        : client.serviceMap(place.repo, place.snapshot, place.plan)
    )
      .then((m) => {
        if (!live) return;
        setMap(m);
        setFilters(defaultFilters(m));
      })
      .catch((e: Error) => live && setError(e.message));
    return () => {
      live = false;
    };
  }, [client, place.repo, place.snapshot, place.component, place.path, place.symbol, place.plan, place.view, place.field]);

  const visibleNow = useMemo(() => (map && filters ? visible(map, filters) : null), [map, filters]);
  const expanded = useMemo(() => new Set((place.expand ?? '').split(',').filter(Boolean)), [place.expand]);
  // A large service map starts as folder groups (see groups.ts).
  const grouped = useMemo(
    () =>
      visibleNow && map?.level === 'services' ? groupView(visibleNow.boxes, visibleNow.lines, expanded) : null,
    [visibleNow, map, expanded],
  );
  const shown = grouped ?? visibleNow;
  const marks = useMemo(() => {
    if (!map?.marks || !grouped?.groupOf.size) return map?.marks;
    const summed: NonNullable<typeof map.marks> = {};
    for (const [id, counts] of Object.entries(map.marks)) {
      const key = grouped.groupOf.get(id) ?? id;
      const into = (summed[key] ??= {});
      for (const [role, n] of Object.entries(counts)) {
        const r = role as keyof typeof counts;
        into[r] = (into[r] ?? 0) + (n ?? 0);
      }
    }
    return summed;
  }, [map, grouped]);

  useEffect(() => {
    if (!shown) return;
    let live = true;
    layout(elk, shown.boxes, shown.lines, marks)
      .then((p) => live && setPlaced(p))
      .catch((e: Error) => live && setError(`Layout failed: ${e.message}`));
    return () => {
      live = false;
    };
  }, [elk, shown, marks]);

  const names = useMemo(
    () => new Map([...(map?.boxes ?? []), ...(shown?.boxes ?? [])].map((b) => [b.id, boxLabel(b)])),
    [map, shown],
  );
  const box = shown?.boxes.find((b) => b.id === place.box) ?? map?.boxes.find((b) => b.id === place.box);
  const allLines = useMemo(() => (shown ? [...shown.lines, ...(grouped?.hidden ?? [])] : []), [shown, grouped]);
  const groupLine = allLines.find((l) => l.id === place.line && 'members' in l) as GroupedLine | undefined;
  const line = groupLine ? undefined : map?.lines.find((l) => l.id === place.line);
  const membersOf = (b: Box) => (b.group === 'folder' ? (b as GroupBox).members : [b.id]);
  // What stops working with the selected box, as the boxes drawn for it.
  const downFocus = useMemo(() => {
    if (!place.down || !box || !map || map.level !== 'services') return null;
    const ids = [...membersOf(box), ...dependents(membersOf(box), map.lines).map((d) => d.id)];
    return new Set(ids.map((id) => grouped?.groupOf.get(id) ?? id));
  }, [place.down, box, map, grouped]);
  const groupKey = (b: Box) => (b.group === 'folder' ? (b as GroupBox).root || '.' : null);
  const expand = (key: string) =>
    setPlace((p) => ({ ...p, box: undefined, line: undefined, expand: [...expanded, key].join(',') }));
  const lensAt = useMemo(() => {
    const m = place.lens?.match(/^(.+):(\d+)$/);
    return m ? { path: m[1], line: Number(m[2]) } : null;
  }, [place.lens]);
  const repo = place.repo;
  const snapshot = place.snapshot;
  const field = place.field;
  const loadField = useMemo(
    () =>
      repo && snapshot && field ? (id: string) => client.fieldEvidence(repo, snapshot, field, id) : undefined,
    [client, repo, snapshot, field],
  );
  const loadData = useMemo(
    () =>
      repo && snapshot ? (id: string) => client.dataEvidence(repo, snapshot, id) : undefined,
    [client, repo, snapshot],
  );
  const contractKinds = useMemo(
    () =>
      [...new Set(map?.boxes.filter((b) => b.components !== undefined).map((b) => b.kind) ?? [])].sort(),
    [map],
  );

  /** The view a box opens into: a component from the service map, or what the box names. */
  const opening = (b: Box): Opening | undefined =>
    b.open ?? (map?.level !== 'inside' && b.group !== 'contract' && b.files > 0 ? { component: b.id } : undefined);
  const open = (to: Opening) =>
    setPlace((p) => ({ repo: p.repo, snapshot: p.snapshot, plan: p.plan, ...to }));

  const toggle = (set: Set<string>, value: string) => {
    const next = new Set(set);
    if (next.has(value)) next.delete(value);
    else next.add(value);
    return next;
  };

  return (
    <div className="dt-app">
      <header className="dt-bar">
        {map?.level === 'field' ? (
          <nav className="dt-trail" aria-label="Where you are">
            <span>
              <button
                type="button"
                onClick={() => setPlace((p) => ({ ...p, field: undefined, box: undefined, line: undefined }))}
              >
                Back
              </button>
              <span className="dt-trail-sep"> ›</span>
            </span>
            <span className="dt-here">
              Path of {map.boxes.find((b) => b.id === map.start)?.name ?? map.start}
            </span>
          </nav>
        ) : map?.level === 'inside' ? (
          <nav className="dt-trail" aria-label="Where you are">
            {map.trail.map((step, i) =>
              i === map.trail.length - 1 ? (
                <span key={i} className="dt-here">
                  {step.name}
                </span>
              ) : (
                <span key={i}>
                  <button type="button" onClick={() => open(step.open)}>
                    {step.name}
                  </button>
                  <span className="dt-trail-sep"> ›</span>
                </span>
              ),
            )}
          </nav>
        ) : (
          <div className="dt-switch" role="group" aria-label="View">
            <button
              type="button"
              aria-pressed={place.view !== 'data'}
              onClick={() => setPlace((p) => ({ repo: p.repo, snapshot: p.snapshot, plan: p.plan }))}
            >
              Service map
            </button>
            <button
              type="button"
              aria-pressed={place.view === 'data'}
              onClick={() => setPlace((p) => ({ repo: p.repo, snapshot: p.snapshot, plan: p.plan, view: 'data' }))}
            >
              Data flow
            </button>
          </div>
        )}
        <select
          aria-label="Repository"
          value={place.repo && place.snapshot ? `${place.repo}\n${place.snapshot}` : ''}
          onChange={(e) => {
            const [repo, snapshot] = e.target.value.split('\n');
            setPlace((p) => ({ repo, snapshot, plan: p.plan, view: p.component ? undefined : p.view }));
          }}
        >
          {!repos?.length && <option value="">{repos ? 'No analysed repositories' : 'Loading…'}</option>}
          {repos?.map((r) => (
            <option key={r.repo_url} value={`${r.repo_url}\n${r.snapshot_id}`}>
              {r.repo_url}
            </option>
          ))}
        </select>
        {plans.length > 0 && (
          <select
            aria-label="Plan"
            value={place.plan ?? ''}
            onChange={(e) => setPlace((p) => ({ ...p, plan: e.target.value || undefined, line: undefined }))}
          >
            <option value="">No plan</option>
            {plans.map((plan) => (
              <option key={plan.name} value={plan.name} disabled={plan.error !== null}>
                {plan.title ?? plan.name}
                {plan.edits ? ` (${plan.edits} edits)` : ''}
                {plan.review ? ' · review of a change' : ''}
              </option>
            ))}
          </select>
        )}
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
            {map.level === 'data' && contractKinds.length > 0 && (
              <fieldset className="dt-filter">
                <legend>Contracts</legend>
                {contractKinds.map((kind) => (
                  <label key={kind}>
                    <input
                      type="checkbox"
                      checked={filters.contractKinds.has(kind)}
                      onChange={() => setFilters({ ...filters, contractKinds: toggle(filters.contractKinds, kind) })}
                    />
                    {contractKindWords(kind)}
                  </label>
                ))}
                <label>
                  <input
                    type="checkbox"
                    checked={filters.onlyShared}
                    onChange={() => setFilters({ ...filters, onlyShared: !filters.onlyShared })}
                  />
                  only shared ({map.boxes.filter((b) => b.shared && filters.contractKinds.has(b.kind)).length})
                </label>
              </fieldset>
            )}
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
        {expanded.size > 0 && (
          <button type="button" className="dt-linkbtn dt-small" onClick={() => setPlace((p) => ({ ...p, expand: undefined }))}>
            close {expanded.size} opened folder{expanded.size === 1 ? '' : 's'}
          </button>
        )}
        {map && shown && (
          <span className="dt-muted dt-small">
            {shown.boxes.length} of {map.boxes.length} boxes · {shown.lines.length} of {map.lines.length} lines ·
            snapshot {map.snapshot_id.slice(0, 12)}
          </span>
        )}
      </header>
      <main className="dt-main">
        <section className="dt-canvas" aria-label={map?.level === 'inside' ? 'Inside view' : map?.level === 'data' ? 'Data flow' : map?.level === 'field' ? 'Field path' : 'Service map'}>
          {error && <div className="dt-error dt-center">{error}</div>}
          {!error && !placed && <div className="dt-muted dt-center">Drawing…</div>}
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
                marks={marks}
                onSelectBox={(id) => setPlace((p) => ({ ...p, box: id, line: undefined, lens: undefined, down: undefined }))}
                focusOn={downFocus}
                onSelectLine={(id) => setPlace((p) => ({ ...p, line: id }))}
                onOpenBox={(b) => {
                  const key = groupKey(b);
                  if (key) return expand(key);
                  const to = opening(b);
                  if (to) open(to);
                }}
              />
            </ReactFlowProvider>
          )}
        </section>
        <aside className="dt-inspector" aria-label="Details">
          {groupLine ? (
            <div className="dt-inspector-body">
              <h2>
                {names.get(groupLine.from)} → {names.get(groupLine.to)}
              </h2>
              <p className="dt-small">
                {groupLine.members.length} line{groupLine.members.length === 1 ? '' : 's'} between their boxes,{' '}
                {groupLine.links} stored link{groupLine.links === 1 ? '' : 's'}. Pick one to see the code behind it.
              </p>
              <ul className="dt-hop">
                {groupLine.members.map((id) => {
                  const member = map?.lines.find((l) => l.id === id);
                  if (!member) return null;
                  return (
                    <li key={id}>
                      <button type="button" className="dt-linkbtn" onClick={() => setPlace((p) => ({ ...p, line: id }))}>
                        {names.get(member.from)} {member.reads_as} {names.get(member.to)}
                      </button>{' '}
                      <span className="dt-muted">×{member.links}</span>
                    </li>
                  );
                })}
              </ul>
            </div>
          ) : line && place.repo && place.snapshot && map?.level === 'field' ? (
            <InsideLineInspector
              line={line}
              names={names}
              client={client}
              bridge={bridge}
              repo={place.repo}
              snapshot={place.snapshot}
              load={loadField}
            />
          ) : line && place.repo && place.snapshot && map?.level === 'data' ? (
            <InsideLineInspector
              line={line}
              names={names}
              client={client}
              bridge={bridge}
              repo={place.repo}
              snapshot={place.snapshot}
              load={loadData}
            />
          ) : line && place.repo && place.snapshot && map?.level === 'inside' ? (
            <InsideLineInspector
              line={line}
              names={names}
              client={client}
              bridge={bridge}
              repo={place.repo}
              snapshot={place.snapshot}
              at={{ component: place.component, path: place.path, symbol: place.symbol }}
            />
          ) : line && place.repo && place.snapshot ? (
            <LineInspector
              line={line}
              names={names}
              client={client}
              bridge={bridge}
              repo={place.repo}
              snapshot={place.snapshot}
            />
          ) : lensAt && place.repo && place.snapshot ? (
            <Lens
              client={client}
              bridge={bridge}
              repo={place.repo}
              snapshot={place.snapshot}
              path={lensAt.path}
              line={lensAt.line}
              onShowOnMap={(at) =>
                setPlace((p) => ({ repo: p.repo, snapshot: p.snapshot, plan: p.plan, component: at.component, path: at.path, box: at.box, lens: p.lens }))
              }
            />
          ) : box && map ? (
            <BoxInspector
              box={box}
              lines={allLines}
              names={names}
              bridge={bridge}
              onSelectLine={(id) => setPlace((p) => ({ ...p, line: id }))}
              onOpen={
                groupKey(box)
                  ? () => expand(groupKey(box)!)
                  : opening(box)
                    ? () => open(opening(box)!)
                    : undefined
              }
              onFollow={
                followsAsField(box) && box.id !== place.field
                  ? () => setPlace((p) => ({ ...p, field: box.id, box: undefined, line: undefined, down: undefined }))
                  : undefined
              }
              onLens={
                box.file_path && box.line && (box.group === 'inside' || box.group === 'datum')
                  ? () => setPlace((p) => ({ ...p, lens: `${box.file_path}:${box.line}` }))
                  : undefined
              }
              marks={marks?.[box.id]}
              runtime={
                map.level === 'services'
                  ? {
                      lines: map.lines,
                      members: membersOf(box),
                      shown: Boolean(place.down),
                      onShow: (show) => setPlace((p) => ({ ...p, down: show ? '1' : undefined })),
                    }
                  : undefined
              }
              onSelectBox={(id) => {
                // A box inside a closed folder group opens that group to show it.
                const inGroup = grouped?.groupOf.get(id);
                const key = inGroup ? inGroup.slice('folder:'.length) : null;
                setPlace((p) => ({
                  ...p,
                  box: id,
                  line: undefined,
                  expand: key ? [...expanded, key].join(',') : p.expand,
                }));
              }}
            />
          ) : place.plan && place.repo && place.snapshot ? (
            <PlanPanel
              client={client}
              bridge={bridge}
              repo={place.repo}
              snapshot={place.snapshot}
              name={place.plan}
            />
          ) : (
            <div className="dt-inspector-body dt-muted">
              <p>
                Click a box to see what it uses and what uses it. Click a line to see the code that proves it.
                Double-click a box to open it.
              </p>
              {map && <p className="dt-small">{map.reading}</p>}
            </div>
          )}
        </aside>
      </main>
    </div>
  );
}
