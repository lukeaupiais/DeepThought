/**
 * The view format the DeepThought view service returns (deepthought.view/1).
 * A view is plain JSON, so it can also be saved and opened without a server.
 */
export const VIEW_FORMAT = 'deepthought.view/1';

export type EvidenceType = 'resolved' | 'pattern_matched' | 'name_matched' | string;

/** Where a view opens: a component, a folder or file in it, a declaration. */
export interface Opening {
  component?: string;
  path?: string;
  symbol?: string;
}

export interface Box {
  id: string;
  name: string;
  kind: string;
  /** package | deployment on the service map; inside | outside | contract inside a component. */
  group: string;
  /** Inside a component: the box holds only test files. */
  test?: boolean;
  root: string | null;
  manifest: string | null;
  files: number;
  /** Another box has the same name and kind: tell them apart by manifest. */
  shared_name: boolean;
  /** The view this box opens into, when it has one. */
  open?: Opening;
  file_path?: string;
  line?: number | null;
  /** Stored links between code inside this one box. */
  links_within?: number;
  /** On a large map: how many boxes point at this one, its lines not drawn. */
  used_by?: number;
  /** Contracts behind a box that stands for every contract of one kind. */
  contracts?: number;
  /** Other running parts that use the contracts behind this box. */
  also_used_by?: string[];
  /** Data-flow view: how many components touch this contract, and whether more than one does. */
  components?: number;
  shared?: boolean;
  /** Field path: the component a field or column lives in, the steps from the start, and the start itself. */
  component?: string | null;
  step?: number;
  start?: boolean;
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
  /** Inside a component: links per kind and per stored relationship. */
  groups?: Record<string, number>;
  relationships?: Record<string, number>;
}

/** A plan drawn on a view: its verdict and how many places it names. */
export interface PlanSummary {
  name: string;
  title: string | null;
  verdict: string;
  summary: string;
  places: Partial<Record<PlaceRole, number>>;
  complete: boolean;
  /** A plan kept in the graph (refined in rounds, every change a commit). */
  source?: 'graph';
  /** Its branch: ``main`` once a person accepted it, else the agent's ``draft``. */
  branch?: string;
  /** How many steps it has. */
  steps?: number;
  /** Made on another snapshot than the one in view. */
  other_snapshot?: boolean;
  /** A graph plan's proposed code, counted by what it does. */
  planned?: Partial<Record<PlannedRole, number>>;
  /** When a diff sits beside the plan: that change reviewed against it. */
  review?: {
    verdict: string;
    summary: string;
    places: Record<ReviewRole, number>;
    complete: boolean;
  };
}

export type PlanRole = 'edit' | 'gap' | 'covered';
export type ReviewRole = 'done' | 'missing' | 'unplanned';
/** A graph plan's decision on a place it reaches (``open``: none yet). */
export type DecisionRole = 'change' | 'covered' | 'not_affected' | 'open';
/** What a graph plan's proposed code does to the code drawn in a box. */
export type PlannedRole = 'added' | 'removed' | 'changed';
export type PlaceRole = PlanRole | ReviewRole | DecisionRole | PlannedRole;

/** Places a plan names, counted on the box each is drawn in, by role. */
export type Marks = Record<string, Partial<Record<PlaceRole, number>>>;

/**
 * How each role reads on a box, most urgent first: what a plan misses, then
 * what a reviewed change leaves out, then what was done.
 */
export const BADGES: { role: PlaceRole; words: string; tone: 'bad' | 'warn' | 'edit' | 'ok' }[] = [
  { role: 'gap', words: 'open', tone: 'bad' },
  { role: 'missing', words: 'missing', tone: 'bad' },
  { role: 'unplanned', words: 'unplanned', tone: 'bad' },
  { role: 'edit', words: 'planned', tone: 'edit' },
  { role: 'done', words: 'done', tone: 'ok' },
  { role: 'covered', words: 'covered', tone: 'ok' },
];

/** How a graph plan's decisions read, in the order a planner works them. */
export const DECISIONS: { role: DecisionRole; words: string; tone: 'bad' | 'edit' | 'ok' | 'quiet' }[] = [
  { role: 'open', words: 'open', tone: 'bad' },
  { role: 'change', words: 'change', tone: 'edit' },
  { role: 'covered', words: 'covered', tone: 'quiet' },
  { role: 'not_affected', words: 'not affected', tone: 'quiet' },
];

