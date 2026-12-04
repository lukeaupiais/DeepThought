import { useEffect, useState } from 'react';
import type { HostBridge } from './bridge';
import type { GraphClient } from './client';
import {
  EVIDENCE_WORDS,
  contractKindWords,
  kindWords,
  type Box,
  type Line,
  type LineEvidence,
  type Place,
  type Side,
} from './view';

function Evidence({ type, count }: { type: string | null; count?: number }) {
  const key = type ?? 'unknown';
  return (
    <span className={`dt-pill dt-ev-${key}`}>
      {EVIDENCE_WORDS[key] ?? key}
      {count !== undefined ? ` ×${count}` : ''}
    </span>
  );
}

function FileLink({ bridge, path, line }: { bridge: HostBridge; path: string | null; line?: number | null }) {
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
}: {
  box: Box;
  lines: Line[];
  names: Map<string, string>;
  bridge: HostBridge;
  onSelectLine(id: string): void;
}) {
  const out = lines.filter((l) => l.from === box.id);
  const into = lines.filter((l) => l.to === box.id);
  const list = (items: Line[], other: (l: Line) => string) =>
    items.length === 0 ? (
      <div className="dt-muted">None shown.</div>
    ) : (
      <ul className="dt-lines">
        {items.map((l) => (
          <li key={l.id}>
            <button type="button" onClick={() => onSelectLine(l.id)}>
              {l.reads_as} <strong>{names.get(other(l))}</strong>
            </button>{' '}
            <Evidence type={l.evidence_type} />
            {l.contracts.length > 0 && (
              <span className="dt-muted"> {l.contracts.length} contract{l.contracts.length === 1 ? '' : 's'}</span>
            )}
          </li>
        ))}
      </ul>
    );
  return (
    <div className="dt-inspector-body">
      <h2>{box.name}</h2>
      <div className="dt-muted">
        {kindWords(box.kind)} · {box.files} files{box.root ? ` · ${box.root || '.'}/` : ''}
      </div>
      <div className="dt-small">
        Declared in <FileLink bridge={bridge} path={box.manifest} />
      </div>
      <h3>Out of this box</h3>
      {list(out, (l) => l.to)}
      <h3>Into this box</h3>
      {list(into, (l) => l.from)}
    </div>
  );
}
