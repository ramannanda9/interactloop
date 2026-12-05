import { useState } from "react";
import { Item } from "../components/Item";
import { fmt, niceTicks, tickFormat } from "../lib/format";
import { useLoop } from "../loop";
import type { Scatter as ScatterT, ScatterPoint } from "../types";
import { SERIES, useWidth } from "./Chart";

const H = 280;
const LABEL_ALL = 10; // up to this many points, every one is labeled on the chart

interface Scale {
  at: (v: number) => number;
  ticks: number[];
  format: (v: number) => string;
}

/** A linear or log axis from lo..hi onto a..b (pixels). */
function scale(values: number[], log: boolean, a: number, b: number): Scale {
  if (log) {
    // The data's own range, a little padded: not stretched out to the next power of ten.
    let lo = Math.log10(Math.min(...values)) - 0.08;
    let hi = Math.log10(Math.max(...values)) + 0.08;
    if (hi - lo < 1) [lo, hi] = [(lo + hi) / 2 - 0.5, (lo + hi) / 2 + 0.5];
    const step = Math.max(1, Math.ceil((hi - lo) / 6));
    let ticks: number[] = [];
    for (let e = Math.ceil(lo); e <= hi; e += step) ticks.push(10 ** e);
    if (ticks.length < 3) {
      // a short range: 1, 2 and 5 of each power of ten
      ticks = [];
      for (let e = Math.floor(lo); e <= Math.ceil(hi); e++)
        for (const m of [1, 2, 5])
          if (Math.log10(m * 10 ** e) >= lo && Math.log10(m * 10 ** e) <= hi) ticks.push(m * 10 ** e);
    }
    const f = tickFormat(ticks.length ? ticks : [10 ** lo, 10 ** hi]);
    return {
      at: (v) => a + ((Math.log10(v) - lo) / (hi - lo)) * (b - a),
      ticks,
      format: f,
    };
  }
  let lo = Math.min(...values);
  const hi = Math.max(...values);
  if (lo > 0 && lo < hi * 0.5) lo = 0;
  const ticks = niceTicks(lo, hi);
  const t0 = ticks[0],
    t1 = ticks[ticks.length - 1];
  return {
    at: (v) => a + ((v - t0) / (t1 - t0)) * (b - a),
    ticks,
    format: tickFormat(ticks),
  };
}

/** Least squares through the points, in the axes' own (log or linear) space. */
function trendLine(points: ScatterPoint[], xLog: boolean, yLog: boolean) {
  const X = points.map((p) => (xLog ? Math.log10(p.x) : p.x));
  const Y = points.map((p) => (yLog ? Math.log10(p.y) : p.y));
  const n = X.length,
    mx = X.reduce((s, v) => s + v, 0) / n,
    my = Y.reduce((s, v) => s + v, 0) / n;
  const sxx = X.reduce((s, v) => s + (v - mx) ** 2, 0);
  if (!sxx) return null;
  const slope = X.reduce((s, v, i) => s + (v - mx) * (Y[i] - my), 0) / sxx;
  const lo = Math.min(...X),
    hi = Math.max(...X);
  const back = (v: number, log: boolean) => (log ? 10 ** v : v);
  return [lo, hi].map((x) => [back(x, xLog), back(my + slope * (x - mx), yLog)] as const);
}

