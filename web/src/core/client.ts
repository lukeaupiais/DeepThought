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

/** A GraphClient over the view service's HTTP endpoints. */
export class HttpGraphClient implements GraphClient {
  constructor(private readonly base: string = '') {}

  private async get<T>(path: string, query: Record<string, string> = {}): Promise<T> {
    const search = new URLSearchParams(query).toString();
    const response = await fetch(`${this.base}${path}${search ? `?${search}` : ''}`);
    const body = await response.json();
    if (!response.ok) throw new Error(body.error ?? `${response.status} ${response.statusText}`);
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