/** How a plan's proposed code reads on a box: what it adds, takes away, changes. */
export const PLANNED: { role: PlannedRole; words: string; sign: string; tone: 'add' | 'gone' | 'change' }[] = [
  { role: 'added', words: 'add', sign: '+', tone: 'change' },
  { role: 'removed', words: 'remove', sign: '−', tone: 'change' },
  { role: 'changed', words: 'modify', sign: '~', tone: 'change' },
];

/** A link a plan proposes to add or take away, between two drawn boxes. */
export interface PlannedLine {
  from: string;
  to: string;
  type: string | null;
  removes: boolean;
  /** The link starts or ends at code the plan adds. */
  new_from: boolean;
  new_to: boolean;
  steps: string[];
}

/** One proposed change of a graph plan's overlay, placed in the code. */
export interface OverlayEntry {
  step: string;
  op: 'add' | 'remove' | 'modify' | 'link' | 'unlink' | 'replace';
  aspect?: 'name' | 'location' | 'signature' | 'behaviour' | null;
  target?: string | null;
  node?: { name?: string | null; qualified_name?: string | null; file?: string | null; line?: number | null } | null;
  name?: string | null;
  to?: string | null;
  to_is_new?: boolean;
  name_taken_in?: string;
  note?: string;
  anchor?: string | null;
  component_name?: string | null;
  links: { type: string; to: string; resolved?: 'proposed' | { name?: string | null; qualified_name?: string | null; file?: string | null; line?: number | null } | null; exists?: boolean; component_name?: string | null }[];
}

export function badgeTexts(marks: Partial<Record<PlaceRole, number>>): { text: string; tone: string }[] {
  return BADGES.filter((b) => marks[b.role]).map((b) => ({ text: `${marks[b.role]} ${b.words}`, tone: b.tone }));
}

export interface PlanFile {
  name: string;
  title: string | null;
  edits: number | null;
  error: string | null;
  /** A diff sits beside the plan, so it is drawn as a review of that change. */
  review?: boolean;
  /** Kept in the graph: its branch and how many commits it has. */
  source?: 'graph';
  branch?: string;
  commits?: number | null;
  snapshot?: string | null;
}

export interface PlanPlace {
  role: PlaceRole;
  name: string | null;
  kind: string | null;
  file: string | null;
  line: number | null;
  edits: string[];
  evidence_type: EvidenceType | null;
  /** A graph plan's reason for its decision. */
  reason?: string;
}

export interface PlanEdit {
  id: string;
  op: string;
  target: string;
  note?: string;
  status: string;
  reason?: string;
  resolved?: { name: string; kind: string; file?: string; line?: number };
  must_change?: { places: number; covered: number; not_covered: number };
  retest?: { dependents?: number; files?: number };
}

export interface PlanView {
  format: string;
  level: 'plan';
  name: string;
  report: {
    verdict: string;
    summary: string;
    title?: string;
    edits: PlanEdit[];
    scope_gap: { places: number; truncated: boolean };
    covered: { places: number; truncated: boolean };
  };
  review: {
    verdict: string;
    summary: string;
    edits: { id: string; op: string; target: string; status: string }[];
    planned_not_done: { count: number };
    done_not_planned: { count: number; truncated: boolean };
    users_left_unchanged: { count: number; truncated: boolean };
    added_files?: string[];
    unanalyzed_files?: string[];
  } | null;
  /** On the live picture: the base the working copy's edits were reviewed against. */
  reviewed_against?: { ref: string; commit: string; snapshot_id: string };
  /** A graph plan on the live picture: the working copy checked against it on every save. */
  conformance?: PlanConformance;
  places: PlanPlace[];
}

/** A graph plan checked against newer code: each step done or missing, what no step proposes, and each decided place. */
export interface PlanConformance {
  before: string;
  after: string;
  summary: string;
  changes: { step: string; change: string; status: string; detail: string }[];
  unplanned_added: string[];
  unplanned_removed: string[];
  decisions: {
    done: number;
    kept: number;
    missed: { place: string; name: string | null; verdict: string; code: string }[];
    contradicted: { place: string; name: string | null; verdict: string; code: string }[];
    open_changed: { place: string; name: string | null; verdict: string; code: string }[];
    unplanned_changed: string[];
  };
}

