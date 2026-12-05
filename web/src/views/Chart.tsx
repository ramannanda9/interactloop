import { useEffect, useRef, useState } from "react";
import { Item } from "../components/Item";
import { fmt, niceTicks, tickFormat } from "../lib/format";
import { useLoop } from "../loop";
import type { Chart as ChartT, Series, X } from "../types";

// Categorical slots 1-3 of the validated palette (light/dark set in CSS). The server caps
// series at 3, the count these slots stay distinguishable at for every pair.
export const SERIES = ["var(--series-1)", "var(--series-2)", "var(--series-3)"];
const H = 250;

export function Chart({ view, path }: { view: ChartT; path: string }) {
  const loop = useLoop();
  const table = loop.tableOn(path);
  return (
    <div>
      {view.series.length > 1 && (
        <div className="legend">
          {view.series.map((s, i) => (
            <span key={s.name}>
              <i style={{ background: SERIES[i] }} />
              {s.name}
            </span>
          ))}
        </div>
      )}
      {view.kind === "bar" ? (
        <BarChart view={view} />
      ) : (
        <LineChart
          series={view.series as Series[]}
          xLabel={view.x_label}
          yLabel={view.y_label}
          notes={view.notes?.map((n, i) => ({ x: Number(n.x), label: n.label, path: `${path}/notes/${i}` }))}
        />
      )}
      <div className="charttools">
        <button className="linkbtn" onClick={() => loop.toggleTable(path)}>
          {table ? "Hide table" : "Show as table"}
        </button>
      </div>
      {table && <DataTable view={view} />}
      {!!view.notes?.length && (
        <div className="notes">
          {view.notes.map((n, i) => (
            <Item key={i} item={n} path={`${path}/notes/${i}`} head={<span className="num">{i + 1}</span>} />
          ))}
        </div>
      )}
    </div>
  );
}

export function useWidth() {
  const ref = useRef<HTMLDivElement>(null);
  const [w, setW] = useState(640);
  useEffect(() => {
    if (!ref.current) return;
    const ro = new ResizeObserver(([e]) => setW(Math.max(300, Math.round(e.contentRect.width))));
    ro.observe(ref.current);
    return () => ro.disconnect();
  }, []);
  return [ref, w] as const;
}

function Axes({ W, m, yt, ys, xLabel, yLabel }: { W: number; m: Margin; yt: number[]; ys: (y: number) => number; xLabel: string; yLabel: string }) {
  const tf = tickFormat(yt);
  return (
    <>
      {yt.map((t) => (
        <g key={t}>
          <line className="gl" x1={m.l} x2={W - m.r} y1={ys(t)} y2={ys(t)} />
          <text x={m.l - 8} y={ys(t) + 4} textAnchor="end">
            {tf(t)}
          </text>
        </g>
      ))}
      <text x={(m.l + W - m.r) / 2} y={H - 4} textAnchor="middle">
        {xLabel}
      </text>
      <text transform={`translate(12 ${(m.t + H - m.b) / 2}) rotate(-90)`} textAnchor="middle">
        {yLabel}
      </text>
    </>
  );
}

type Margin = { l: number; r: number; t: number; b: number };

