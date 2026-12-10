import type { ThreadInfo } from "../loop";
import type { Found } from "../types";

/** A conversation in the sidebar's search results, with the ideas that led to it. */
export interface Match {
  thread: ThreadInfo;
  via: Found[];
}

/** Conversations matching a search: those whose title contains it, newest first as listed,
 * then those found only through an idea, in the order found. Each carries its ideas (one
 * per idea) to open at the spot. Ideas in conversations not listed (deleted) are dropped. */
export function matchThreads(threads: ThreadInfo[], query: string, found: Found[]): Match[] {
  const q = query.trim().toLowerCase();
  if (!q) return threads.map((thread) => ({ thread, via: [] }));
  const byId = new Map(threads.map((t) => [t.id, t]));
  const via = new Map<string, Found[]>();
  for (const f of found) {
    if (!byId.has(f.thread)) continue;
    const list = via.get(f.thread) ?? [];
    if (!list.some((x) => x.id === f.id)) list.push(f);
    via.set(f.thread, list);
  }
  const titled = threads.filter((t) => t.title.toLowerCase().includes(q));
  const rest = [...via.keys()].filter((id) => !titled.some((t) => t.id === id)).map((id) => byId.get(id)!);
  return [...titled, ...rest].map((thread) => ({ thread, via: via.get(thread.id) ?? [] }));
}
