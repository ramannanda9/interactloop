// The view catalog, mirroring interactloop/views.py (the server validates; we render).

export interface Item {
  label: string;
  detail: string;
  code?: string;
  lang?: string;
  more?: Answer[]; // questions asked about this item, answered in place
}

export interface Steps { type: "steps"; title?: string; items: Item[] }
export interface Cards { type: "cards"; title?: string; items: Item[] }
export interface Timeline { type: "timeline"; title?: string; items: (Item & { when: string })[] }
export interface TreeItem extends Item { children?: TreeItem[] }
export interface Tree { type: "tree"; title?: string; root?: string; items: TreeItem[] }
export interface Compare {
  type: "compare";
  title?: string;
  columns: string[];
  rows: (Item & { cells: string[] })[];
}
export type X = number | string;
export interface Series { name: string; points: [X, number][] }
export interface Chart {
  type: "chart";
  title?: string;
  kind: "line" | "bar";
  x_label: string;
  y_label: string;
  series: Series[];
  notes?: (Item & { x: X })[];
}
export interface ScatterPoint extends Item { x: number; y: number; group?: string }
export interface Scatter {
  type: "scatter";
  title?: string;
  x_label: string;
  y_label: string;
  x_log?: boolean;
  y_log?: boolean;
  groups?: string[];
  trend?: boolean;
  points: ScatterPoint[];
}
export interface SharePart extends Item { value: number }
export interface Share {
  type: "share";
  title?: string;
  unit?: string;
  bars: { label: string; total?: string; parts: SharePart[] }[];
}
export interface Param {
  name: string;
  label: string;
  min: number;
  max: number;
  step: number;
  value: number;
  unit?: string;
}
export interface WhatIf {
  type: "whatif";
  title?: string;
  params: Param[];
  formula: string;
  output: { label: string; unit?: string };
  insight?: string;
}

export interface DiagramNode extends Item { id: string }
/** Edges are tappable items in sequence diagrams (the messages), plain lines otherwise. */
export interface DiagramEdge { from: string; to: string; label?: string; detail?: string; more?: Answer[] }
export interface Diagram {
  type: "diagram";
  title?: string;
  kind: "flow" | "sequence" | "state";
  direction?: "TD" | "LR";
  nodes: DiagramNode[];
  edges: DiagramEdge[];
}

export type View = Steps | Cards | Timeline | Tree | Compare | Chart | Scatter | Share | WhatIf | Diagram;

/**
 * A turn, or an answer stored under an item. `pending` while it streams. The view is
 * optional (talk when talking is enough); `code` is a snippet under the text, and
 * `fixes` is the path of the earlier code it corrects.
 */
export interface Answer {
  id: string;
  ask?: string;
  say: string;
  view?: View;
  code?: string;
  lang?: string;
  fixes?: string;
  /** While pending: what's happening ("Searching the web for …", "Reading example.com…"). */
  status?: string;
  /** A command typed with "!" and what it printed; shown above the explanation. */
  output?: CommandOutput;
  /** Commands the answer suggests running in the folder; a chip puts one in the input. */
  commands?: string[];
  /** What was searched, and the sources used; `n` matches the [n] citations in the text. */
  searches?: string[];
  sources?: Source[];
  followups?: string[];
  /** Ideas from earlier conversations this answer built on, linked to where they came up. */
  builds_on?: (Place & { concept: string })[];
  pending?: boolean;
}

/** Where an idea came up: a conversation, and the answer or item in it. */
export interface Place {
  thread: string;
  title: string;
  /** JSON pointer in that thread: an answer ("/turns/0", "…/more/1") or an item. */
  path: string;
  /** Unix seconds. */
  last: number;
}

/** One idea remembered across conversations, from /api/memory. */
export interface Idea {
  id: string;
  name: string;
  summary: string;
  /** How many times an answer explained it. */
  times: number;
  /** Opened it, went deeper, or asked about it. */
  explored: boolean;
  last: number;
  /** Newest first, one per conversation. */
  places: Place[];
}

export interface ThreadState {
  turns: (Answer & { ask: string })[];
  opened: string[];
}

export const emptyState = (): ThreadState => ({ turns: [], opened: [] });

export interface CommandOutput {
  cmd: string;
  text: string;
  /** null: stopped after the time limit. */
  exit: number | null;
  cut: boolean;
}

export interface Source {
  url: string;
  title: string;
  n?: number;
}

/** Since the server started, from /api/usage. */
export interface Usage {
  calls: number;
  tokens_in: number;
  tokens_out: number;
  cost_usd: number;
  searches: Record<string, number>;
  cached: number;
}

/** What looking things up can do, from /api/info. */
export interface WebInfo {
  builtin: boolean;
  sources: string[];
  fetch: boolean;
  /** The folder answers may look through (where the server was started), or null. */
  folder: string | null;
}
