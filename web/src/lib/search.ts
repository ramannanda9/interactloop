import type { ThreadInfo } from "../loop";
import type { Found } from "../types";

/** A conversation in the sidebar's search results, with the ideas that led to it. */
export interface Match {
  thread: ThreadInfo;
  via: Found[];
}

/** A search's conversations: those whose title matched, as given, then those found only
 * through an idea, in the order found. Each carries its ideas (one per idea) to open at
 * the spot. */
export function mergeFound(titled: ThreadInfo[], found: Found[]): Match[] {
  const rows = new Map<string, Match>(titled.map((thread) => [thread.id, { thread, via: [] }]));
  for (const f of found) {
    const row = rows.get(f.thread) ?? { thread: { id: f.thread, title: f.title, updated: f.last }, via: [] };
    if (!row.via.some((x) => x.id === f.id)) row.via.push(f);
    rows.set(f.thread, row);
  }
  return [...rows.values()];
}
