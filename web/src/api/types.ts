export type Role = 'admin' | 'engineer' | 'programmer' | 'operator';
export const ALL_ROLES: Role[] = ['admin', 'engineer', 'programmer', 'operator'];

export interface User {
  id: number;
  username: string;
  full_name: string;
  is_active: boolean;
  can_start_machine: boolean;
  roles: Role[];
  created_at: string;
}

export interface TokenResponse {
  access_token: string;
  token_type: string;
  user: User;
}

export interface AuditEntry {
  id: number;
  timestamp: string;
  user_id: number | null;
  username: string | null;
  machine_id: number | null;
  program_id: number | null;
  program_hash: string | null;
  action: string;
  payload: Record<string, unknown>;
  result: string;
  error: string | null;
}

export interface AuditPage {
  total: number;
  items: AuditEntry[];
}

export type MachineState = 'in_service' | 'maintenance' | 'retired';
export type ToolType =
  | 'od_rough'
  | 'od_finish'
  | 'bore'
  | 'drill'
  | 'groove'
  | 'thread'
  | 'stopper'
  | 'parting'
  | 'face_groove'
  | 'id_groove'
  | 'other';
export const TOOL_TYPES: { value: ToolType; label: string }[] = [
  { value: 'od_rough', label: 'OD rough' },
  { value: 'od_finish', label: 'OD finish' },
  { value: 'bore', label: 'Bore' },
  { value: 'drill', label: 'Drill' },
  { value: 'groove', label: 'Groove' },
  { value: 'thread', label: 'Thread' },
  { value: 'stopper', label: 'Stopper' },
  { value: 'parting', label: 'Parting' },
  { value: 'face_groove', label: 'Face groove (axial)' },
  { value: 'id_groove', label: 'Bore groove (internal)' },
  { value: 'other', label: 'Other' },
];

export interface MachineLimits {
  max_turning_diameter: number | null;
  max_turning_length: number | null;
  max_bar_diameter: number | null;
  spindle_rpm_min: number | null;
  spindle_rpm_max: number | null;
  chuck_size: string | null;
  turret_stations: number | null;
}

export const LIMIT_FIELDS: {
  key: keyof MachineLimits;
  label: string;
  unit: string;
  kind: 'num' | 'int' | 'text';
}[] = [
  { key: 'max_turning_diameter', label: 'Max turning diameter', unit: 'mm', kind: 'num' },
  { key: 'max_turning_length', label: 'Max turning length', unit: 'mm', kind: 'num' },
  { key: 'max_bar_diameter', label: 'Max bar diameter', unit: 'mm', kind: 'num' },
  { key: 'spindle_rpm_min', label: 'Spindle speed min', unit: 'rpm', kind: 'int' },
  { key: 'spindle_rpm_max', label: 'Spindle speed max', unit: 'rpm', kind: 'int' },
  { key: 'chuck_size', label: 'Chuck size', unit: '', kind: 'text' },
  { key: 'turret_stations', label: 'Turret stations', unit: '', kind: 'int' },
];

export interface Tool {
  id: number;
  machine_id: number;
  station: number;
  tool_code: string;
  description: string;
  insert_type: string;
  nose_radius: number | null;
  tool_type: ToolType;
}

export interface Machine {
  id: number;
  key: string;
  name: string;
  make: string;
  model: string;
  controller: string;
  ip_address: string | null;
  focas_port: number;
  status: MachineState;
  bridge_id: string | null;
  remote_control_enabled: boolean;
  limits: MachineLimits;
  notes: string;
  created_at: string;
  updated_at: string;
  tools: Tool[];
  limits_missing: (keyof MachineLimits)[];
}

export interface Material {
  id: number;
  grade: string;
  bar_diameter: number;
  available_length: number | null;
  stock_quantity: number | null;
  quantity_unit: string;
  notes: string;
  created_at: string;
  updated_at: string;
}

export type MaterialField = 'grade' | 'bar_diameter' | 'available_length' | 'stock_quantity' | 'notes';

export interface ImportPreview {
  headers: string[];
  sample_rows: string[][];
  row_count: number;
  suggested_mapping: Record<MaterialField, string | null>;
  target_fields: MaterialField[];
}

export interface ImportReport {
  dry_run: boolean;
  created: number;
  updated: number;
  skipped: number;
  errors: number;
  rows: { row_number: number; status: string; message: string }[];
}

export type LiveState = 'online' | 'machine_unreachable' | 'stale' | 'offline';

export interface MachineStatusData {
  mode: string;
  run_state: 'idle' | 'running' | 'feed_hold' | 'stopped';
  alarm: boolean;
  alarms: { code: number; message: string }[];
  emergency: boolean;
  program_number: number | null;
  sequence_number: number | null;
  spindle_speed: number | null;
  feed_override: number | null;
  part_count: number | null;
  timestamp: string;
}

export interface LiveStatus {
  machine_id: number;
  state: LiveState;
  bridge_id: string | null;
  bridge_connected: boolean;
  machine_connected: boolean;
  driver: string | null;
  age_s: number | null;
  received_at: string | null;
  status: MachineStatusData | null;
  loaded_program: number | null;
  error: string | null;
  remote_control_enabled: boolean;
  stale_after_s: number;
}

