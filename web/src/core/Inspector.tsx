import { dependents, type Dependent } from './dependents';
import { useEffect, useState } from 'react';
import type { HostBridge } from './bridge';
import type { GraphClient } from './client';
import { PlanBadges } from './Canvas';
import {
  EVIDENCE_WORDS,
  boxMeta,
  contractKindWords,
  type Box,
  type InsideEvidence,
  type Line,
  type LineEvidence,
  type Marks,
  type Opening,
  type Place,
  type PlanPlace,
  type PlanView,
  type Side,
  type Site,
} from './view';

export function Evidence({ type, count }: { type: string | null; count?: number }) {
  const key = type ?? 'unknown';
  return (
    <span className={`dt-pill dt-ev-${key}`}>
      {EVIDENCE_WORDS[key] ?? key}
      {count !== undefined ? ` ×${count}` : ''}
    </span>
  );
}

export function FileLink({ bridge, path, line }: { bridge: HostBridge; path: string | null; line?: number | null }) {
  if (!path) return null;
  const label = line ? `${path}:${line}` : path;
  return bridge.canOpenFiles ? (
    <button type="button" className="dt-file" onClick={() => bridge.openFile(path, line)}>
      {label}
    </button>
  ) : (
    <code className="dt-file">{label}</code>
  );
}