export interface ServiceMap {
  format: string;
  level: 'services';
  plan?: PlanSummary;
  marks?: Marks;
  planned_lines?: PlannedLine[];
  /** What the plan says on each drawn box: decisions and proposed changes, most pressing first. */
  plan_notes?: Record<string, { total: number; notes: { role: string; name?: string | null; reason?: string | null; file?: string | null; line?: number | null }[] }>;
  /** Parts the plan adds that are not in the code yet. */
  planned_boxes?: { id: string; name: string }[];
  /** A plan layer's decisions, joined to the boxes they are about. */
  decisions?: { id: string; title: string; status?: string | null; about: string[] }[];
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

export interface InsideView {
  format: string;
  level: 'inside';
  plan?: PlanSummary;
  marks?: Marks;
  planned_lines?: PlannedLine[];
  /** What the plan says on each drawn box: decisions and proposed changes, most pressing first. */
  plan_notes?: Record<string, { total: number; notes: { role: string; name?: string | null; reason?: string | null; file?: string | null; line?: number | null }[] }>;
  /** Parts the plan adds that are not in the code yet. */
  planned_boxes?: { id: string; name: string }[];
  /** A plan layer's decisions, joined to the boxes they are about. */
  decisions?: { id: string; title: string; status?: string | null; about: string[] }[];
  repo_url: string;
  snapshot_id: string;
  scope: {
    component: string;
    component_name: string;
    component_kind: string;
    path: string;
    symbol: string | null;
    kind: 'folder' | 'file' | 'declaration';
    name: string;
  };
  /** From the service map down to this view; each step opens its view. */
  trail: { name: string; open: Opening }[];
  boxes: Box[];
  lines: Line[];
  summary: {
    boxes: number;
    lines: number;
    links: number;
    links_within_boxes: number;
    unconnected_boxes: number;
    files_in_view: number;
  };
  complete: boolean;
  reading: string;
}

export interface DataView {
  format: string;
  level: 'data';
  repo_url: string;
  snapshot_id: string;
  boxes: Box[];
  lines: Line[];
  summary: {
    boxes: number;
    lines: number;
    links: number;
    contracts: number;
    shared_contracts: number;
    unconnected_boxes: number;
    links_left_out: number;
  };
  complete: boolean;
  reading: string;
  plan?: undefined;
  marks?: undefined;
}

/** The path of one field or column: where its value is copied and stored, and who writes and reads it. */
export interface FieldView {
  format: string;
  level: 'field';
  repo_url: string;
  snapshot_id: string;
  start: string;
  boxes: Box[];
  lines: Line[];
  summary: {
    boxes: number;
    lines: number;
    links: number;
    places: number;
    components: number;
    unconnected_boxes: number;
    links_left_out: number;
  };
  complete: boolean;
  reading: string;
  /** With a plan: its decisions on the fields, columns and parts drawn. */
  plan?: PlanSummary;
  marks?: Marks;
  plan_notes?: Record<string, { total: number; notes: { role: string; name?: string | null; reason?: string | null; file?: string | null; line?: number | null }[] }>;
}

export type View = ServiceMap | InsideView | DataView | FieldView;

export interface Site {
  name: string | null;
  file: string | null;
  line: number | null;
  kind: string | null;
}

export interface InsideLink {
  relationship: string;
  reads_as: string;
  evidence_type: EvidenceType;
  rule_id: string | null;
  /** The line of the link itself (the call, the import, the use). */
  at: number | null;
  source: Site;
  target: Site;
}

export interface InsideEvidence {
  format: string;
  level: 'inside-evidence';
  line: { id: string; from: string; to: string; kind: string; reads_as: string; links: number };
  links: InsideLink[];
  total: number;
  complete: boolean;
  status: string;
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
    .replace(/^http\b/, 'HTTP')
    .replace(/^grpc\b/, 'gRPC')
    .replace(/^graphql\b/, 'GraphQL')
    .replace(/^json rpc\b/, 'JSON-RPC');
}

/** What a box is called on the canvas and in the details. */
export function boxLabel(box: Box): string {
  if (box.group === 'contract' && box.contracts !== undefined) {
    // Data flow: the unshared contracts of one kind that one component uses.
    if (box.components !== undefined) return `${box.contracts} ${contractKindWords(box.kind)}s ${box.name}`;
    return `${contractKindWords(box.kind)}s (${box.contracts})`;
  }
  return box.name;
}

/** What kind of thing a box is, in words. */
export function boxKindWords(box: Box): string {
  const words = box.group === 'contract' ? contractKindWords(box.kind) : kindWords(box.kind);
  if (box.components === undefined) return words;
  return `${words} · ${box.components} component${box.components === 1 ? '' : 's'}`;
}

/** The small line under a box's name: kind, size, place and links inside. */
export function boxMeta(box: Box): string {
  const parts = [boxKindWords(box)];
  if (box.files > 1 || (box.kind === 'folder' && box.files > 0)) {
    parts.push(`${box.files} file${box.files === 1 ? '' : 's'}`);
  }
  if (box.line) parts.push(`line ${box.line}`);
  if (box.group === 'datum' && box.component) parts.push(`in ${box.component}`);
  if (box.links_within) parts.push(`${box.links_within} link${box.links_within === 1 ? '' : 's'} inside`);
  if (box.used_by) parts.push(`used by ${box.used_by}`);
  return parts.join(' · ');
}

/** The Lens: what the code at the cursor is part of. */
export interface LensComponent {
  id: string;
  name: string;
  kind: string | null;
}

export interface LensPlace {
  name: string | null;
  qualified_name: string | null;
  kind: string | null;
  file: string | null;
  line: number | null;
  component: LensComponent | null;
  /** In another component than the code at the cursor. */
  elsewhere: boolean;
  /** In a test file. */
  test?: boolean;
  evidence_type: EvidenceType;
}

export interface LensFlow {
  count: number;
  complete: boolean;
  items: (LensPlace & { relations: string[]; at: number[] })[];
}

export interface LensView {
  format: string;
  level: 'lens';
  repo_url: string;
  snapshot_id: string;
  here: {
    name: string | null;
    qualified_name: string;
    kind: string | null;
    file: string;
    line: number;
    end_line: number | null;
    members: number;
    component: LensComponent | null;
  };
  flow: { callers: LensFlow; callees: LensFlow };
  coupling: {
    contract: { id: string; name: string; kind: string | null };
    here: string[];
    others: (LensPlace & { role: string; via: string[] })[];
    other_count: number;
    other_components: number;
  }[];
  impact: LensImpact | null;
  /** Its fields whose values travel to other fields or columns. */
  fields?: { id: string; name: string; line: number | null; links: number }[];
  reading: string;
}

export interface PathBox {
  id: string;
  name: string;
  kind: string | null;
  /** A contract the walk ends at (a store written, a request nothing in the repository handles). */
  contract?: boolean;
}

export interface PathLeg {
  number: number;
  relation: 'REQUESTS' | 'PUBLISHES' | 'WRITES' | 'WRITES_COLUMN' | string;
  contract: { id: string; name: string; kind: string | null };
  from: PathBox;
  to: PathBox;
  at: { file: string | null; line: number | null };
  /** Code found answering it, and the one the walk went on from. */
  handlers: number;
  handler: { id: string; name: string | null; file: string | null; line: number | null } | null;
  /** The walk went on from the handler and found more legs. */
  followed: boolean;
}

export interface RequestPathView {
  format: string;
  level: 'request-path';
  here: { name: string | null; qualified_name: string; kind: string | null; file: string; line: number };
  start: PathBox;
  legs: PathLeg[];
  left_out: number;
  reading: string;
}

export interface LensImpactView {
  format: string;
  level: 'lens-impact';
  qualified_name: string;
  impact: LensImpact | null;
}

export interface LensImpact {
    dependents: number;
    files: number;
    entry_points: Record<string, number>;
    by_component: { id: string; dependents: number; entry_points: Record<string, number> }[];
    groups: {
      id: string;
      role: string;
      count: number;
      file?: string;
      examples: { entry?: string; line?: number; serves?: string; chain?: string; caught_at?: string }[];
    }[];
    groups_left_out: number;
    crosses_contracts: string[];
    walk: string | null;
    unlinked_calls: number;
}

/** Boxes whose value can be followed as a field path: a field, or a column. */
export function followsAsField(box: Box): boolean {
  if (box.group === 'datum') return true;
  return box.group === 'inside' && box.kind.toLowerCase() === 'field';
}

/**
 * Short names for a zoomed-out map: the last part of each box's name by
 * path, with as many parts before it as tell two boxes apart (and the
 * part before a very short last part). Names that are not paths are kept
 * whole.
 */
export function shortNames(boxes: Box[]): Map<string, string> {
  const parts = new Map(boxes.map((b) => [b.id, boxLabel(b).split('/').filter(Boolean)]));
  const short = new Map<string, string>();
  // A last part of a few letters ("api", "go") says little on its own.
  const take = new Map(
    boxes.map((b) => {
      const p = parts.get(b.id)!;
      return [b.id, p.length > 1 && p[p.length - 1].length < 4 ? 2 : 1];
    }),
  );
  for (let round = 0; round < 6; round += 1) {
    const seen = new Map<string, string[]>();
    for (const b of boxes) {
      const p = parts.get(b.id)!;
      const name = p.length ? p.slice(-take.get(b.id)!).join('/') : boxLabel(b);
      short.set(b.id, name);
      seen.set(name, [...(seen.get(name) ?? []), b.id]);
    }
    let clash = false;
    for (const ids of seen.values()) {
      if (ids.length < 2) continue;
      for (const id of ids) {
        if (take.get(id)! < parts.get(id)!.length) {
          take.set(id, take.get(id)! + 1);
          clash = true;
        }
      }
    }
    if (!clash) break;
  }
  return short;
}

/** The drawn architecture: layers top to bottom. */
export type Layer = 'clients' | 'entry' | 'services' | 'background' | 'data';
export const LAYER_ORDER: Layer[] = ['clients', 'entry', 'services', 'background', 'data'];

/** A box of the drawn architecture: an area (system level) or a runnable part. */
export interface DrawnBox extends Box {
  layer: Layer;
  /** What its code does, in words; why it sits in its layer. */
  role?: string;
  role_known?: boolean;
  /** Deploy units drawn as this box. */
  runs_as?: { id: string; name: string; kind: string }[];
  area: string;
  area_name?: string;
  /** In an area view: a box of another area this area talks to. */
  outside: boolean;
  /** System level: the boxes of this area, and how many sit in each layer. */
  members?: string[];
  /** System level: the area's parts by name, busiest first. */
  part_names?: string[];
  layers?: Partial<Record<Layer, number>>;
}

export interface DrawnLine extends Line {
  /** What flows along the line, in words: "calls · 3 HTTP routes". */
  label: string;
  /** The service-map lines behind it. */
  members: string[];
  line_kinds: string[];
  crosses_areas: boolean;
}

export interface ArchitectureView {
  format: string;
  level: 'system' | 'area';
  repo_url: string;
  snapshot_id: string;
  area: { id: string; name: string } | null;
  areas: { id: string; name: string; boxes: number; suggested?: boolean; declared?: boolean }[];
  /** How the areas were chosen, and the other groupings a person can pick. */
  grouping?: Grouping;
  layers: { id: Layer; name: string }[];
  boxes: DrawnBox[];
  lines: DrawnLine[];
  /** Packages that only build into others: listed, not drawn. */
  built_in: { id: string; name: string; kind: string }[];
  summary: {
    drawn_boxes: number;
    areas: number;
    role_from_evidence: number;
    by_layer: Record<Layer, number>;
    built_in: number;
    /** Parts whose own folder is test or example code, not drawn. */
    test_parts?: number;
    folded_deploy_units: number;
    links_inside_boxes: number;
  };
  reading: string;
  /** With a plan: what it is and its places counted on each drawn box. */
  plan?: PlanSummary;
  marks?: Marks;
  planned_lines?: PlannedLine[];
  /** What the plan says on each drawn box: decisions and proposed changes, most pressing first. */
  plan_notes?: Record<string, { total: number; notes: { role: string; name?: string | null; reason?: string | null; file?: string | null; line?: number | null }[] }>;
  /** Parts the plan adds that are not in the code yet. */
  planned_boxes?: { id: string; name: string }[];
  /** A plan layer's decisions, joined to the boxes they are about. */
  decisions?: { id: string; title: string; status?: string | null; about: string[] }[];
}

/** One way to group the running parts into areas. */
export interface GroupingChoice {
  /** owner, namespace, compose_profile (declared), folder, links (suggested). */
  by: string;
  /** Where the groups come from, in words: "owners declared in CODEOWNERS". */
  words: string;
  declared: boolean;
  /** Whether it groups the parts (a group per part, or few parts grouped, does not). */
  groups_parts: boolean;
  groups?: number;
  grouped?: number;
  /** Runtime lines between two parts, and of them how many stay inside one area. */
  lines?: number;
  lines_inside?: number;
}

export interface Grouping {
  /** The grouping drawn; null when the system is small enough for one picture. */
  by: string | null;
  words: string | null;
  choices: GroupingChoice[];
}

/** The view a line of code opens, and why. */
export interface OpenAt {
  level: 'system' | 'area' | 'service' | 'data' | 'code' | null;
  reason: string;
  component?: string | null;
  /** The box the component is drawn as, and its area. */
  drawn?: string | null;
  area?: string | null;
  /** For a call into another component: that component. */
  toward?: string;
  /** For a line touching a contract: the contract. */
  contract?: string;
  lens?: { path: string; line: number } | null;
}

/** A file's text for the code pane (`GET /api/source`). */
export interface SourceText {
  path: string;
  /** The 1-based line of `lines[0]`. */
  first: number;
  lines: string[];
  /** Lines in the whole file. */
  total: number;
  /** The file on disk is no longer the one indexed: the picture is older than the code. */
  changed: boolean;
  available: boolean;
  /** Why the text is not available. */
  reason?: string;
}

/** One link leaving a line of code (`GET /api/source/links`). */
export interface SourceLink {
  line: number;
  /** The stored relationship: REQUESTS, HANDLES, READS, CALLS, ... */
  relation: string;
  id: string;
  name: string;
  kind: string | null;
  /** A contract (a route, table, topic) rather than a declaration. */
  contract: boolean;
  /** Where a declaration it calls is. */
  file?: string | null;
  target_line?: number | null;
}

export interface SourceLinks {
  path: string;
  links: SourceLink[];
}

/** One thing found by the go-to-anything box (``/api/search``). */
export interface SearchResult {
  group: 'service' | 'contract' | 'file' | 'code';
  /** A component or contract id, a file path, or a declaration id. */
  id: string;
  name: string;
  /** The component, contract or declaration kind. */
  kind: string | null;
  /** Where it is; for a contract, the first line of code that uses it. */
  file?: string | null;
  line?: number | null;
  /** How many declarations use it (files carry none). */
  uses: number | null;
}

export interface SearchView {
  text: string;
  results: SearchResult[];
}

/** A plan colour (docs/plan-vocabulary.md): needs you, the plan changes it, settled. */
export type PlanTone = 'red' | 'indigo' | 'grey';

/** One step of a flow (`GET /api/view/flows`). */
export interface FlowStep {
  kind: 'reads' | 'writes' | 'checks' | 'requests' | 'sends' | 'setting' | 'takes' | 'answers' | 'planned';
  target: string | null;
  /** Columns read or written; for a check, what it tests (`fails`, `answer`, `value`, `missing`). */
  detail?: string | null;
  /** A check that stops the flow when it holds. */
  stops?: boolean;
  /** The statement it stops by, as written (`raise HTTPException(status_code=404)`). */
  stops_with?: string | null;
  file: string | null;
  line: number | null;
  /** The declaration the step is in. */
  within: string | null;
  /** The code that handles what a request or message step sends, and its part. */
  to?: { id: string; name: string | null; file: string | null; line: number | null; component: { id: string; name: string; kind: string | null } | null };
  plan?: PlanTone;
  /** A planned step: why the plan adds it. */
  reason?: string | null;
}

/** What one entry of a component does, step by step. */
export interface Flow {
  id: string;
  name: string;
  file: string;
  line: number;
  /** The routes, methods and messages it handles; none: no known trigger. */
  triggers: { relation: 'HANDLES' | 'CONSUMES'; id: string; name: string; line: number | null }[];
  steps: FlowStep[];
  left_out: number;
  signature: string[];
  /** Calls the graph could not follow (libraries, dynamic calls). */
  unresolved: number;
  code: number;
  plan?: PlanTone;
  plan_counts?: Record<PlanTone, number>;
  /** What the plan's layer does to the flow's behaviour (docs/plan-vocabulary.md). */
  change?: FlowChange;
}

export interface FlowChange {
  mark: 'proven' | 'added' | 'removed' | 'blind' | 'look here';
  /** Signature lines the plan adds and removes (proven). */
  added?: string[];
  removed?: string[];
  /** The whole signature of a flow only one side has (added, removed). */
  signature?: string[];
  /** The changed declarations the flow runs. */
  changed_code?: string[];
  /** Data it reads that a changed flow writes (look here). */
  reads_changed_data?: string[];
  /** The route or message it handles, whose sender the plan changes (look here). */
  trigger_changed?: string;
  /** Calls nothing linked in the flow (blind). */
  blind?: number;
}

export interface FlowsView {
  format: string;
  repo_url: string;
  snapshot_id: string;
  component: { id: string; name: string | null };
  flows: Flow[];
  left_out: number;
  /** With a plan: how many flows take each colour. */
  plan?: Record<PlanTone, number>;
}

/** One stop of a journey: a place in the code and the hop that brought the value there. */
export interface JourneyStop {
  number: number;
  /** writes, holds, reads, answers, receives, uses, ... */
  verb: string;
  /** The drawn part the place is in, if any. */
  part: { id: string; name: string; kind: string | null } | null;
  code: { id: string; name: string | null; kind: string | null } | null;
  file: string | null;
  line: number | null;
  /** The relationship that reached the place. */
  how: string | null;
  evidence_type: string | null;
  /** The contract the value crossed to get here (a route, a topic). */
  across: { id: string; name: string | null; kind: string | null } | null;
  /** The fields a row read here copies the value into (Item.Price). */
  fills?: { name: string; file: string | null; line: number | null }[];
}

/** The journey of one field, column or contract (`GET /api/view/journey`). */
export interface JourneyView {
  format: string;
  level: 'journey';
  repo_url: string;
  snapshot_id: string;
  subject: { id: string; name: string | null; kind: string | null; file: string | null; line: number | null };
  /** The main line, in order. */
  stops: JourneyStop[];
  /** Other branches of the walk, each beside the stop it leaves from (`before`: it leads into that stop). */
  branches: { at: number; before: boolean; stops: JourneyStop[] }[];
  /** The parts the main line passes through, in order. */
  parts: { id: string; name: string; kind: string | null }[];
  left_out: number;
  complete: boolean;
}

/** One box's change since the base a picture is compared with (`/api/view/changes`). */
export interface ChangeMark {
  /** `changed`, `added`, `removed`, or `inside`: the box holds changed code. */
  change: string;
  /** A few words: the changed names, or "new file". */
  words: string;
  files: number;
  declarations: number;
}

/** A link between two parts (a service-map line) that differs from the base. */
export interface LineChange {
  /** The service-map line id: the same in every snapshot that draws it. */
  id: string;
  from: string;
  to: string;
  kind: string;
  reads_as: string;
  /** `added`, `removed`, or `changed` (the contracts it carries differ). */
  change: string;
  /** A few words: "new: uses · GET /items", "+POST /orders · −PUT /orders". */
  words: string;
}

/** What changed from a base snapshot to the one in view, keyed by box id. */
export interface ChangesView {
  repo_url: string;
  snapshot_id: string;
  base_snapshot_id: string;
  summary: { files: number; declarations: number; lines?: number };
  files: { path: string; change: string }[];
  marks: Record<string, ChangeMark>;
  /** Links between parts that were added, removed or changed. */
  lines?: LineChange[];
  /** Parts the base has and the snapshot in view no longer has. */
  removed_parts?: { id: string; name: string }[];
  /** Files saved since the snapshot was indexed, read alone and marked already. */
  read_since?: string[];
}

/** A watched workspace (`deepthought-graph view --live`), as `/api/live` reports it. */
export interface LiveStatus {
  repo_url: string;
  workspace: string;
  /** starting | indexing | ready | failed */
  state: string;
  error: string | null;
  /** The snapshot the last save was indexed into. */
  snapshot_id: string | null;
  version: number;
  indexed_at: string | null;
  seconds: number | null;
  /** The files the last re-index was for. */
  saved: string[];
  /** What the picture is compared with: HEAD, a branch or a commit. */
  base: { ref: string; commit: string | null; snapshot_id: string | null; state: string; error: string | null };
  changed_files: string[];
  changed_count: number;
  /** Saved files whose declarations are marked already, while the re-index catches up. */
  read_since?: { version: number; files: string[]; count: number; seconds: number | null };
}

/** A host's workspace folder in the viewer (``/api/workspace``). */
export interface WorkspaceState {
  /** The repository it is shown as. */
  repo: string;
  /** In the graph, being indexed for the first time, or failed to index. */
  state: 'ready' | 'indexing' | 'failed';
  error: string | null;
}
