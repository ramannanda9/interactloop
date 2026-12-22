const plain = (digits: number) => new Intl.NumberFormat(undefined, { maximumFractionDigits: digits });
const compact = new Intl.NumberFormat(undefined, { notation: "compact", maximumFractionDigits: 1 });

/** A readable number: compact past a million, fewer decimals as it grows. */
export function fmt(n: number): string {
  const a = Math.abs(n);
  if (a >= 1e6) return compact.format(n);
  return plain(a >= 100 ? 0 : a >= 1 ? 2 : 3).format(n);
}

/** Axis labels: compact when big; years stay "1990", not "1,990". */
export function tickFormat(ticks: number[]): (n: number) => string {
  const big = Math.max(...ticks.map(Math.abs)) >= 1e5;
  const years = ticks.every((t) => Number.isInteger(t) && t >= 1000 && t <= 2200);
  return (n) => (years ? String(n) : big ? compact.format(n) : fmt(n));
}

/** "$500", "7%", "30 yrs". */
export function withUnit(n: number, unit?: string): string {
  if (!unit) return fmt(n);
  if (/^[$€£¥]$/.test(unit)) return `${unit}${fmt(n)}`;
  if (unit === "%") return `${fmt(n)}%`;
  return `${fmt(n)} ${unit}`;
}

/** Round tick values covering [lo, hi]. */
export function niceTicks(lo: number, hi: number, count = 5): number[] {
  if (lo === hi) {
    lo -= 1;
    hi += 1;
  }
  const raw = (hi - lo) / count;
  const mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => s >= raw)!;
  const ticks: number[] = [];
  for (let t = Math.floor(lo / step) * step; t <= hi + step * 1e-9; t += step) ticks.push(+t.toFixed(10));
  if (ticks[ticks.length - 1] < hi) ticks.push(+(ticks[ticks.length - 1] + step).toFixed(10));
  return ticks;
}

/** "https://www.thehindu.com/a/b" → "thehindu.com". */
export function host(url: string): string {
  try {
    return new URL(url).hostname.replace(/^www\./, "");
  } catch {
    return url;
  }
}

/** A source in a few words: a page's site; a file's path, a command or an earlier
 * conversation by its title. */
export function sourceName(src: { url: string; title: string }): string {
  return /^https?:/.test(src.url) ? host(src.url) : src.title;
}
