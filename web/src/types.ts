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
/** Separate findings (news, what's new) as headlines, in sections.
 * "stories" is its first name, still in saved conversations. */
export interface Finding extends Item { when?: string }
export interface Roundup {
  type: "roundup" | "stories";
  title?: string;
  sections: { title?: string; items: Finding[] }[];
}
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
  /** Flow only: boxes around nodes; edges may start or end at a group's id. */
  groups?: DiagramGroup[];
  /** Flow and state: the order the diagram plays in, a node or group id per step. */
  walk?: WalkStep[];
}
export interface WalkStep { at: string; note: string }
/** A stage, a layer, or a block that runs `repeat` times (drawn once). */
export interface DiagramGroup { id: string; label: string; nodes: string[]; repeat?: number }
/** Two or three views shown together, each with its own title. Never nested. */
export interface Panels { type: "panels"; title?: string; panels: View[] }

export type View = Steps | Cards | Roundup | Timeline | Tree | Compare | Chart | Scatter | Share | WhatIf | Diagram | Panels;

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
  builds_on?: (Place & { concept: string; id?: string })[];
  pending?: boolean;
  /** When it was asked, Unix seconds (answers made before this was kept have none). */
  at?: number;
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

/** One place an idea came up, from /api/memory/{id}/trail. */
export type TrailStep = Place & {
  /** First time it came up here, Unix seconds (`last`: the latest). */
  at: number;
  /** What happened: "asked", "explain", "deeper", "opened". */
  kinds: string[];
  /** The question asked here, or the label of the item opened. */
  asked: string;
  /** The item a question was asked about. */
  under: string;
  /** The conversation's question it grew from. */
  start: string;
};

/** A place on a topic's timeline. */
export type TopicStep = Omit<TrailStep, "at" | "last"> & {
  /** Unix seconds; null for answers made before answers kept their time. */
  at: number | null;
  last: number | null;
  /** Which of the matching ideas were explored here. */
  ideas: { id: string; concept: string; summary?: string }[];
  /** The sentence about the topic here (or the summary of the idea explained). */
  excerpt: string;
  /** Where that sentence is: the place, one of its items, or a paragraph ("…#p2"). */
  focus: string;
};

/** Every place any idea matching a search came up, from /api/memory/topic. */
export interface Topic {
  query: string;
  ideas: { id: string; concept: string; aka: string[] }[];
  steps: TopicStep[];
}

export interface Trail {
  id: string;
  concept: string;
  summary: string;
  steps: TrailStep[];
}

/** The side panel: what this conversation explored (its questions); the ideas explored
 * across conversations, in topics; where a topic's ideas were explored; or where one
 * idea came up. */
export type Explore =
  | { kind: "conversation" }
  | { kind: "map" }
  | { kind: "topic"; name: string; ids: string[] }
  | { kind: "trail"; id: string; concept: string; back?: Explore };

/** One idea in the broad view, from /api/memory/ideas. */
export interface IdeaRow {
  id: string;
  concept: string;
  summary: string;
  places: number;
  conversations: number;
  last: number;
  /** Opened, gone deeper into, or explained on request; else it only came up. */
  explored: boolean;
}

/** Ideas close in meaning, grouped on this machine; named after its most-discussed idea. */
export interface IdeaTopic {
  name: string;
  ideas: IdeaRow[];
  places: number;
  conversations: number;
  last: number;
  explored: boolean;
}

/** Where an idea matching a search came up, from /api/memory/search. */
export type Found = Place & { id: string; concept: string };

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
  /** An earlier conversation of theirs (recalled): opened there, in the app. */
  place?: { thread: string; path: string; title: string };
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