export interface BridgeInfo {
  id: number;
  name: string;
  created_at: string;
  connected: boolean;
  connected_at: string | null;
  bridge_version: string | null;
  reported_machines: { id: string; driver: string }[];
  assigned_machines: string[];
}

export const oNumber = (n: number | null | undefined): string => (n ? `O${String(n).padStart(4, '0')}` : '–');

export type ProgramStatus = 'draft' | 'approved' | 'rejected' | 'retired';

export interface ProgramSummary {
  id: number;
  machine_id: number;
  machine_name: string;
  part_number: string;
  program_number: number;
  name: string;
  title: string;
  version: number;
  is_latest: boolean;
  sha256: string;
  status: ProgramStatus;
  source: string;
  source_note: string;
  approved_by_name: string | null;
  approved_at: string | null;
  proven: boolean;
  created_at: string;
  error_count: number;
  warning_count: number;
}

export interface Issue {
  code: string;
  severity: 'error' | 'warning' | 'info';
  message: string;
  line: number | null;
}

export interface ProgramDetail extends ProgramSummary {
  text: string;
  lines: string[];
  approved_hash: string | null;
  status_note: string;
  proven_note: string;
  validation: { ok: boolean; errors: Issue[]; warnings: Issue[]; infos: Issue[] };
  versions: { id: number; version: number; status: ProgramStatus; sha256: string; created_at: string }[];
  sendable_problem: string | null;
}

export type RunStatus = 'checklist' | 'send_failed' | 'sent' | 'running' | 'completed' | 'closed' | 'aborted';

export interface RunDetail {
  id: number;
  status: RunStatus;
  status_note: string;
  machine: { id: number; name: string; remote_control_enabled: boolean };
  program: {
    id: number;
    name: string;
    title: string;
    version: number;
    status: ProgramStatus;
    proven: boolean;
  };
  program_hash: string;
  part_number: string;
  required_material: {
    material_grade: string | null;
    bar_diameter: number | null;
    overall_length: number | null;
  } | null;
  material: { id: number; grade: string; bar_diameter: number; notes: string } | null;
  material_note: string;
  checklist: { key: string; label: string; ticked: boolean; by: string | null; at: string | null }[];
  created_at: string;
  sent_at: string | null;
  started_at: string | null;
  finished_at: string | null;
  start_mode: 'remote' | 'at_machine' | null;
  first_piece: {
    result: 'pass' | 'fail' | null;
    measurements: { feature: string; nominal: string; measured: string }[];
    notes: string;
    at: string | null;
  };
  live: LiveStatus;
  send_blockers: string[];
  start_blockers: string[];
  /** First-piece rows from the engineer-confirmed feature table (empty when none). */
  inspection_plan?: InspectionRow[];
}

export interface InspectionRow {
  feature: string;
  nominal: number | null;
  unit: string;
  min: number | null;
  max: number | null;
}

export interface RunSummary {
  id: number;
  status: RunStatus;
  operator: string | null;
  sent_at: string | null;
  started_at: string | null;
  finished_at: string | null;
  start_mode: 'remote' | 'at_machine' | null;
  first_piece_by: string | null;
  first_piece_at: string | null;
  machine_name: string;
  program_name: string;
  program_version: number;
  part_number: string;
  created_at: string;
  first_piece_result: 'pass' | 'fail' | null;
}

export interface ActionResponse {
  action: { action: string; result: 'ok' | 'rejected' | 'failed'; error: string | null };
  run: RunDetail;
}

export type CellValue = number | string | null;
export interface Cell {
  ai: CellValue;
  value: CellValue;
  confirmed: boolean;
}
export type FieldKind = 'mm' | 'deg' | 'text' | 'tol';
export interface FieldDef {
  key: string;
  label: string;
  kind: FieldKind;
}
export interface FeatureSchema {
  header: FieldDef[];
  feature_types: { type: string; label: string; fields: FieldDef[] }[];
}
export interface ContourPoint {
  /** mm from the front face (Z0) toward the back face */
  z: number;
  /** diameter at that point, mm */
  d: number;
  segment: 'start' | 'line' | 'arc';
  radius: number | null;
  evidence: string;
}
export interface FeatureTableData {
  header: Record<string, Cell>;
  features: { type: string; fields: Record<string, Cell> }[];
  /** The part point by point as the AI read it (a second description, cross-checked). */
  contour?: { outer: ContourPoint[]; inner: ContourPoint[] } | null;
  /** Features a lathe alone cannot make, as geometry (drawn in the 3D model, not cut). */
  solid?: SolidFeature[];
}
/** A non-turned feature: z in mm from the front face, angle around the axis (0 = top). */
export interface SolidFeature {
  kind:
    | 'cross_hole'
    | 'saddle'
    | 'flat'
    | 'hex'
    | 'square'
    | 'slot'
    | 'keyway'
    | 'face_hole'
    | 'face_groove'
    | 'knurl'
    | 'spline'
    | 'other';
  z: number | null;
  z_from: number | null;
  z_to: number | null;
  diameter: number | null;
  diameter_end: number | null;
  width: number | null;
  depth: number | null;
  radius: number | null;
  across_flats: number | null;
  pcd: number | null;
  angle: number | null;
  tilt: number | null;
  count: number;
  through: boolean;
  end: 'front' | 'back' | null;
  evidence: string;
}
export interface FeatureTable {
  id: number;
  part_number: string;
  drawing_ref: string;
  source: string;
  status: 'draft' | 'confirmed';
  data: FeatureTableData;
  unconfirmed: string[];
  confirmed_by_name: string | null;
  confirmed_at: string | null;
  updated_at: string;
  programs: { id: number; name: string; version: number; status: ProgramStatus; machine_id: number }[];
}
export interface FeatureTableSummary {
  id: number;
  part_number: string;
  drawing_ref: string;
  status: 'draft' | 'confirmed';
  features: number;
  unconfirmed: number;
  confirmed_by_name: string | null;
  confirmed_at: string | null;
  material_grade: string | null;
  bar_diameter: number | null;
}

