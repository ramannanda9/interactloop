/** Lines of `after` that are new or changed relative to `before` (LCS over lines). */
export function changedLines(before: string, after: string): Set<number> {
  const a = before.split("\n").map((l) => l.trimEnd());
  const b = after.split("\n").map((l) => l.trimEnd());
  // lcs[i][j] = length of the LCS of a[i:] and b[j:]
  const lcs = Array.from({ length: a.length + 1 }, () => new Array<number>(b.length + 1).fill(0));
  for (let i = a.length - 1; i >= 0; i--)
    for (let j = b.length - 1; j >= 0; j--)
      lcs[i][j] = a[i] === b[j] ? lcs[i + 1][j + 1] + 1 : Math.max(lcs[i + 1][j], lcs[i][j + 1]);
  const changed = new Set<number>();
  let i = 0, j = 0;
  while (j < b.length) {
    if (i < a.length && a[i] === b[j]) (i++, j++);
    else if (i < a.length && lcs[i + 1][j] >= lcs[i][j + 1]) i++;
    else changed.add(j++);
  }
  return changed;
}
