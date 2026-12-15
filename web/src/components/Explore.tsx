import { useEffect, useState } from "react";
import { countQuestions, questionTree, type MapNode } from "../lib/explore";
import { useLoop } from "../loop";
import type { Trail, TrailStep } from "../types";
import { day } from "./Answer";

const WIDE = "(min-width: 900px)";

/** The side panel: what this conversation explored (a tree of its questions), or where
 * one idea came up over time, across conversations. Each entry opens its place. */
export function ExplorePanel() {
  const loop = useLoop();
  const e = loop.explore;
  useEffect(() => {
    if (!e) return;
    const onKey = (ev: KeyboardEvent) => ev.key === "Escape" && loop.showExplore(null);
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [e, loop]);
  if (!e) return null;
  // Narrow screens: the panel covers the thread, so going somewhere closes it.
  const leave = () => !matchMedia(WIDE).matches && loop.showExplore(null);
  return (
    <aside className="explore" aria-label={e.kind === "map" ? "What this conversation explored" : `Trail of ${e.concept}`}>
      <div className="explore-head">
        <h2>{e.kind === "map" ? "What this conversation explored" : e.concept}</h2>
        <button className="act" aria-label="Close" title="Close (Esc)" onClick={() => loop.showExplore(null)}>
          ×
        </button>
      </div>
      {e.kind === "map" ? <QuestionMap onGo={leave} /> : <IdeaTrail key={e.id} id={e.id} onGo={leave} />}
    </aside>
  );
}

function QuestionMap({ onGo }: { onGo: () => void }) {
  const loop = useLoop();
  const tree = questionTree(loop.state);
  if (!tree.length) return <p className="explore-none">Nothing asked here yet.</p>;
  const deeper = countQuestions(tree) - tree.length;
  return (
    <>
      <p className="explore-sub">
        {tree.length} {tree.length === 1 ? "question" : "questions"}
        {deeper > 0 && `, ${deeper} more about parts of the answers`}
      </p>
      <ol className="qtree">
        {tree.map((n) => (
          <MapItem key={n.path} n={n} onGo={onGo} />
        ))}
      </ol>
    </>
  );
}

function MapItem({ n, onGo }: { n: MapNode; onGo: () => void }) {
  const loop = useLoop();
  const about = n.under && n.under !== n.ask ? n.under : "";
  return (
    <li>
      <button
        className="qnode"
        disabled={loop.busy}
        onClick={() => (loop.goTo({ thread: loop.threadId, title: "", path: n.path, last: n.at ?? 0 }), onGo())}
      >
        <span className="q">{n.under && !about ? `Deeper into ${n.under}` : n.ask}</span>
        {(about || n.at) && (
          <span className="meta">
            {about && <>about {about}</>}
            {about && n.at && " · "}
            {n.at && when(n.at)}
          </span>
        )}
      </button>
      {!!n.children.length && (
        <ol>
          {n.children.map((c) => (
            <MapItem key={c.path} n={c} onGo={onGo} />
          ))}
        </ol>
      )}
    </li>
  );
}

const KIND: Record<string, string> = {
  asked: "explained",
  explain: "explained a passage",
  deeper: "went deeper",
  opened: "opened",
};

function IdeaTrail({ id, onGo }: { id: string; onGo: () => void }) {
  const loop = useLoop();
  const [trail, setTrail] = useState<Trail | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    const ctl = new AbortController();
    fetch(`/api/memory/${encodeURIComponent(id)}/trail`, { signal: ctl.signal })
      .then((r) => (r.ok ? r.json() : Promise.reject(new Error(r.status === 404 ? "This idea is forgotten." : `Error ${r.status}`))))
      .then(setTrail)
      .catch((e: Error) => e.name !== "AbortError" && setError(e.message));
    return () => ctl.abort();
  }, [id]);
  if (error) return <p className="explore-none">{error}</p>;
  if (!trail) return <p className="explore-none">Loading…</p>;
  if (!trail.steps.length) return <p className="explore-none">It no longer comes up anywhere.</p>;
  const threads = new Set(trail.steps.map((s) => s.thread)).size;
  return (
    <>
      <p className="explore-sub">
        {trail.summary && <>{trail.summary[0].toUpperCase() + trail.summary.slice(1)}. </>}
        Came up {trail.steps.length} {trail.steps.length === 1 ? "time" : "times"}
        {threads > 1 && ` in ${threads} conversations`}, from {day(trail.steps[0].at)}.
      </p>
      <ol className="trail">
        {trail.steps.map((s, i) => (
          <TrailItem key={`${s.thread}${s.path}`} s={s} newThread={i === 0 || trail.steps[i - 1].thread !== s.thread} onGo={onGo} disabled={loop.busy} />
        ))}
      </ol>
    </>
  );
}

function TrailItem({ s, newThread, onGo, disabled }: { s: TrailStep; newThread: boolean; onGo: () => void; disabled: boolean }) {
  const loop = useLoop();
  const grewFrom = s.start && s.start !== s.asked ? s.start : "";
  // A bare "go deeper" asked nothing in words: name the item it went into.
  const what = s.asked || (s.under ? `Deeper into ${s.under}` : "(no longer there)");
  const about = s.under && s.asked && s.under !== s.asked ? s.under : "";
  return (
    <li className={newThread ? "new-thread" : undefined}>
      {newThread && <div className="trail-thread">{s.title}</div>}
      <button className="qnode" disabled={disabled} onClick={() => (loop.goTo(s), onGo())}>
        <span className="q">{what}</span>
        <span className="meta">
          {s.kinds.map((k) => KIND[k] ?? k).join(", ")} · {when(s.at)}
        </span>
        {(about || grewFrom) && (
          <span className="meta">
            {about && <>about {about}</>}
            {about && grewFrom && " · "}
            {grewFrom && <>from “{grewFrom}”</>}
          </span>
        )}
      </button>
    </li>
  );
}

/** "7 Dec, 14:05". */
function when(unix: number) {
  const t = new Date(unix * 1000).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
  return `${day(unix)}, ${t}`;
}
