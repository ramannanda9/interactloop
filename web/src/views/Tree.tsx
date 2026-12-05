import { useState } from "react";
import { Item } from "../components/Item";
import { useLoop } from "../loop";
import type { Tree as TreeT, TreeItem } from "../types";
import { useWidth } from "./Chart";

/**
 * Parts of a whole, or kinds of a thing. A broad tree is drawn as a map: the root in the
 * middle, branches out to both sides (one side when space is short). Every node is tappable;
 * what's open shows underneath, with its own "go deeper". A small tree stays a list.
 */
export function Tree({ view, path }: { view: TreeT; path: string }) {
  const [ref, W] = useWidth();
  const broad = count(view.items) >= 6 || depth(view.items) >= 2;
  const plan = broad ? layout(view, W) : null;
  const [asList, setAsList] = useState(false);
  const map = plan && !asList;
  return (
    <div ref={ref}>
      {plan && (
        <div className="layouttoggle" role="group" aria-label="Layout">
          <button aria-pressed={!asList} onClick={() => setAsList(false)}>
            Map
          </button>
          <button aria-pressed={asList} onClick={() => setAsList(true)}>
            List
          </button>
        </div>
      )}
      {map ? (
        <MindMap view={view} path={path} plan={plan} />
      ) : (
        <>
          {view.root && <div className="root">{view.root}</div>}
          <Branch items={view.items} path={`${path}/items`} />
        </>
      )}
    </div>
  );
}

function Branch({ items, path }: { items: TreeItem[]; path: string }) {
  return (
    <ul className="tree">
      {items.map((it, i) => (
        <li key={i}>
          <Item item={it} path={`${path}/${i}`} />
          {!!it.children?.length && <Branch items={it.children} path={`${path}/${i}/children`} />}
        </li>
      ))}
    </ul>
  );
}

// ── the map ───────────────────────────────────────────────────────────────────

const ROW = 36; // vertical room per leaf (ROW2 when some label takes two lines)
const ROW2 = 48;
const PILL_H = 26; // one line; PILL_H2 for two
const PILL_H2 = 40;
const GAP = 22; // between columns, for the connecting curves
const CHAR = 6.9; // average width of a 12.5px label character

interface Node {
  item: TreeItem | null; // null: the root
  label: string;
  lines: string[]; // the label, wrapped to fit its pill (two lines at most)
  path: string;
  col: number; // 0 = root; negative = left side
  y: number;
  parent?: Node;
}

interface Plan {
  nodes: Node[];
  W: number;
  H: number;
  colW: number;
  cx: number; // x of the root column's left edge
}

/** A label in at most two lines of `max` characters: words kept whole where they fit. */
function wrap(label: string, max: number): string[] {
  if (label.length <= max) return [label];
  const words = label.split(" ");
  let first = "";
  while (words.length && (first ? `${first} ${words[0]}` : words[0]).length <= max) {
    first = first ? `${first} ${words.shift()}` : words.shift()!;
  }
  if (!first) return [label.slice(0, max - 1) + "…"]; // one long word
  const rest = words.join(" ");
  return [first, rest.length > max ? `${rest.slice(0, max - 1)}…` : rest];
}

function count(items: TreeItem[]): number {
  return items.reduce((n, it) => n + 1 + count(it.children ?? []), 0);
}

function depth(items: TreeItem[]): number {
  return items.length ? 1 + Math.max(...items.map((it) => depth(it.children ?? []))) : 0;
}

function leaves(it: TreeItem): number {
  return it.children?.length ? it.children.reduce((n, c) => n + leaves(c), 0) : 1;
}

