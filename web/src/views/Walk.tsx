import { type RefObject, useEffect, useMemo, useRef, useState } from "react";
import { RichText } from "../components/RichText";
import { drawnId, edgeEnds, walkFrames } from "../lib/walk";
import type { Diagram } from "../types";

const STEP_MS = 2200; // a repeat pass replays steps already read, so it goes faster
const REPEAT_MS = 1100;
const TRAVEL_MS = 650;
const reduced = () => matchMedia("(prefers-reduced-motion: reduce)").matches;

/** The drawn element for a Mermaid node (…-n3-…) or group (…g0…) id inside the SVG. */
function drawn(root: Element, id: string): SVGGraphicsElement | null {
  const re = new RegExp(`(?:^|[-_])${id}(?:$|[-_])`);
  const sel = id.startsWith("g") ? "g.cluster" : "g.node";
  for (const el of root.querySelectorAll<SVGGraphicsElement>(sel)) {
    if (re.test(el.getAttribute("data-id") ?? "") || re.test(el.id)) return el;
  }
  return null;
}

/** The drawn arrow from one of `from` to one of `to`: Mermaid names flowchart edges L_<from>_<to>_<n>. */
function arrow(root: Element, from: string[], to: string[]): SVGPathElement | null {
  for (const p of root.querySelectorAll<SVGPathElement>("path")) {
    const m = (p.getAttribute("data-id") ?? p.id).match(/L_([a-z]\d+)_([a-z]\d+)_\d+$/);
    if (m && from.includes(m[1]) && to.includes(m[2])) return p;
  }
  return null;
}

/** Moves a dot along `path` (or straight between two shapes) in the drawing's own coordinates. */
function travel(svg: SVGSVGElement, along: (t: number) => DOMPoint): () => void {
  const dot = document.createElementNS("http://www.w3.org/2000/svg", "circle");
  dot.setAttribute("r", "6");
  dot.setAttribute("class", "walk-dot");
  svg.appendChild(dot);
  const start = performance.now();
  let raf = 0;
  const tick = (now: number) => {
    const t = Math.min(1, (now - start) / TRAVEL_MS);
    const p = along(t < 0.5 ? 2 * t * t : 1 - (-2 * t + 2) ** 2 / 2); // ease in-out
    dot.setAttribute("cx", String(p.x));
    dot.setAttribute("cy", String(p.y));
    if (t < 1) raf = requestAnimationFrame(tick);
    else dot.remove();
  };
  raf = requestAnimationFrame(tick);
  return () => {
    cancelAnimationFrame(raf);
    dot.remove();
  };
}

/** Screen → SVG user space, so the dot lands on the drawing however it's scaled. */
const toSvg = (svg: SVGSVGElement, m: DOMMatrix | null, x: number, y: number) =>
  new DOMPoint(x, y).matrixTransform((svg.getScreenCTM()?.inverse() ?? new DOMMatrix()).multiply(m ?? new DOMMatrix()));

function centre(svg: SVGSVGElement, el: Element): DOMPoint {
  const r = el.getBoundingClientRect();
  return toSvg(svg, null, r.x + r.width / 2, r.y + r.height / 2);
}

/**
 * Plays a diagram's walk over its drawing: each frame lights a node or group, a dot runs along
 * the arrow from the last one, and the step's note shows below. Stopped, any step can be
 * reached with the arrows or the scrubber; the shapes stay tappable throughout.
 */
