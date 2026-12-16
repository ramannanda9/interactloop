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

