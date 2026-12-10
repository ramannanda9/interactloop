// A diagram's walk → the frames it plays. Steps through the nodes of a repeated group (a
// block that runs N times) play that block's passes: all of them up to three, otherwise the
// first two and the last, so "×40" doesn't mean forty laps.

import type { Diagram } from "../types";

export interface Frame {
  /** Index into view.walk. */
  step: number;
  /** The node or group id lit in this frame. */
  at: string;
  /** Inside a repeated block: which pass this is; `skipped` marks a jump over the middle passes. */
  pass?: { n: number; of: number; skipped: boolean };
}

export function walkFrames(view: Diagram): Frame[] {
  const walk = view.walk ?? [];
  const blockOf = new Map<string, { id: string; repeat: number }>();
  for (const g of view.groups ?? []) {
    if (g.repeat) for (const n of g.nodes) blockOf.set(n, { id: g.id, repeat: g.repeat });
  }
  const frames: Frame[] = [];
  for (let i = 0; i < walk.length; ) {
    const block = blockOf.get(walk[i].at);
    if (!block) {
      frames.push({ step: i, at: walk[i].at });
      i++;
      continue;
    }
    let end = i; // the run of steps inside this block
    while (end < walk.length && blockOf.get(walk[end].at)?.id === block.id) end++;
    const of = block.repeat;
    const passes = of <= 3 ? Array.from({ length: of }, (_, k) => k + 1) : [1, 2, of];
    for (const n of passes) {
      for (let s = i; s < end; s++) {
        frames.push({ step: s, at: walk[s].at, pass: { n, of, skipped: n === of && of > 3 } });
      }
    }
    i = end;
  }
  return frames;
}

/** The Mermaid id a node or group is drawn under (see toMermaid): n0, n1, … and g0, g1, … */
export function drawnId(view: Diagram, at: string): string | null {
  const n = view.nodes.findIndex((x) => x.id === at);
  if (n >= 0) return `n${n}`;
  const g = (view.groups ?? []).findIndex((x) => x.id === at);
  return g >= 0 ? `g${g}` : null;
}

/**
 * The drawn ids an arrow from `a` to `b` may connect: the nodes themselves or the groups
 * around them (an edge may enter or leave a whole group). Empty when the step jumps.
 */
export function edgeEnds(view: Diagram, a: string, b: string): [string[], string[]] {
  const around = (at: string) => {
    const ids = [drawnId(view, at)];
    const g = (view.groups ?? []).findIndex((x) => x.nodes.includes(at));
    if (g >= 0) ids.push(`g${g}`);
    return ids.filter((x): x is string => x !== null);
  };
  return [around(a), around(b)];
}