/** Where every node goes, or null when the width can't hold a readable map. */
function layout(view: TreeT, W: number): Plan | null {
  const d = depth(view.items);
  const twoSided = view.items.length >= 4 && W / (2 * d + 1) >= 124;
  const cols = twoSided ? 2 * d + 1 : d + 1;
  const colW = Math.min(190, W / cols);
  if (colW < 112) return null;
  const used = colW * cols;
  const max = Math.floor((colW - GAP - 14) / CHAR);
  const all: string[] = [];
  const walk = (items: TreeItem[]) => items.forEach((it) => (all.push(it.label), walk(it.children ?? [])));
  walk(view.items);
  const row = all.some((l) => wrap(l, max).length > 1) ? ROW2 : ROW;
  const cx = twoSided ? (W - colW) / 2 : (W - used) / 2;

  // Two sides of about equal height: split where half the leaves are on the right.
  let half = view.items.length;
  if (twoSided) {
    const total = view.items.reduce((n, it) => n + leaves(it), 0);
    let acc = 0;
    half = view.items.findIndex((it) => (acc += leaves(it)) >= total / 2) + 1;
    half = Math.min(Math.max(half, 1), view.items.length - 1);
  }
  const sides = [view.items.slice(0, half), view.items.slice(half)];
  const rows = sides.map((s) => s.reduce((n, it) => n + leaves(it), 0));
  const H = Math.max(...rows, 1) * row + 8;
  const rootLabel = view.root || view.title || "";
  const root: Node = {
    item: null,
    label: rootLabel,
    lines: wrap(rootLabel, max),
    path: "",
    col: 0,
    y: H / 2,
  };
  const nodes: Node[] = [root];

  sides.forEach((items, side) => {
    const dir = side === 0 ? 1 : -1;
    let y = (H - 8 - rows[side] * row) / 2 + 4; // center each side vertically
    const place = (it: TreeItem, p: string, col: number, parent: Node): Node => {
      const n: Node = {
        item: it,
        label: it.label,
        lines: wrap(it.label, max),
        path: p,
        col: col * dir,
        y: 0,
        parent,
      };
      nodes.push(n);
      if (it.children?.length) {
        const kids = it.children.map((c, k) => place(c, `${p}/children/${k}`, col + 1, n));
        n.y = (kids[0].y + kids[kids.length - 1].y) / 2;
      } else {
        n.y = y + row / 2;
        y += row;
      }
      return n;
    };
    const offset = side === 0 ? 0 : half;
    items.forEach((it, i) => place(it, `/items/${i + offset}`, 1, root));
  });
  return { nodes, W, H, colW, cx };
}

function MindMap({ view, path, plan }: { view: TreeT; path: string; plan: Plan }) {
  const loop = useLoop();
  const { nodes, W, H, colW, cx } = plan;
  const pillW = colW - GAP;
  const left = (n: Node) => cx + n.col * colW + (colW - pillW) / 2;
  const open = nodes.filter((n) => n.item && loop.isOpen(path + n.path));
  return (
    <>
      <div className="mindmap">
        <svg viewBox={`0 0 ${W} ${H}`} width={W} height={H} role="tree" aria-label={view.root || "Map"}>
          {nodes.map((n) => {
            if (!n.parent) return null;
            const p = n.parent;
            const toRight = n.col > 0;
            const x0 = left(p) + (toRight ? pillW : 0),
              x1 = left(n) + (toRight ? 0 : pillW);
            const mid = (x0 + x1) / 2;
            return <path key={n.path} className="edge" d={`M${x0},${p.y}C${mid},${p.y} ${mid},${n.y} ${x1},${n.y}`} />;
          })}
          {nodes.map((n) => {
            const full = path + n.path;
            const isOpen = !!n.item && loop.isOpen(full);
            const h = n.lines.length > 1 ? PILL_H2 : PILL_H;
            const act = () => n.item && loop.toggle(full);
            return (
              <g
                key={n.path || "root"}
                className={`node${n.item ? "" : " rootnode"}${isOpen ? " open" : ""}`}
                transform={`translate(${left(n)},${n.y - h / 2})`}
                {...(n.item
                  ? {
                      role: "treeitem",
                      tabIndex: 0,
                      "aria-expanded": isOpen,
                      "aria-label": n.label,
                      onClick: act,
                      onKeyDown: (e: React.KeyboardEvent) =>
                        (e.key === "Enter" || e.key === " ") && (e.preventDefault(), act()),
                    }
                  : {})}
              >
                <title>{n.label}</title>
                <rect width={pillW} height={h} rx={n.item ? 8 : 13} />
                <text x={pillW / 2} y={h / 2 + 4.5 - (n.lines.length - 1) * 7.5} textAnchor="middle">
                  {n.lines.map((l, k) => (
                    <tspan key={k} x={pillW / 2} dy={k ? 15 : 0}>
                      {l}
                    </tspan>
                  ))}
                </text>
                {!!n.item?.more?.length && !isOpen && <circle className="asked" cx={pillW - 6} cy={6} r={3} />}
              </g>
            );
          })}
        </svg>
      </div>
      {open.length > 0 && (
        <div className="mapopen">
          {open.map((n) => (
            <Item key={n.path} item={n.item!} path={path + n.path} />
          ))}
        </div>
      )}
    </>
  );
}