export function LineChart({
  series,
  xLabel,
  yLabel,
  notes,
  marker,
}: {
  series: Series[];
  xLabel: string;
  yLabel: string;
  notes?: { x: number; label: string; path: string }[];
  marker?: [number, number];
}) {
  const loop = useLoop();
  const [ref, W] = useWidth();
  const [hoverX, setHoverX] = useState<number | null>(null);
  const multi = series.length > 1;
  const m: Margin = { l: 52, r: multi ? 96 : 16, t: 12, b: 40 };
  const all = series.flatMap((s) => s.points as [number, number][]);
  let x0 = Math.min(...all.map((p) => p[0])), x1 = Math.max(...all.map((p) => p[0]));
  if (x0 === x1) [x0, x1] = [x0 - 1, x1 + 1];
  let y0 = Math.min(...all.map((p) => p[1]));
  const y1 = Math.max(...all.map((p) => p[1]));
  if (y0 > 0 && y0 < y1 * 0.5) y0 = 0;
  const yt = niceTicks(y0, y1);
  const xs = (x: number) => m.l + ((x - x0) / (x1 - x0)) * (W - m.l - m.r);
  const ys = (y: number) => H - m.b - ((y - yt[0]) / (yt[yt.length - 1] - yt[0])) * (H - m.t - m.b);
  const xt = niceTicks(x0, x1, 6).filter((t) => t >= x0 && t <= x1);
  const xf = tickFormat(xt.length ? xt : [x0, x1]);
  const xsAll = [...new Set(all.map((p) => p[0]))].sort((a, b) => a - b);

  const onMove = (e: React.PointerEvent<SVGRectElement>) => {
    const r = e.currentTarget.ownerSVGElement!.getBoundingClientRect();
    const px = ((e.clientX - r.left) * W) / r.width;
    setHoverX(xsAll.reduce((a, b) => (Math.abs(xs(b) - px) < Math.abs(xs(a) - px) ? b : a)));
  };
  const at = (s: Series, x: number) => (s.points as [number, number][]).find((p) => p[0] === x);

  return (
    <div className="chart" ref={ref}>
      <svg viewBox={`0 0 ${W} ${H}`} width={W} height={H} role="img" aria-label={`${yLabel} by ${xLabel}`}>
        <Axes W={W} m={m} yt={yt} ys={ys} xLabel={xLabel} yLabel={yLabel} />
        {xt.map((t) => (
          <text key={t} x={xs(t)} y={H - m.b + 16} textAnchor="middle">
            {xf(t)}
          </text>
        ))}
        <line className="axis" x1={m.l} x2={W - m.r} y1={H - m.b} y2={H - m.b} />
        {series.map((s, i) => {
          const pts = s.points as [number, number][];
          const end = pts[pts.length - 1];
          return (
            <g key={s.name}>
              <path
                className="ln"
                stroke={SERIES[i]}
                d={pts.map((p, j) => `${j ? "L" : "M"}${xs(p[0]).toFixed(1)},${ys(p[1]).toFixed(1)}`).join("")}
              />
              <circle cx={xs(end[0])} cy={ys(end[1])} r={4} fill={SERIES[i]} className="ring" />
              {multi && (
                <text className="lbl-direct" x={xs(end[0]) + 8} y={ys(end[1]) + 4}>
                  {s.name}
                </text>
              )}
            </g>
          );
        })}
        {marker && (
          <>
            <line className="xh" x1={xs(marker[0])} x2={xs(marker[0])} y1={m.t} y2={H - m.b} strokeDasharray="3 3" />
            <circle cx={xs(marker[0])} cy={ys(marker[1])} r={5} fill={SERIES[0]} className="ring" />
          </>
        )}
        {hoverX !== null && (
          <>
            <line className="xh" x1={xs(hoverX)} x2={xs(hoverX)} y1={m.t} y2={H - m.b} />
            {series.map((s, i) => {
              const p = at(s, hoverX);
              return p && <circle key={s.name} cx={xs(hoverX)} cy={ys(p[1])} r={4} fill={SERIES[i]} className="ring" />;
            })}
          </>
        )}
        <rect
          x={m.l}
          y={m.t}
          width={W - m.l - m.r}
          height={H - m.t - m.b}
          fill="transparent"
          onPointerMove={onMove}
          onPointerDown={onMove}
          onPointerLeave={() => setHoverX(null)}
        />
        {/* Notes go above the hover layer so they stay tappable. */}
        {notes?.map((n, i) => {
          // Numbered markers sit on the first series at (or nearest to) the note's x.
          const pts = series[0].points as [number, number][];
          const near = pts.reduce((a, b) => (Math.abs(b[0] - n.x) < Math.abs(a[0] - n.x) ? b : a));
          const cx = xs(n.x), cy = Math.max(m.t + 10, ys(near[1]) - 16);
          const act = () => !loop.isOpen(n.path) && loop.toggle(n.path);
          return (
            <g
              key={n.path}
              className="note"
              tabIndex={0}
              role="button"
              aria-label={n.label}
              onClick={act}
              onKeyDown={(e) => (e.key === "Enter" || e.key === " ") && (e.preventDefault(), act())}
            >
              <circle cx={cx} cy={cy} r={9} />
              <text x={cx} y={cy + 4} textAnchor="middle">
                {i + 1}
              </text>
            </g>
          );
        })}
      </svg>
      {hoverX !== null && (
        <div className="tip" style={{ left: Math.min(xs(hoverX) + 12, W - 150), top: 8 }}>
          <b>
            {xLabel} {xf(hoverX)}
          </b>
          {series.map((s, i) => {
            const p = at(s, hoverX);
            return (
              p && (
                <div key={s.name}>
                  <i style={{ background: SERIES[i] }} />
                  {multi && `${s.name}: `}
                  <strong>{fmt(p[1])}</strong>
                </div>
              )
            );
          })}
        </div>
      )}
    </div>
  );
}