// ---------------------------------------------------------------- drawing to program
export interface Drawing {
  id: number;
  part_number: string;
  filename: string;
  content_type: string;
  size: number;
  sha256: string;
  uploaded_by_name: string;
  uploaded_at: string;
  autofill?: (KnownDrawingInfo & { filled: boolean; message: string }) | null;
}

export interface KnownDrawingInfo {
  part_number: string;
  title: string;
  read_by: string;
  not_on_drawing: string[];
  not_in_table: string[];
  aliases?: string[];
  not_lathe?: string;
  bar_estimate?: { value: number; note: string } | null;
  back_note?: string;
  ai?: boolean; // values are AI suggestions (two agents), not a hand-checked drawing
  questions?: string[];
  /** AI read running in the background (poll /drawings/ai-jobs/{job_id}). */
  job_id?: string;
  /** Agent 1's 3D shape analysis, as checked by agent 2. */
  shape_3d?: {
    summary: string;
    max_diameter: number | null;
    length: number | null;
    ends: string[];
    non_turned: string[];
  } | null;
  feature_list?: string[];
  check_counts?: { ok: number; wrong: number; unsupported: number; unclear: number } | null;
  verify_rounds?: number | null;
  /** Callouts (dimensions, notes, GD&T) the checking agent listed on the drawing. */
  callouts?: number | null;
  /** Highest inspection balloon number on the drawing. */
  balloons?: number | null;
  /** Callouts, balloons and printed numbers the AI could not account for: check them. */
  unaccounted?: string[] | null;
  /** The model that read it (claude-sonnet-5-5, claude-opus-5-5). */
  model?: string | null;
  /** Tokens this read used, and the approximate cost (US$, list price). */
  usage?: {
    calls: number;
    input: number;
    output: number;
    cache_write: number;
    cache_read: number;
    cost_usd: number;
  } | null;
  verdict?: string | null;
}

/** Progress of a two-agent AI read of a drawing. */
export interface AiJob {
  id: string;
  part_number: string;
  status: 'running' | 'done' | 'failed';
  stage: 'queued' | 'extract' | 'verify' | 'done' | 'failed';
  round: number;
  elapsed: number;
  info: KnownDrawingInfo & { filled: boolean; message: string };
}

export interface Suggestion {
  value: number | string;
  source:
    | 'last saved'
    | 'proven program'
    | 'proven program for this part'
    | 'machine tool list'
    | 'standard'
    | 'standard turret (machine tool list not entered)';
  note: string;
}

export interface GenParam {
  key: string;
  label: string;
  unit: string;
  kind: 'num' | 'int' | 'choice';
  choices: string[];
  hint: string;
  suggestion: Suggestion | null;
}

export interface GenOperation {
  key: string;
  label: string;
  tool_types: ToolType[];
  needed: boolean;
  tools: { tool_code: string; description: string; tool_type: ToolType }[];
  tool_suggestion: Suggestion | null;
  params: GenParam[];
}

export interface GenPlan {
  feature_table_id: number;
  part_number: string;
  table_status: 'draft' | 'confirmed';
  machine_id: number;
  machine_name: string;
  geometry_problems: string[];
  operations: GenOperation[];
  program_number: number;
  proven_programs: string[];
  controller_problem: string | null;
}

export interface GenPreview {
  ok: boolean;
  problems: string[];
  operations: {
    key: string;
    label: string;
    tool_code: string | null;
    rpm: number | null;
    summary: string;
    /** The program lines that make this operation (1-based, inclusive). */
    first_line?: number;
    last_line?: number;
  }[];
  text: string | null;
  validation: ProgramDetail['validation'] | null;
  toolpath: import('../components/ToolpathView').Toolpath | null;
  /** Finished first-clamping shape, for the 3D simulation's compare with the drawing. */
  drawing?: import('../sim/lathe/types').DrawingProfile | null;
  table_problem: string | null;
  controller_problem: string | null;
  notes: string[];
}
