import type {
  WorkspaceState,
  SearchView,
  FlowsView,
  ArchitectureView,
  ChangesView,
  LiveStatus,
  DataView,
  OpenAt,
  FieldView,
  LensImpactView,
  RequestPathView,
  LensView,
  InsideEvidence,
  JourneyView,
  InsideView,
  LineEvidence,
  Opening,
  PlanFile,
  PlanView,
  Repository,
  ServiceMap,
  SourceText,
  SourceLinks,
} from './view';

/** How the core asks for views. Every shell hands the core one of these. */
export interface GraphClient {
  repositories(): Promise<Repository[]>;
  /** The repository a host's workspace folder is, indexing it the first time (`view --workspaces`). */
  workspace(path: string, retry?: boolean): Promise<WorkspaceState>;
  serviceMap(repo: string, snapshot: string, plan?: string): Promise<ServiceMap>;
  lineEvidence(
    repo: string,
    snapshot: string,
    kind: string,
    from: string,
    to: string,
  ): Promise<LineEvidence>;
  inside(repo: string, snapshot: string, at: Opening, plan?: string): Promise<InsideView>;
  dataMap(repo: string, snapshot: string): Promise<DataView>;
  lens(repo: string, snapshot: string, path: string, line: number): Promise<LensView>;
  lensImpact(repo: string, snapshot: string, path: string, line: number): Promise<LensImpactView>;
  requestPath(repo: string, snapshot: string, path: string, line: number): Promise<RequestPathView>;
  flows(repo: string, snapshot: string, component: string, plan?: string): Promise<FlowsView>;
  dataEvidence(repo: string, snapshot: string, line: string): Promise<InsideEvidence>;
  fieldPath(repo: string, snapshot: string, field: string, plan?: string): Promise<FieldView>;
  fieldEvidence(repo: string, snapshot: string, field: string, line: string): Promise<InsideEvidence>;
  /** Where one field, column or contract's value goes, stop by stop. */
  journey(repo: string, snapshot: string, subject: string): Promise<JourneyView>;
  /** With ``repo``, also the plans kept in the graph for it. */
  plans(repo?: string): Promise<PlanFile[]>;
  plan(repo: string, snapshot: string, name: string): Promise<PlanView>;
  insideEvidence(repo: string, snapshot: string, at: Opening, line: string): Promise<InsideEvidence>;
  /** ``groupBy``: the grouping the areas come from (owner, namespace, compose_profile, folder, links). */
  architecture(repo: string, snapshot: string, area?: string, plan?: string, groupBy?: string): Promise<ArchitectureView>;
  openAt(repo: string, snapshot: string, path: string, line: number, groupBy?: string): Promise<OpenAt>;
  /** What changed from snapshot ``base`` to ``snapshot``, as marks by box id. */
  changes?(repo: string, snapshot: string, base: string): Promise<ChangesView>;
  /** The watched workspace, or null when the viewer does not watch one. */
  live?(): Promise<LiveStatus | null>;
  /** Compare the live picture with ``ref`` (HEAD, a branch, a tag or a commit). */
  compareWith?(ref: string): Promise<LiveStatus | null>;
  /** A file's text, read where the viewer was told the source is (`--source`); never cached. */
  source(repo: string, snapshot: string, path: string, from?: number, to?: number): Promise<SourceText>;
  /** What each line of a file links to, for chips beside the code. */
  sourceLinks(repo: string, snapshot: string, path: string): Promise<SourceLinks>;
  /** Services, contracts, files and declarations whose name holds the text. */
  search(repo: string, snapshot: string, text: string): Promise<SearchView>;
}

function opening(at: Opening): Record<string, string> {
  const query: Record<string, string> = { component: at.component ?? '' };
  if (at.path !== undefined) query.path = at.path;
  if (at.symbol) query.symbol = at.symbol;
  return query;
}

/** One GET to the view service: the status and the parsed JSON body. */
export type Transport = (url: string) => Promise<{ ok: boolean; status: number; body: unknown }>;

const fetchTransport: Transport = async (url) => {
  const response = await fetch(url);
  return { ok: response.ok, status: response.status, body: await response.json() };
};

/**
 * A GraphClient over the view service's HTTP endpoints. A host that cannot
 * reach the service from its page (an editor webview, say) passes a
 * transport that relays each request.
 */
export class HttpGraphClient implements GraphClient {
  constructor(
    private readonly base: string = '',
    private readonly transport: Transport = fetchTransport,
  ) {}

  /**
   * Answers already asked for, newest last: a view of one snapshot never
   * changes, so going back, or opening a picture fetched ahead, is instant.
   */
  private readonly answers = new Map<string, Promise<unknown>>();