function BarChart({ view }: { view: ChartT }) {
  const [ref, W] = useWidth();
  const [hover, setHover] = useState<number | null>(null);
  const m: Margin = { l: 52, r: 16, t: 12, b: 40 };
  const cats = [...new Set(view.series.flatMap((s) => s.points.map((p) => p[0])))];
  const vals = view.series.flatMap((s) => s.points.map((p) => p[1]));
  const yt = niceTicks(Math.min(0, ...vals), Math.max(0, ...vals));
  const ys = (y: number) => H - m.b - ((y - yt[0]) / (yt[yt.length - 1] - yt[0])) * (H - m.t - m.b);
  const n = view.series.length, band = (W - m.l - m.r) / cats.length;
  const bw = Math.min(24, (band * 0.7 - 2 * (n - 1)) / n);
  const bars: { c: X; si: number; y: number; x: number; d: string }[] = [];
  cats.forEach((c, ci) => {
    const cx = m.l + band * ci + band / 2, gw = n * bw + 2 * (n - 1);
    view.series.forEach((s, si) => {
      const p = s.points.find((q) => q[0] === c);
      if (!p) return;
      const x = cx - gw / 2 + si * (bw + 2), top = ys(Math.max(0, p[1])), bot = ys(Math.min(0, p[1]));
      const r = Math.min(4, Math.max(1, bot - top) / 2, bw / 2);
      // 4px rounded data end, square at the baseline.
      const d =
        p[1] >= 0
          ? `M${x},${bot}V${top + r}Q${x},${top} ${x + r},${top}H${x + bw - r}Q${x + bw},${top} ${x + bw},${top + r}V${bot}Z`
          : `M${x},${top}V${bot - r}Q${x},${bot} ${x + r},${bot}H${x + bw - r}Q${x + bw},${bot} ${x + bw},${bot - r}V${top}Z`;
      bars.push({ c, si, y: p[1], x, d });
    });
  });
  const h = hover === null ? null : bars[hover];
  return (
    <div className="chart" ref={ref}>
      <svg viewBox={`0 0 ${W} ${H}`} width={W} height={H} role="img" aria-label={`${view.y_label} by ${view.x_label}`}>
        <Axes W={W} m={m} yt={yt} ys={ys} xLabel={view.x_label} yLabel={view.y_label} />
        {cats.map((c, ci) => (
          <text key={String(c)} x={m.l + band * ci + band / 2} y={H - m.b + 16} textAnchor="middle">
            {String(c).length > 14 ? `${String(c).slice(0, 13)}…` : c}
          </text>
        ))}
        {bars.map((b, i) => (
          <g key={i}>
            <path d={b.d} fill={SERIES[b.si]} opacity={hover === null || hover === i ? 1 : 0.55} />
            <rect
              x={b.x - 2}
              y={m.t}
              width={bw + 4}
              height={H - m.t - m.b}
              fill="transparent"
              onPointerEnter={() => setHover(i)}
              onPointerDown={() => setHover(i)}
              onPointerLeave={() => setHover(null)}
            />
          </g>
        ))}
        <line className="axis" x1={m.l} x2={W - m.r} y1={ys(0)} y2={ys(0)} />
      </svg>
      {h && (
        <div className="tip" style={{ left: Math.min(h.x + bw + 6, W - 150), top: 8 }}>
          <b>{h.c}</b>
          <i style={{ background: SERIES[h.si] }} />
          {n > 1 && `${view.series[h.si].name}: `}
          {fmt(h.y)}
        </div>
      )}
    </div>
  );
}

function DataTable({ view }: { view: ChartT }) {
  const xs = [...new Set(view.series.flatMap((s) => s.points.map((p) => p[0])))];
  const xf = xs.every((x) => typeof x === "number") ? tickFormat(xs as number[]) : String;
  return (
    <table className="data">
      <thead>
        <tr>
          <th>{view.x_label}</th>
          {view.series.map((s) => (
            <th key={s.name}>{s.name}</th>
          ))}
        </tr>
      </thead>
      <tbody>
        {xs.map((x) => (
          <tr key={String(x)}>
            <td>{xf(x as never)}</td>
            {view.series.map((s) => {
              const p = s.points.find((q) => q[0] === x);
              return <td key={s.name}>{p ? fmt(p[1]) : "–"}</td>;
            })}
          </tr>
        ))}
      </tbody>
    </table>
  );
}
