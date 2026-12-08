// JSON pointers into the thread state: "/turns/0/view/items/2/more/1".

export function get(doc: unknown, path: string): unknown {
  return path
    .split("/")
    .slice(1)
    .reduce<unknown>((o, k) => (o == null ? undefined : (o as Record<string, unknown>)[k]), doc);
}

/** Item paths (anywhere in the tree) that already have answers under them. */
export function explored(node: unknown, path = ""): string[] {
  if (Array.isArray(node)) return node.flatMap((n, i) => explored(n, `${path}/${i}`));
  if (!node || typeof node !== "object") return [];
  const obj = node as Record<string, unknown>;
  const here = "label" in obj && Array.isArray(obj.more) && obj.more.length ? [path] : [];
  return [
    ...here,
    ...Object.entries(obj).flatMap(([k, v]) => (v && typeof v === "object" ? explored(v, `${path}/${k}`) : [])),
  ];
}

const ITEM_LISTS = new Set(["items", "rows", "children", "notes", "nodes", "edges", "points", "parts"]);

/** The items that must be open for `path` to be on screen: every item on the way down, and
 * the path itself when it is an item ("/turns/0/view/items/2/more/0" → [".../items/2"]). */
export function itemsToOpen(path: string): string[] {
  const parts = path.split("/");
  const out: string[] = [];
  for (let i = 2; i < parts.length; i++) {
    if (ITEM_LISTS.has(parts[i - 1]) && /^\d+$/.test(parts[i])) out.push(parts.slice(0, i + 1).join("/"));
  }
  return out;
}

/** The top-level turn a path belongs to ("/turns/3/…" → "/turns/3"). */
export const turnOf = (path: string) => path.match(/^\/turns\/\d+/)?.[0] ?? "";
