import { useEffect, useId, useRef, useState } from "react";
import { Item } from "../components/Item";
import { nodeIndex, toMermaid } from "../lib/mermaid";
import { useLoop } from "../loop";
import { Walk } from "./Walk";
import type { Diagram as DiagramT, Item as ItemT } from "../types";

type Mermaid = typeof import("mermaid").default;
let mermaidLoad: Promise<Mermaid> | null = null;
const loadMermaid = () => (mermaidLoad ??= import("mermaid").then((m) => m.default));

const DARK = "(prefers-color-scheme: dark)";

/**
 * A diagram drawn by Mermaid (loaded on first use) from validated nodes and edges. Its parts
 * are the same tappable items as everywhere else, listed under the drawing: nodes for flow and
 * state diagrams, messages for sequence diagrams. Tapping a shape opens its item. A diagram
 * with a walk can be played: see Walk.
 */
export function Diagram({ view, path }: { view: DiagramT; path: string }) {
  const loop = useLoop();
  const box = useRef<HTMLDivElement>(null);
  const domId = `d${useId().replace(/[^a-zA-Z0-9]/g, "")}`;
  const [svg, setSvg] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  const [dark, setDark] = useState(() => matchMedia(DARK).matches);
  const seq = view.kind === "sequence";
  const parts: { item: ItemT; path: string }[] = seq
    ? view.edges.map((e, i) => ({ item: e as ItemT, path: `${path}/edges/${i}` }))
    : view.nodes.map((n, i) => ({ item: n, path: `${path}/nodes/${i}` }));

  useEffect(() => {
    const mq = matchMedia(DARK);
    const on = () => setDark(mq.matches);
    mq.addEventListener("change", on);
    return () => mq.removeEventListener("change", on);
  }, []);

  const source = toMermaid(view);
  useEffect(() => {
    let live = true;
    loadMermaid()
      .then(async (mermaid) => {
        const css = getComputedStyle(document.documentElement);
        const v = (name: string) => css.getPropertyValue(name).trim();
        mermaid.initialize({
          startOnLoad: false,
          securityLevel: "strict",
          layout: "dagre", // ELK is not bundled (vite.config.ts)
          flowchart: { subGraphTitleMargin: { top: 6, bottom: 10 } }, // a group's title clears its nodes
          theme: "base",
          darkMode: dark,
          fontFamily: getComputedStyle(document.body).fontFamily,
          themeVariables: {
            fontSize: "14px",
            background: v("--surface"),
            primaryColor: v("--soft"),
            primaryTextColor: v("--ink"),
            primaryBorderColor: v("--muted"),
            lineColor: v("--muted"),
            textColor: v("--ink"),
            actorBkg: v("--soft"),
            actorBorder: v("--muted"),
            actorTextColor: v("--ink"),
            signalColor: v("--ink"),
            signalTextColor: v("--ink"),
            sequenceNumberColor: v("--surface"),
            edgeLabelBackground: v("--surface"),
            labelBackgroundColor: v("--surface"),
            clusterBkg: v("--bg"),
            clusterBorder: v("--muted"),
          },
        });
        const { svg } = await mermaid.render(`${domId}-${dark ? "d" : "l"}`, source);
        if (live) setSvg(svg);
      })
      .catch((err) => {
        console.warn("diagram failed to render", err, source);
        if (live) setFailed(true);
      });
    return () => {
      live = false;
    };
  }, [source, dark, domId]);

  // Shapes → items: clicking toggles the item; open items are marked in the drawing.
  const targets = () => {
    const root = box.current;
    if (!root) return [] as [Element, number][];
    if (seq) return [...root.querySelectorAll(".messageText")].map((el, i) => [el, i] as [Element, number]);
    return [...root.querySelectorAll("g.node")]
      .map((el) => [el, nodeIndex(el)] as [Element, number | null])
      .filter((t): t is [Element, number] => t[1] !== null && t[1] < view.nodes.length);
  };
  useEffect(() => {
    for (const [el, i] of targets()) el.classList.toggle("picked", loop.isOpen(parts[i].path));
  });

  const onClick = (e: React.MouseEvent) => {
    for (const [el, i] of targets()) {
      if (el.contains(e.target as Node)) {
        loop.toggle(parts[i].path);
        document.querySelector(`.item[data-path="${parts[i].path}"]`)?.scrollIntoView({ block: "nearest", behavior: "smooth" });
        return;
      }
    }
  };

  return (
    <div className={`diagram ${view.kind}`}>
      {failed ? (
        <p className="muted">The drawing didn't load; the parts are below.</p>
      ) : svg ? (
        <div
          ref={box}
          className="drawing"
          role="img"
          aria-label={view.title ?? `${view.kind} diagram`}
          onClick={onClick}
          dangerouslySetInnerHTML={{ __html: svg }}
        />
      ) : (
        <div className="drawing loading" />
      )}
      {view.walk && view.kind !== "sequence" && <Walk view={view} root={box} ready={!!svg && !failed} />}
      <ol className="steps">
        {parts.map((p, i) => (
          <li key={i}>
            <Item item={p.item} path={p.path} head={seq ? <span className="num">{i + 1}</span> : undefined} />
          </li>
        ))}
      </ol>
    </div>
  );
}
