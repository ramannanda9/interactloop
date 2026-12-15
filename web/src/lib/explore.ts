// What a conversation explored, as a tree of questions: each question asked, and under it
// the questions asked about items in its answer ("go deeper", or typed in an item's box),
// however deep. Built from the thread's state alone.

import type { Answer, ThreadState } from "../types";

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

/** A line between two conversations on the map, as an SVG path in the gutter left of
 * their dots (at `x`, heights in `ys`). Longer spans bend further out, so short links
 * stay inside long ones. Links whose conversations aren't both shown are left out. */
export interface Arc {
  key: string;
  d: string;
  kind: "built_on" | "shared";
  label: string;
}

export function arcs(
  links: { kind: "built_on" | "shared"; from: string; to: string; concept: string }[],
  ys: Map<string, number>,
  x: number,
  maxBend = x - 2,
): Arc[] {
  const placed = links.flatMap((l, i) => {
    const a = ys.get(l.from);
    const b = ys.get(l.to);
    return a === undefined || b === undefined || a === b ? [] : [{ l, i, a, b, span: Math.abs(b - a) }];
  });
  const spans = [...new Set(placed.map((p) => p.span))].sort((m, n) => m - n);
  const step = spans.length > 1 ? (maxBend - 8) / (spans.length - 1) : 0;
  return placed.map(({ l, i, a, b, span }) => {
    const bend = x - Math.min(maxBend, 8 + step * spans.indexOf(span));
    return {
      key: `${i}:${l.from}>${l.to}:${l.concept}`,
      d: `M ${x} ${a} C ${bend} ${a}, ${bend} ${b}, ${x} ${b}`,
      kind: l.kind,
      label: `${l.kind === "built_on" ? "Built on" : "Shares"} ${l.concept}`,
    };
  });
}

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

