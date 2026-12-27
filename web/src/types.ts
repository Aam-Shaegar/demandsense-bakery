export type Card = {
  sku: string;
  name: string;
  group: string;
  version: number;
  valid_from: string;
  tray: number;
  thaw: number;
  proof: number;
  bake: number;
  cool: number;
  temperature: number;
  life: number;
  price: number;
  cost: number;
  disposal: number;
  markdown: number;
  substitutes: string[];
  ingredients: Record<string, number>;
  approved: boolean;
};
export type Oven = {
  id: string;
  name: string;
  trays: number;
  temperatures: number[];
  available: boolean;
  setup: number;
  start_cost: number;
};
export type Reserve = { id: string; sku: string; units: number; due: string };
export type ShiftRef = { id: string; start: string; end: string };
export type Shift = ShiftRef & {
  store: string;
  ovens: Oven[];
  blanks: Record<string, number>;
  reserves: Reserve[];
  shelf_limit: Record<string, number>;
  staff: { start: string; end: string; people: number }[];
  regular_until: string | null;
  change_cost?: number;
};
export type Store = {
  id: string;
  name: string;
  timezone: string;
  daily_only: boolean;
};
export type Load = {
  id: string;
  oven: string;
  card: Card;
  start: string;
  trays: number;
};
export type Option = {
  units: number;
  expected_sales: number;
  margin: number;
  selected?: boolean;
  waste?: number;
  loads?: { sku: string; oven: string; at: string; trays: number }[];
};
export type Plan = {
  shift: string;
  revision: number;
  loads: Load[];
  state: "approved" | "draft";
  reason: string;
  model: string | null;
  snapshot: string | null;
  solver: string;
  advice: {
    alternatives?: Option[];
    substitution?: { none: Option | null; moderate: Option | null };
    manager_review?: boolean;
    margin?: number;
    warning?: string;
    costs?: {
      production: number;
      startup: number;
      overtime: number;
      change: number;
    };
    expected_disposal?: number;
    expected_waste?: number;
    forecast?: {
      source: string;
      fallback?: boolean;
      items: {
        sku_id: string;
        p10: number;
        p50: number;
        p90: number;
        status: string;
        deficit: number;
      }[];
    };
  };
};
export type Preparation = {
  plan: number;
  load: Load;
  thawing: string | null;
  proofing: string | null;
};
export type Batch = {
  plan?: number | null;
  load: Load;
  started: string;
  author: string;
  yielded: string | null;
  good: number;
  reject: number;
  placed: Record<string, number>;
};
export type Lot = {
  batch: string;
  sku: string;
  quantity: number;
  shelf: number;
  expires: string;
};
export type Balance = {
  fulfilled?: Record<string, number>;
  discrepancies?: Record<
    string,
    { sku: string; at: string; expected: number; actual: number }
  >;
  lots: Record<string, Lot>;
  sales: Record<string, { batch: string; units: number; estimated: boolean }[]>;
  batches: Record<string, Batch>;
  preparing?: Record<string, Preparation>;
  sold: number;
  revenue: number;
  produced: number;
  waste: number;
  conflicts: string[];
  closed: boolean;
};
export type Total = {
  day: string;
  name: string;
  store: string;
  shift: string;
  closed: boolean;
  revenue: number;
  costs: number;
  startup: number;
  disposal: number;
  overtime: number;
  margin: number;
  sold: number;
  produced: number;
  waste: number;
  waste_rate: number | null;
  absence: number;
  rejected: number;
  absence_by_sku: Record<string, number>;
  availability_known: boolean;
  unknown_minutes: number;
  deviations: number;
};
export type Facts = {
  key: string;
  at: string;
  revision: number;
  actor: string;
  source: string;
  detail: {
    kind: string;
    batch?: string;
    sku?: string;
    units?: number;
    good?: number;
    reject?: number;
    reason?: string;
    load?: Load;
  };
};
export type View = {
  data: {
    store: Store;
    shift: Shift;
    as_of: string;
    generation: number;
    revision: number;
    approved: Plan | null;
    cards: Record<string, Card>;
    balance: Balance;
    complete_to: string | null;
    cash_paused: boolean;
    unresolved: number;
  };
  latest: Plan | null;
  events: Facts[];
  totals: Total | null;
};
export type Brand = { name: string; accent: string };
export type Profile = {
  brand?: Brand | null;
  owner?: boolean;
  actor: string;
  roles: string[];
  network: string;
  now: string;
  stores: { store: Store; shifts: ShiftRef[] }[];
};
export type BatchAction = {
  key: string;
  kind:
    "thaw" | "proof" | "start" | "yield" | "shelf" | "waste" | "transfer_out";
  at: string;
  plan: number;
  batch: string;
  units: number;
  reject: number;
  reason?: string;
};
export type DisplayAction = {
  key: string;
  kind: "count" | "empty" | "restock";
  sku: string;
  at: string;
  units: number;
};
export type Action = BatchAction | DisplayAction;
export type Connection = {
  training: boolean;
  automatic: boolean;
  company?: boolean;
  initial?: boolean;
};
export type Work = {
  profile: Profile;
  view: View;
  pending: Action[];
  synced: number;
  info: Connection;
};
export type PanelProps = {
  work: Work;
  now: number;
  online: boolean;
  busy: boolean;
  run: (task: () => Promise<unknown>, message: string) => Promise<boolean>;
  sync: () => Promise<void>;
  notify: (msg: string, error?: boolean) => void;
  select: (store: string, shift: string, page?: string) => Promise<void>;
  record: (action: Action) => Promise<boolean>;
};