export function Scatter({ view, path }: { view: ScatterT; path: string }) {
  const loop = useLoop();
  const [ref, W] = useWidth();
  const [hover, setHover] = useState<number | null>(null);
  const m = { l: 56, r: 20, t: 14, b: 42 };
  const xs = scale(
    view.points.map((p) => p.x),
    !!view.x_log,
    m.l,
    W - m.r,
  );
  const ys = scale(
    view.points.map((p) => p.y),
    !!view.y_log,
    H - m.b,
    m.t,
  );
  const color = (p: ScatterPoint) => SERIES[Math.max(0, view.groups?.indexOf(p.group ?? "") ?? 0)];
  const pathOf = (i: number) => `${path}/points/${i}`;
  const trend = view.trend ? trendLine(view.points, !!view.x_log, !!view.y_log) : null;
  const table = loop.tableOn(path);
  const open = view.points.map((p, i) => [p, i] as const).filter(([, i]) => loop.isOpen(pathOf(i)));
  const h = hover === null ? null : view.points[hover];

  const nearest = (e: React.PointerEvent<SVGRectElement>) => {
    const r = e.currentTarget.ownerSVGElement!.getBoundingClientRect();
    const px = ((e.clientX - r.left) * W) / r.width,
      py = ((e.clientY - r.top) * H) / r.height;
    let best: number | null = null,
      dist = 24 ** 2; // within 24px, or nothing
    view.points.forEach((p, i) => {
      const d = (xs.at(p.x) - px) ** 2 + (ys.at(p.y) - py) ** 2;
      if (d < dist) [best, dist] = [i, d];
    });
    return best;
  };

  return (
    <div>
      {!!view.groups?.length && view.groups.length > 1 && (
        <div className="legend">
          {view.groups.map((g, i) => (
            <span key={g}>
              <i style={{ background: SERIES[i] }} />
              {g}
            </span>
          ))}
        </div>
      )}
      <div className="chart" ref={ref}>
        <svg
          viewBox={`0 0 ${W} ${H}`}
          width={W}
          height={H}
          role="img"
          aria-label={`${view.y_label} against ${view.x_label}`}
        >
          {ys.ticks.map((t) => (
            <g key={`y${t}`}>
              <line className="gl" x1={m.l} x2={W - m.r} y1={ys.at(t)} y2={ys.at(t)} />
              <text x={m.l - 8} y={ys.at(t) + 4} textAnchor="end">
                {ys.format(t)}
              </text>
            </g>
          ))}
          {xs.ticks.map((t) => (
            <text key={`x${t}`} x={xs.at(t)} y={H - m.b + 16} textAnchor="middle">
              {xs.format(t)}
            </text>
          ))}
          <line className="axis" x1={m.l} x2={W - m.r} y1={H - m.b} y2={H - m.b} />
          <text x={(m.l + W - m.r) / 2} y={H - 4} textAnchor="middle">
            {view.x_label}
            {view.x_log ? " (log)" : ""}
          </text>
          <text transform={`translate(12 ${(m.t + H - m.b) / 2}) rotate(-90)`} textAnchor="middle">
            {view.y_label}
            {view.y_log ? " (log)" : ""}
          </text>
          {trend && (
            <line
              className="trend"
              x1={xs.at(trend[0][0])}
              y1={ys.at(trend[0][1])}
              x2={xs.at(trend[1][0])}
              y2={ys.at(trend[1][1])}
            />
          )}
          {view.points.map((p, i) => {
            const isOpen = loop.isOpen(pathOf(i));
            const labeled = view.points.length <= LABEL_ALL || isOpen || hover === i;
            const cx = xs.at(p.x),
              cy = ys.at(p.y),
              right = cx < W - 120;
            return (
              <g key={i}>
                <circle
                  className={`dot${isOpen ? " open" : ""}`}
                  cx={cx}
                  cy={cy}
                  r={hover === i || isOpen ? 7 : 5.5}
                  fill={color(p)}
                />
                {labeled && (
                  <text
                    className="lbl-direct"
                    x={cx + (right ? 9 : -9)}
                    y={cy + 4}
                    textAnchor={right ? "start" : "end"}
                  >
                    {p.label}
                  </text>
                )}
              </g>
            );
          })}
          <rect
            x={m.l}
            y={m.t}
            width={W - m.l - m.r}
            height={H - m.t - m.b}
            fill="transparent"
            style={{ cursor: hover === null ? "default" : "pointer" }}
            onPointerMove={(e) => setHover(nearest(e))}
            onPointerLeave={() => setHover(null)}
            onClick={(e) => {
              const i = nearest(e as unknown as React.PointerEvent<SVGRectElement>);
              if (i !== null) loop.toggle(pathOf(i));
            }}
          />
        </svg>
        {h && (
          <div
            className="tip"
            style={{
              left: Math.min(xs.at(h.x) + 12, W - 170),
              top: Math.max(4, ys.at(h.y) - 52),
            }}
          >
            <b>{h.label}</b>
            <div>
              {view.x_label}: <strong>{fmt(h.x)}</strong>
            </div>
            <div>
              {view.y_label}: <strong>{fmt(h.y)}</strong>
            </div>
          </div>
        )}
      </div>
      <div className="charttools">
        <span className="hint">Tap a point to open it.</span>
        <button className="linkbtn" onClick={() => loop.toggleTable(path)}>
          {table ? "Hide table" : "Show as table"}
        </button>
      </div>
      {table && (
        <table className="data">
          <thead>
            <tr>
              <th />
              {!!view.groups?.length && <th>Group</th>}
              <th>{view.x_label}</th>
              <th>{view.y_label}</th>
            </tr>
          </thead>
          <tbody>
            {view.points.map((p, i) => (
              <tr key={i}>
                <td>
                  <button className="linkbtn" onClick={() => loop.toggle(pathOf(i))}>
                    {p.label}
                  </button>
                </td>
                {!!view.groups?.length && <td>{p.group}</td>}
                <td>{fmt(p.x)}</td>
                <td>{fmt(p.y)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {open.length > 0 && (
        <div className="notes">
          {open.map(([p, i]) => (
            <Item key={i} item={p} path={pathOf(i)} head={<i className="swatch" style={{ background: color(p) }} />} />
          ))}
        </div>
      )}
    </div>
  );
}
