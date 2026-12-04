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

/** The top-level turn a path belongs to ("/turns/3/…" → "/turns/3"). */
export const turnOf = (path: string) => path.match(/^\/turns\/\d+/)?.[0] ?? "";
