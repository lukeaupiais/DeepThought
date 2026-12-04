/**
 * The view format the DeepThought view service returns (deepthought.view/1).
 * A view is plain JSON, so it can also be saved and opened without a server.
 */
export const VIEW_FORMAT = 'deepthought.view/1';

export type EvidenceType = 'resolved' | 'pattern_matched' | 'name_matched' | string;

export interface Box {
  id: string;
  name: string;
  kind: string;
  group: 'package' | 'deployment';
  root: string | null;
  manifest: string | null;
  files: number;
  /** Another box has the same name and kind: tell them apart by manifest. */
  shared_name: boolean;
}

export interface ContractRef {
  id: string;
  name: string;
  kind: string;
}

export interface Line {
  id: string;
  from: string;
  to: string;
  kind: string;
  reads_as: string;
  links: number;
  evidence_type: EvidenceType;
  evidence_counts: Record<string, number>;
  rules: string[];
  contracts: ContractRef[];
}

export interface ServiceMap {
  format: string;
  level: 'services';
  repo_url: string;
  snapshot_id: string;
  boxes: Box[];
  lines: Line[];
  summary: {
    boxes: number;
    lines: number;
    links: number;
    unconnected_boxes: number;
    links_left_out: number;
  };
  complete: boolean;
  reading: string;
}

export interface Place {
  role: string;
  file_path: string;
  line: number | null;
  code: string | null;
  evidence_type: EvidenceType | null;
  rule_id: string | null;
}

export interface Side {
  total: number;
  places: Place[];
  complete: boolean;
}

export interface LinkEvidence {
  evidence_type: EvidenceType | null;
  rule_id: string | null;
  declared_in: string | null;
  details: Record<string, unknown>;
  contract?: {
    id: string;
    name: string;
    kind: string;
    declared_at: { file_path: string | null; line: number | null };
    uses: Side;
    provides: Side;
  };
}

export interface LineEvidence {
  format: string;
  level: 'line-evidence';
  repo_url: string;
  snapshot_id: string;
  line: { id: string; kind: string; reads_as: string; from: string; to: string };
  links: LinkEvidence[];
  status: 'succeeded' | 'not_found';
}

export interface Repository {
  repo_url: string;
  snapshot_id: string;
  completed_at: string | null;
  commits: string[];
}

/** Plain words for the evidence types, as the product shows them. */
export const EVIDENCE_WORDS: Record<string, string> = {
  resolved: 'resolved',
  pattern_matched: 'pattern-matched',
  name_matched: 'name-matched',
};

/** Plain words for component kinds. */
export function kindWords(kind: string): string {
  return kind.replace(/_/g, ' ').replace(/\bk8s\b/, 'Kubernetes');
}

/** Contract kinds read as words: "HttpRoute" -> "HTTP route". */
export function contractKindWords(kind: string): string {
  return kind
    .replace(/([a-z])([A-Z])/g, '$1 $2')
    .replace(/^Http\b/, 'HTTP')
    .replace(/^Db\b/, 'database')
    .toLowerCase()
    .replace(/^http\b/, 'HTTP');
}