function Places({ title, side, bridge }: { title: string; side: Side; bridge: HostBridge }) {
  return (
    <div className="dt-side">
      <div className="dt-side-title">
        {title}{' '}
        {side.total > 0 && (
          <span className="dt-muted">
            {side.complete ? `all ${side.total} shown` : `first ${side.places.length} of ${side.total}`}
          </span>
        )}
      </div>
      {side.places.length === 0 && <div className="dt-muted">No code found on this side.</div>}
      <ul className="dt-places">
        {side.places.map((p: Place, i) => (
          <li key={`${p.file_path}:${p.line}:${i}`}>
            <FileLink bridge={bridge} path={p.file_path} line={p.line} />
            <span className="dt-muted">
              {' '}
              {p.code ? `${p.code} · ` : ''}
              {p.role.toLowerCase()}
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}

export function LineInspector({
  line,
  names,
  client,
  bridge,
  repo,
  snapshot,
}: {
  line: Line;
  names: Map<string, string>;
  client: GraphClient;
  bridge: HostBridge;
  repo: string;
  snapshot: string;
}) {
  const [evidence, setEvidence] = useState<LineEvidence | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    setEvidence(null);
    setError(null);
    client
      .lineEvidence(repo, snapshot, line.kind, line.from, line.to)
      .then((e) => live && setEvidence(e))
      .catch((e: Error) => live && setError(e.message));
    return () => {
      live = false;
    };
  }, [client, repo, snapshot, line]);

  return (
    <div className="dt-inspector-body">
      <h2>
        {names.get(line.from)} <span className="dt-muted">{line.reads_as}</span> {names.get(line.to)}
      </h2>
      <div className="dt-row">
        {Object.entries(line.evidence_counts).map(([type, count]) => (
          <Evidence key={type} type={type} count={count} />
        ))}
      </div>
      <div className="dt-muted dt-small">
        {line.links} stored link{line.links === 1 ? '' : 's'} · rule{line.rules.length === 1 ? '' : 's'}{' '}
        {line.rules.join(', ')}
      </div>
      {error && <div className="dt-error">{error}</div>}
      {!evidence && !error && <div className="dt-muted">Loading the evidence…</div>}
      {evidence?.links.map((link, i) => (
        <section className="dt-link" key={i}>
          <div className="dt-row">
            <Evidence type={link.evidence_type} />
            <code className="dt-rule">{link.rule_id}</code>
          </div>
          {link.contract ? (
            <>
              <div className="dt-contract">
                <strong>{link.contract.name}</strong>{' '}
                <span className="dt-muted">{contractKindWords(link.contract.kind)}</span>
              </div>
              {link.contract.declared_at.file_path && (
                <div className="dt-small">
                  Declared at{' '}
                  <FileLink
                    bridge={bridge}
                    path={link.contract.declared_at.file_path}
                    line={link.contract.declared_at.line}
                  />
                </div>
              )}
              <Places title={`Used in ${names.get(line.from)}`} side={link.contract.uses} bridge={bridge} />
              <Places title={`Provided in ${names.get(line.to)}`} side={link.contract.provides} bridge={bridge} />
            </>
          ) : (
            <>
              <div className="dt-small">
                Declared in <FileLink bridge={bridge} path={link.declared_in} />
              </div>
              <dl className="dt-details">
                {Object.entries(link.details).map(([key, value]) => (
                  <div key={key}>
                    <dt>{key.replace(/_/g, ' ')}</dt>
                    <dd>{typeof value === 'string' ? value : JSON.stringify(value)}</dd>
                  </div>
                ))}
              </dl>
            </>
          )}
        </section>
      ))}
    </div>
  );
}

export function BoxInspector({
  box,
  lines,
  names,
  bridge,
  onSelectLine,
  onOpen,
  onLens,
  onFollow,
  marks,
  runtime,
  onSelectBox,
}: {
  marks?: Marks[string];
  /** On a service map: every line of the map and the boxes this box stands
   * for, to list what stops working when it does. */
  runtime?: { lines: Line[]; members: string[]; shown: boolean; onShow(show: boolean): void };
  onSelectBox?(id: string): void;
  box: Box;
  lines: Line[];
  names: Map<string, string>;
  bridge: HostBridge;
  onSelectLine(id: string): void;
  onOpen?: () => void;
  /** Read this declaration in the Lens: its flow, coupling and impact. */
  onLens?: () => void;
  /** Draw the path of this field or column. */
  onFollow?: () => void;
}) {
  const out = lines.filter((l) => l.from === box.id);
  const into = lines.filter((l) => l.to === box.id);
  const list = (items: Line[], other: (l: Line) => string, incoming = false) =>
    items.length === 0 ? (
      <div className="dt-muted">None shown.</div>
    ) : (
      <ul className="dt-lines">
        {items.map((l) => (
          <li key={l.id}>
            <button type="button" onClick={() => onSelectLine(l.id)}>
              {incoming ? (
                <>
                  <strong>{names.get(other(l))}</strong> {l.reads_as} this
                </>
              ) : (
                <>
                  {l.reads_as} <strong>{names.get(other(l))}</strong>
                </>
              )}
            </button>{' '}
            <Evidence type={l.evidence_type} />
            <span className="dt-muted">
              {' '}
              {l.links} link{l.links === 1 ? '' : 's'}
              {l.contracts.length > 0
                ? ` · ${l.contracts.length} contract${l.contracts.length === 1 ? '' : 's'}`
                : ''}
            </span>
          </li>
        ))}
      </ul>
    );
  const where = box.file_path ?? (box.kind === 'file' ? box.id : null);
  return (
    <div className="dt-inspector-body">
      <h2>{names.get(box.id) ?? box.name}</h2>
      <div className="dt-muted">
        {boxMeta(box)}
        {box.root ? ` · ${box.root}/` : ''}
      </div>
      {marks && <PlanBadges marks={marks} />}
      {box.manifest && (
        <div className="dt-small">
          Declared in <FileLink bridge={bridge} path={box.manifest} />
        </div>
      )}
      {where && (
        <div className="dt-small">
          At <FileLink bridge={bridge} path={where} line={box.line} />
        </div>
      )}
      {onOpen && (
        <button type="button" className="dt-open" onClick={onOpen}>
          Open {box.kind === 'folder' || box.kind === 'file' ? box.kind : 'inside'}
        </button>
      )}
      {onFollow && (
        <button type="button" className="dt-open" onClick={onFollow}>
          Follow this {box.kind.toLowerCase() === 'column' ? 'column' : 'field'}: where its value goes
        </button>
      )}
      {onLens && (
        <button type="button" className="dt-open" onClick={onLens}>
          Lens: flow, coupling, impact
        </button>
      )}
      <h3>Out of this box</h3>
      {list(out, (l) => l.to)}
      <h3>Into this box</h3>
      {list(into, (l) => l.from, true)}
      {runtime && <StopsWorking runtime={runtime} names={names} onSelectBox={onSelectBox} />}
    </div>
  );
}

/** What needs this box while running, directly or through other boxes. */
function StopsWorking({
  runtime,
  names,
  onSelectBox,
}: {
  runtime: { lines: Line[]; members: string[]; shown: boolean; onShow(show: boolean): void };
  names: Map<string, string>;
  onSelectBox?(id: string): void;
}) {
  const found = dependents(runtime.members, runtime.lines);
  const direct = found.filter((d) => d.depth === 1);
  const further = found.filter((d) => d.depth > 1);
  const name = (id: string) =>
    onSelectBox ? (
      <button type="button" className="dt-linkbtn" onClick={() => onSelectBox(id)}>
        <strong>{names.get(id) ?? id}</strong>
      </button>
    ) : (
      <strong>{names.get(id) ?? id}</strong>
    );
  const how = (d: Dependent) => [...new Set(d.lines.map((l) => l.reads_as))].join(', ');
  return (
    <>
      <h3>If this stops working</h3>
      <p className="dt-muted dt-small">
        Boxes that use its contracts, point at it in their configuration or route to it, and the boxes that need
        those in turn. Manifest dependencies and deployments are left out: they do not stop when it does.
      </p>
      {found.length === 0 ? (
        <div className="dt-muted">Nothing on this map needs it while running.</div>
      ) : (
        <>
          <div className="dt-small">
            {direct.length} need{direct.length === 1 ? 's' : ''} it directly
            {further.length ? `, ${further.length} more through them` : ''}.{' '}
            <button type="button" className="dt-linkbtn" onClick={() => runtime.onShow(!runtime.shown)}>
              {runtime.shown ? 'Show the whole map' : 'Show them on the map'}
            </button>
          </div>
          <ul className="dt-lines">
            {direct.map((d) => (
              <li key={d.id}>
                {name(d.id)} <span className="dt-muted">{how(d)} it</span>
              </li>
            ))}
            {further.map((d) => (
              <li key={d.id}>
                {name(d.id)}{' '}
                <span className="dt-muted">
                  {how(d)} {names.get(d.through!) ?? d.through}
                  {d.depth > 2 ? ` (${d.depth} steps away)` : ''}
                </span>
              </li>
            ))}
          </ul>
        </>
      )}
    </>
  );
}

function SiteLink({ bridge, site, at }: { bridge: HostBridge; site: Site; at?: number | null }) {
  return (
    <>
      <strong>{site.name ?? site.file}</strong>{' '}
      <FileLink bridge={bridge} path={site.file} line={at ?? site.line} />
    </>
  );
}

/** The stored links behind one line inside a component, each with both ends. */
export function InsideLineInspector({
  line,
  names,
  client,
  bridge,
  repo,
  snapshot,
  at,
  load,
}: {
  line: Line;
  names: Map<string, string>;
  client: GraphClient;
  bridge: HostBridge;
  repo: string;
  snapshot: string;
  at?: Opening;
  /** Where the links come from, when not from an inside view. */
  load?: (line: string) => Promise<InsideEvidence>;
}) {
  const [evidence, setEvidence] = useState<InsideEvidence | null>(null);
  const [error, setError] = useState<string | null>(null);
  const { component, path, symbol } = at ?? {};
  useEffect(() => {
    let live = true;
    setEvidence(null);
    setError(null);
    (load ? load(line.id) : client.insideEvidence(repo, snapshot, { component, path, symbol }, line.id))
      .then((e) => live && setEvidence(e))
      .catch((e: Error) => live && setError(e.message));
    return () => {
      live = false;
    };
  }, [client, repo, snapshot, component, path, symbol, line.id, load]);

  return (
    <div className="dt-inspector-body">
      <h2>
        {names.get(line.from)} <span className="dt-muted">{line.reads_as}</span> {names.get(line.to)}
      </h2>
      <div className="dt-row">
        {Object.entries(line.evidence_counts).map(([type, count]) => (
          <Evidence key={type} type={type} count={count} />
        ))}
      </div>
      <div className="dt-muted dt-small">
        {Object.entries(line.relationships ?? {})
          .map(([kind, count]) => `${count} ${kind.toLowerCase().replace(/_/g, ' ')}`)
          .join(' · ')}
        {' · '}rule{line.rules.length === 1 ? '' : 's'} {line.rules.join(', ')}
      </div>
      {line.contracts.length > 0 && (
        <>
          <h3>Contracts</h3>
          <ul className="dt-hop">
            {line.contracts.map((c) => (
              <li key={c.id}>
                <strong>{c.name}</strong> <span className="dt-muted">{contractKindWords(c.kind)}</span>
              </li>
            ))}
          </ul>
        </>
      )}
      {error && <div className="dt-error">{error}</div>}
      {!evidence && !error && <div className="dt-muted">Loading the links…</div>}
      {evidence && (
        <>
          <h3>
            Links{' '}
            <span className="dt-muted">
              {evidence.complete ? `all ${evidence.total} shown` : `first ${evidence.links.length} of ${evidence.total}`}
            </span>
          </h3>
          <ul className="dt-hop">
            {evidence.links.map((link, i) => (
              <li key={i}>
                <Evidence type={link.evidence_type} /> <code className="dt-rule">{link.rule_id}</code>
                <div>
                  <SiteLink bridge={bridge} site={link.source} at={link.at} />{' '}
                  <span className="dt-muted">{link.reads_as}</span>
                </div>
                <div>
                  <SiteLink bridge={bridge} site={link.target} />
                </div>
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  );
}

const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? '' : 's'}`;

const VERDICT_WORDS: Record<string, string> = {
  gaps: 'Misses places',
  not_fully_checked: 'Not fully checked',
  no_known_gaps: 'No known gaps',
  invalid_plan: 'Names something not in the graph',
  matches_plan: 'The change matches the plan',
  diverges: 'The change diverges from the plan',
};

function PlanPlaces({
  title,
  places,
  total,
  bridge,
}: {
  title: string;
  places: PlanPlace[];
  total: number;
  bridge: HostBridge;
}) {
  if (total === 0) return null;
  return (
    <>
      <h3>
        {title}{' '}
        <span className="dt-muted">
          {places.length >= total ? `all ${total} shown` : `first ${places.length} of ${total}`}
        </span>
      </h3>
      <ul className="dt-hop">
        {places.map((p, i) => (
          <li key={i}>
            <strong>{p.name}</strong> <span className="dt-muted">{p.kind}</span>
            {p.evidence_type && (
              <>
                {' '}
                <Evidence type={p.evidence_type} />
              </>
            )}
            <div>
              <FileLink bridge={bridge} path={p.file} line={p.line} />
              {p.edits.length > 0 && <span className="dt-muted"> · {p.edits.join(', ')}</span>}
            </div>
          </li>
        ))}
      </ul>
    </>
  );
}

/** A checked plan: its verdict, each edit, and the places it misses and covers. */
export function PlanPanel({
  client,
  bridge,
  repo,
  snapshot,
  name,
}: {
  client: GraphClient;
  bridge: HostBridge;
  repo: string;
  snapshot: string;
  name: string;
}) {
  const [plan, setPlan] = useState<PlanView | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    setPlan(null);
    setError(null);
    client
      .plan(repo, snapshot, name)
      .then((p) => live && setPlan(p))
      .catch((e: Error) => live && setError(e.message));
    return () => {
      live = false;
    };
  }, [client, repo, snapshot, name]);
  if (error) return <div className="dt-inspector-body dt-error">{error}</div>;
  if (!plan) return <div className="dt-inspector-body dt-muted">Checking the plan…</div>;
  const { report, review } = plan;
  const of = (role: PlanPlace['role']) => plan.places.filter((p) => p.role === role);
  if (review) {
    const count = (role: PlanPlace['role']) => of(role).length;
    return (
      <div className="dt-inspector-body">
        <h2>{report.title ?? plan.name}</h2>
        <p className="dt-small dt-muted">A change reviewed against its plan: what the plan said, what the diff did, and what the graph says must change with it.</p>
        <div className={`dt-verdict dt-verdict-${review.verdict}`}>
          {VERDICT_WORDS[review.verdict] ?? review.verdict}
        </div>
        <p className="dt-small">
          {plural(count('done'), 'planned edit')} done, {review.planned_not_done.count} not done.{' '}
          {plural(count('updated'), 'other place')} changed because an edit needed it,{' '}
          {count('unplanned')} changed outside the plan.{' '}
          {plural(review.users_left_unchanged.count, 'place')} that must change with a done edit{' '}
          {review.users_left_unchanged.count === 1 ? 'was' : 'were'} left as before.
        </p>
        <PlanPlaces title="Left unchanged" places={of('left')} total={review.users_left_unchanged.count} bridge={bridge} />
        <PlanPlaces title="Planned, not done" places={of('not_done')} total={review.planned_not_done.count} bridge={bridge} />
        <PlanPlaces title="Changed, not in the plan" places={of('unplanned')} total={count('unplanned')} bridge={bridge} />
        <PlanPlaces title="Done" places={of('done')} total={count('done')} bridge={bridge} />
        <PlanPlaces title="Updated with an edit" places={of('updated')} total={count('updated')} bridge={bridge} />
        {review.added_files && review.added_files.length > 0 && (
          <>
            <h3>New files <span className="dt-muted">not in the snapshot yet</span></h3>
            <ul className="dt-hop">
              {review.added_files.map((f) => (
                <li key={f}>
                  <code>{f}</code>
                </li>
              ))}
            </ul>
          </>
        )}
        {review.unanalyzed_files && review.unanalyzed_files.length > 0 && (
          <>
            <h3>Changed files the graph has not analysed</h3>
            <ul className="dt-hop">
              {review.unanalyzed_files.map((f) => (
                <li key={f}>
                  <code>{f}</code>
                </li>
              ))}
            </ul>
          </>
        )}
      </div>
    );
  }
  return (
    <div className="dt-inspector-body">
      <h2>{report.title ?? plan.name}</h2>
      <div className={`dt-verdict dt-verdict-${report.verdict}`}>
        {VERDICT_WORDS[report.verdict] ?? report.verdict}
      </div>
      <p className="dt-small">{report.summary}</p>
      <h3>Edits</h3>
      <ul className="dt-hop">
        {report.edits.map((edit) => (
          <li key={edit.id}>
            <strong>{edit.id}</strong> {edit.op.replace(/_/g, ' ')}{' '}
            {edit.resolved ? (
              <>
                <strong>{edit.resolved.name}</strong>{' '}
                <FileLink bridge={bridge} path={edit.resolved.file ?? null} line={edit.resolved.line} />
              </>
            ) : (
              <code>{edit.target}</code>
            )}
            {edit.must_change && (
              <div className="dt-muted">
                {edit.must_change.places} must change: {edit.must_change.covered} covered,{' '}
                {edit.must_change.not_covered} not planned
              </div>
            )}
            {edit.reason && <div className="dt-muted">{edit.reason}</div>}
            {edit.note && <div className="dt-muted">{edit.note}</div>}
          </li>
        ))}
      </ul>
      <PlanPlaces title="Not planned" places={of('gap')} total={report.scope_gap.places} bridge={bridge} />
      <PlanPlaces title="Covered by another edit" places={of('covered')} total={report.covered.places} bridge={bridge} />
    </div>
  );
}