  private get<T>(path: string, query: Record<string, string> = {}): Promise<T> {
    const search = new URLSearchParams(query).toString();
    const url = `${this.base}${path}${search ? `?${search}` : ''}`;
    const known = this.answers.get(url);
    if (known) {
      this.answers.delete(url);
      this.answers.set(url, known);
      return known as Promise<T>;
    }
    const asked = (async () => {
      const { ok, status, body } = await this.transport(url);
      if (!ok) throw new Error((body as { error?: string })?.error ?? `request failed (${status})`);
      return body as T;
    })();
    // Repositories, plans and source files change on disk; a failed answer may work next time.
    if (!/^\/api\/(repositories|workspace|plans?|source|live|live\/compare)$/.test(path) && !('plan' in query)) {
      this.answers.set(url, asked);
      asked.catch(() => this.answers.delete(url));
      while (this.answers.size > 96) this.answers.delete(this.answers.keys().next().value as string);
    }
    return asked;
  }

  async repositories() {
    return (await this.get<{ repositories: Repository[] }>('/api/repositories')).repositories;
  }

  async workspace(path: string, retry = false) {
    return (await this.get<{ workspace: WorkspaceState }>('/api/workspace', { path, ...(retry ? { retry: '1' } : {}) })).workspace;
  }

  serviceMap(repo: string, snapshot: string, plan?: string) {
    return this.get<ServiceMap>('/api/view/services', { repo, snapshot, ...(plan ? { plan } : {}) });
  }

  source(repo: string, snapshot: string, path: string, from?: number, to?: number) {
    return this.get<SourceText>('/api/source', {
      repo,
      snapshot,
      path,
      ...(from ? { from: String(from) } : {}),
      ...(to ? { to: String(to) } : {}),
    });
  }

  sourceLinks(repo: string, snapshot: string, path: string) {
    return this.get<SourceLinks>('/api/source/links', { repo, snapshot, path });
  }

  search(repo: string, snapshot: string, text: string) {
    return this.get<SearchView>('/api/search', { repo, snapshot, text });
  }

  lens(repo: string, snapshot: string, path: string, line: number) {
    return this.get<LensView>('/api/lens', { repo, snapshot, path, line: String(line) });
  }

  lensImpact(repo: string, snapshot: string, path: string, line: number) {
    return this.get<LensImpactView>('/api/lens/impact', { repo, snapshot, path, line: String(line) });
  }

  requestPath(repo: string, snapshot: string, path: string, line: number) {
    return this.get<RequestPathView>('/api/lens/path', { repo, snapshot, path, line: String(line) });
  }

  flows(repo: string, snapshot: string, component: string, plan?: string) {
    return this.get<FlowsView>('/api/view/flows', { repo, snapshot, component, ...(plan ? { plan } : {}) });
  }

  dataMap(repo: string, snapshot: string) {
    return this.get<DataView>('/api/view/data', { repo, snapshot });
  }

  dataEvidence(repo: string, snapshot: string, line: string) {
    return this.get<InsideEvidence>('/api/view/data', { repo, snapshot, line });
  }

  fieldPath(repo: string, snapshot: string, field: string, plan?: string) {
    return this.get<FieldView>('/api/view/field', { repo, snapshot, field, ...(plan ? { plan } : {}) });
  }

  journey(repo: string, snapshot: string, subject: string) {
    return this.get<JourneyView>('/api/view/journey', { repo, snapshot, subject });
  }

  fieldEvidence(repo: string, snapshot: string, field: string, line: string) {
    return this.get<InsideEvidence>('/api/view/field', { repo, snapshot, field, line });
  }

  async plans(repo?: string) {
    return (await this.get<{ plans: PlanFile[] }>('/api/plans', repo ? { repo } : {})).plans;
  }

  plan(repo: string, snapshot: string, name: string) {
    return this.get<PlanView>('/api/plan', { repo, snapshot, plan: name });
  }

  lineEvidence(repo: string, snapshot: string, kind: string, from: string, to: string) {
    return this.get<LineEvidence>('/api/evidence', { repo, snapshot, kind, from, to });
  }

  inside(repo: string, snapshot: string, at: Opening, plan?: string) {
    return this.get<InsideView>('/api/view/inside', {
      repo,
      snapshot,
      ...opening(at),
      ...(plan ? { plan } : {}),
    });
  }

  insideEvidence(repo: string, snapshot: string, at: Opening, line: string) {
    return this.get<InsideEvidence>('/api/view/inside', { repo, snapshot, ...opening(at), line });
  }

  architecture(repo: string, snapshot: string, area?: string, plan?: string, groupBy?: string) {
    return this.get<ArchitectureView>('/api/view/architecture', {
      repo,
      snapshot,
      ...(area ? { area } : {}),
      ...(plan ? { plan } : {}),
      ...(groupBy ? { group_by: groupBy } : {}),
    });
  }

  openAt(repo: string, snapshot: string, path: string, line: number, groupBy?: string) {
    return this.get<OpenAt>('/api/open', {
      repo,
      snapshot,
      path,
      line: String(line),
      ...(groupBy ? { group_by: groupBy } : {}),
    });
  }

  changes(repo: string, snapshot: string, base: string) {
    return this.get<ChangesView>('/api/view/changes', { repo, snapshot, base });
  }

  async live() {
    return (await this.get<{ live: LiveStatus | null }>('/api/live')).live;
  }

  async compareWith(ref: string) {
    return (await this.get<{ live: LiveStatus | null }>('/api/live/compare', { ref })).live;
  }
}
