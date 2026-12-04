import type { InsideEvidence, InsideView, LineEvidence, Opening, Repository, ServiceMap } from './view';

/** How the core asks for views. Every shell hands the core one of these. */
export interface GraphClient {
  repositories(): Promise<Repository[]>;
  serviceMap(repo: string, snapshot: string): Promise<ServiceMap>;
  lineEvidence(
    repo: string,
    snapshot: string,
    kind: string,
    from: string,
    to: string,
  ): Promise<LineEvidence>;
  inside(repo: string, snapshot: string, at: Opening): Promise<InsideView>;
  insideEvidence(repo: string, snapshot: string, at: Opening, line: string): Promise<InsideEvidence>;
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

  private async get<T>(path: string, query: Record<string, string> = {}): Promise<T> {
    const search = new URLSearchParams(query).toString();
    const { ok, status, body } = await this.transport(`${this.base}${path}${search ? `?${search}` : ''}`);
    if (!ok) throw new Error((body as { error?: string })?.error ?? `request failed (${status})`);
    return body as T;
  }

  async repositories() {
    return (await this.get<{ repositories: Repository[] }>('/api/repositories')).repositories;
  }

  serviceMap(repo: string, snapshot: string) {
    return this.get<ServiceMap>('/api/view/services', { repo, snapshot });
  }

  lineEvidence(repo: string, snapshot: string, kind: string, from: string, to: string) {
    return this.get<LineEvidence>('/api/evidence', { repo, snapshot, kind, from, to });
  }

  inside(repo: string, snapshot: string, at: Opening) {
    return this.get<InsideView>('/api/view/inside', { repo, snapshot, ...opening(at) });
  }

  insideEvidence(repo: string, snapshot: string, at: Opening, line: string) {
    return this.get<InsideEvidence>('/api/view/inside', { repo, snapshot, ...opening(at), line });
  }
}