export function Walk({ view, root, ready }: { view: Diagram; root: RefObject<HTMLDivElement | null>; ready: boolean }) {
  const frames = useMemo(() => walkFrames(view), [view]);
  const [at, setAt] = useState(-1); // -1: not started
  const [playing, setPlaying] = useState(false);
  const prev = useRef(-1);

  // Advance while playing; stop on the last frame.
  useEffect(() => {
    if (!playing) return;
    if (at >= frames.length - 1) {
      setPlaying(false);
      return;
    }
    const wait = at < 0 ? 0 : (frames[at].pass?.n ?? 1) > 1 ? REPEAT_MS : STEP_MS;
    const t = setTimeout(() => setAt((i) => i + 1), wait);
    return () => clearTimeout(t);
  }, [playing, at, frames.length]);

  // Light the current shape, and run the dot in from the previous one when stepping forward.
  useEffect(() => {
    const box = root.current;
    const svg = box?.querySelector("svg");
    if (!ready || !box || !svg) return;
    const from = prev.current;
    prev.current = at;
    for (const el of box.querySelectorAll(".lit")) el.classList.remove("lit");
    if (at < 0) return;
    const cur = frames[at];
    const id = drawnId(view, cur.at);
    const el = id ? drawn(box, id) : null;
    el?.classList.add("lit");
    // A tall diagram: keep the lit shape on screen (the controls stick to the bottom). Only on a
    // step: the effect also re-runs whenever the conversation updates, and you may be reading below.
    if (from !== at) el?.scrollIntoView({ block: "nearest", behavior: reduced() ? "auto" : "smooth" });
    if (from !== at - 1 || from < 0 || reduced()) return;
    const last = frames[from];
    if (last.at === cur.at) return;
    const [a, b] = edgeEnds(view, last.at, cur.at);
    const path = arrow(box, a, b);
    if (path) {
      const len = path.getTotalLength();
      const m = path.getScreenCTM();
      return travel(svg, (t) => {
        const p = path.getPointAtLength(t * len);
        return toSvg(svg, m, p.x, p.y);
      });
    }
    // State diagrams (and arrows Mermaid names differently): straight across, if they're joined.
    const lastId = drawnId(view, last.at);
    const lastEl = lastId ? drawn(box, lastId) : null;
    const joined = view.edges.some((e) => a.includes(drawnId(view, e.from) ?? "") && b.includes(drawnId(view, e.to) ?? ""));
    if (!lastEl || !el || !joined) return;
    const p0 = centre(svg, lastEl);
    const p1 = centre(svg, el);
    return travel(svg, (t) => new DOMPoint(p0.x + (p1.x - p0.x) * t, p0.y + (p1.y - p0.y) * t));
  }, [at, ready, frames, view, root]);

  const go = (i: number) => {
    setPlaying(false);
    setAt(Math.max(0, Math.min(frames.length - 1, i)));
  };
  const play = () => {
    if (playing) return setPlaying(false);
    if (at >= frames.length - 1) {
      prev.current = -1;
      setAt(-1);
    }
    setPlaying(true);
  };

  const cur = at >= 0 ? frames[at] : null;
  const step = cur ? view.walk![cur.step] : null;
  return (
    <div className="walk">
      <div className="walk-controls">
        <button type="button" className="walk-play" onClick={play} aria-label={playing ? "Pause" : "Play"}>
          {playing ? "❚❚" : "▶"}
          <span>{playing ? "Pause" : at >= frames.length - 1 ? "Replay" : at >= 0 ? "Resume" : "Play"}</span>
        </button>
        <button type="button" onClick={() => go(at - 1)} disabled={at <= 0} aria-label="Previous step">‹</button>
        <button type="button" onClick={() => go(at + 1)} disabled={at >= frames.length - 1} aria-label="Next step">›</button>
        <input
          type="range"
          min={0}
          max={frames.length - 1}
          value={Math.max(0, at)}
          onChange={(e) => go(Number(e.target.value))}
          aria-label="Step"
        />
        <span className="walk-count">{at >= 0 ? `${at + 1} / ${frames.length}` : `${frames.length} steps`}</span>
      </div>
      <p className="walk-note" aria-live="polite">
        {cur?.pass && (
          <span className="walk-pass">
            {cur.pass.skipped ? "… " : ""}pass {cur.pass.n} of {cur.pass.of}
          </span>
        )}
        {step ? <RichText text={step.note} /> : <span className="muted">Press play to watch it run.</span>}
      </p>
    </div>
  );
}
