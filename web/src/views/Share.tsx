import { useState } from "react";
import { Item } from "../components/Item";
import { fmt } from "../lib/format";
import { useLoop } from "../loop";
import type { Share as ShareT, SharePart } from "../types";

// One hue, dark to light (CSS --share-1..6): a part's name is written on it or beside it,
// so color only groups, it never has to identify. A label keeps its step in both bars.
const STEPS = 6;
const INSIDE = 0.13; // a segment this wide (of the bar) has room for its name and percent

export function Share({ view, path }: { view: ShareT; path: string }) {
  const loop = useLoop();
  const [hover, setHover] = useState<string | null>(null);
  const names: string[] = [];
  for (const b of view.bars) for (const p of b.parts) if (!names.includes(p.label)) names.push(p.label);
  const step = (label: string) => (names.indexOf(label) % STEPS) + 1;
  const one = view.bars.length === 1;
  const partPath = (b: number, k: number) => `${path}/bars/${b}/parts/${k}`;
  const opened = view.bars.flatMap((b, bi) =>
    b.parts.map((p, k) => [p, bi, k] as const).filter(([, , k]) => loop.isOpen(partPath(bi, k))),
  );

  return (
    <div className="share">
      {view.bars.map((bar, bi) => {
        const total = bar.parts.reduce((s, p) => s + p.value, 0);
        return (
          <div key={bi} className="sharebar">
            {(bar.label || bar.total) && (
              <div className="sharehead">
                <b>{bar.label}</b>
                {bar.total && <span>{bar.total}</span>}
              </div>
            )}
            <div className="segments" role="list">
              {bar.parts.map((p, k) => {
                const share = p.value / total;
                const full = partPath(bi, k);
                const tip = `${p.label}: ${pct(share)}${view.unit ? ` (${fmt(p.value)} ${view.unit})` : ""}`;
                return (
                  <button
                    key={k}
                    role="listitem"
                    className={`seg s${step(p.label)}${loop.isOpen(full) ? " open" : ""}${hover === p.label ? " hover" : ""}`}
                    style={{ flexGrow: p.value }}
                    title={tip}
                    aria-label={tip}
                    aria-expanded={loop.isOpen(full)}
                    onPointerEnter={() => setHover(p.label)}
                    onPointerLeave={() => setHover(null)}
                    onClick={() => loop.toggle(full)}
                  >
                    {share >= INSIDE && (
                      <>
                        <span className="name">{p.label}</span>
                        <span className="pct">{pct(share)}</span>
                      </>
                    )}
                  </button>
                );
              })}
            </div>
          </div>
        );
      })}
      {one ? (
        <div className="notes">
          {view.bars[0].parts.map((p, k) => (
            <Item
              key={k}
              item={p}
              path={partPath(0, k)}
              head={<Head p={p} total={sum(view.bars[0].parts)} step={step(p.label)} />}
            />
          ))}
        </div>
      ) : (
        <>
          <div className="legend">
            {names.map((n) => (
              <span key={n}>
                <i className={`s${step(n)}`} />
                {n}
              </span>
            ))}
          </div>
          {opened.length > 0 && (
            <div className="notes">
              {opened.map(([p, bi, k]) => (
                <Item
                  key={`${bi}-${k}`}
                  item={p}
                  path={partPath(bi, k)}
                  head={<Head p={p} total={sum(view.bars[bi].parts)} step={step(p.label)} bar={view.bars[bi].label} />}
                />
              ))}
            </div>
          )}
        </>
      )}
    </div>
  );
}

function Head({ p, total, step, bar }: { p: SharePart; total: number; step: number; bar?: string }) {
  return (
    <>
      <i className={`swatch s${step}`} />
      <span className="num">{pct(p.value / total)}</span>
      {bar && <span className="barname">{bar}</span>}
    </>
  );
}

const sum = (parts: SharePart[]) => parts.reduce((s, p) => s + p.value, 0);

function pct(share: number): string {
  const v = share * 100;
  return `${v >= 10 || v === 0 ? Math.round(v) : v.toFixed(1)}%`;
}
