import type { Answer, ThreadState } from "../types";

// Marking a search in text.

/** A regex for the search and the matching ideas' names, as whole words, to mark them. */
export function marker(q: string, names: string[]): RegExp | null {
  const esc = (t: string) => t.trim().split(/\s+/).map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("\\s+");
  // Longest first, so "MoE routing" is marked whole rather than just its "MoE".
  const parts = [q, ...names]
    .filter((t) => t.trim())
    .sort((x, y) => y.length - x.length)
    .map(esc);
  return parts.length ? new RegExp(`\\b(${parts.join("|")})\\b`, "gi") : null;
}

// What a conversation explored, as a tree of questions: each question asked, and under it
// the questions asked about items in its answer ("go deeper", or typed in an item's box),
// however deep. Built from the thread's state alone.

export interface MapNode {
  /** JSON pointer of the answer: "/turns/0", "…/items/2/more/0". */
  path: string;
  /** The question; for a bare "go deeper", the item's label. */
  ask: string;
  /** The item this question was asked about (none for a conversation's own questions). */
  under?: string;
  /** Unix seconds, for answers made since answers carry it. */
  at?: number;
  children: MapNode[];
}

export function questionTree(state: ThreadState): MapNode[] {
  return state.turns.flatMap((turn, i) =>
    turn.pending ? [] : [node(turn, `/turns/${i}`, turn.ask, undefined)],
  );
}

function node(answer: Answer, path: string, ask: string, under: string | undefined): MapNode {
  return {
    path,
    ask,
    ...(under !== undefined && { under }),
    ...(answer.at !== undefined && { at: answer.at }),
    children: answer.view ? below(answer.view, `${path}/view`) : [],
  };
}

/** Questions asked about items anywhere inside `value` (a view, nested lists, panels),
 * in the order they appear. */
function below(value: unknown, path: string): MapNode[] {
  if (Array.isArray(value)) return value.flatMap((v, i) => below(v, `${path}/${i}`));
  if (!value || typeof value !== "object") return [];
  const obj = value as Record<string, unknown>;
  const out: MapNode[] = [];
  for (const [key, v] of Object.entries(obj)) {
    if (key === "more" && Array.isArray(v) && typeof obj.label === "string") {
      const label = obj.label;
      v.forEach((m: Answer, j) => {
        if (m && !m.pending) out.push(node(m, `${path}/more/${j}`, m.ask?.trim() || label, label));
      });
    } else {
      out.push(...below(v, `${path}/${key}`));
    }
  }
  return out;
}

/** How many questions a tree holds, all levels. */
export const countQuestions = (nodes: MapNode[]): number =>
  nodes.reduce((n, x) => n + 1 + countQuestions(x.children), 0);
