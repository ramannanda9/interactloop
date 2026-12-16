import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { arcs, countQuestions, marker, questionTree, type MapNode } from "../lib/explore";
import { useLoop } from "../loop";
import type { Explored, IdeaRow, ThreadState, Topic, TopicStep, Trail, TrailStep } from "../types";
import { day } from "./Answer";

const WIDE = "(min-width: 900px)";

/** The side panel: what this conversation explored (a tree of its questions), or where
 * one idea came up over time, across conversations. Each entry opens its place. */
export function ExplorePanel() {
  const loop = useLoop();
  const e = loop.explore;
  const q = useDebounced(loop.search.trim(), 250);
  const topic = e?.kind === "map" && loop.memory && q.length >= 2;
  // Which view of everything: kept while the panel comes and goes, and on the way back
  // from an idea's trail. Ideas need the memory; without it there are only conversations.
  const [tab, setTab] = useState<"ideas" | "conversations">("ideas");
  const view = loop.memory ? tab : "conversations";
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
    <aside
      className="explore"
      aria-label={topic ? `${q} over time` : e.kind === "map" ? "What you've explored" : `Trail of ${e.concept}`}
    >
      <div className="explore-head">
        {e.kind === "trail" && (
          <button className="act back" aria-label="Back to the map" title="Back to the map" onClick={() => loop.showExplore({ kind: "map" })}>
            ‹
          </button>
        )}
        <h2>{topic ? `“${q}” over time` : e.kind === "map" ? "What you've explored" : e.concept}</h2>
        <button className="act" aria-label="Close" title="Close (Esc)" onClick={() => loop.showExplore(null)}>
          ×
        </button>
      </div>
      {e.kind === "map" && !topic && loop.memory && (
        <div className="explore-tabs" role="tablist">
          {(["ideas", "conversations"] as const).map((t) => (
            <button key={t} role="tab" aria-selected={view === t} onClick={() => setTab(t)}>
              {t === "ideas" ? "Ideas" : "Conversations"}
            </button>
          ))}
        </div>
      )}
      {topic ? (
        <TopicTimeline key={q} q={q} onGo={leave} />
      ) : e.kind === "map" ? (
        view === "ideas" ? (
          <IdeasOverview />
        ) : (
          <AllConversations onGo={leave} />
        )
      ) : (
        <IdeaTrail key={e.id} id={e.id} onGo={leave} />
      )}
    </aside>
  );
}

/** Every idea remembered, one row each: those explored further first, then those that
 * only came up, newest first. Each opens its trail. */
function IdeasOverview() {
  const loop = useLoop();
  const [ideas, setIdeas] = useState<IdeaRow[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    const ctl = new AbortController();
    fetch("/api/memory/ideas", { signal: ctl.signal })
      .then((r) => (r.ok ? r.json() : Promise.reject(new Error(`Error ${r.status}`))))
      .then((d: IdeaRow[]) => (setIdeas(d), setError(null)))
      .catch((e: Error) => e.name !== "AbortError" && setError(e.message));
    return () => ctl.abort();
  }, [loop.threads]);
  if (error) return <p className="explore-sub">Couldn't load the ideas: {error}</p>;
  if (!ideas) return <p className="explore-sub">Loading…</p>;
  if (!ideas.length) return <p className="explore-sub">No ideas yet: they're remembered as you ask.</p>;
  const further = ideas.filter((i) => i.explored);
  const rest = ideas.filter((i) => !i.explored);
  const list = (rows: IdeaRow[]) => (
    <ul className="ideas">
      {rows.map((i) => (
        <li key={i.id}>
          <button
            className="idea-row"
            title="Where this idea came up over time"
            onClick={() => loop.showExplore({ kind: "trail", id: i.id, concept: i.concept })}
          >
            <span className="idea-name">{i.concept}</span>
            <span className="meta">
              {i.places} {i.places === 1 ? "place" : "places"}
              {i.conversations > 1 && <> · {i.conversations} conversations</>} · {when(i.last)}
            </span>
          </button>
          {i.summary && (
            <div className="idea-sum">
              <span className="sum-tag">Summary</span>
              <span className="sum-text">{i.summary}</span>
            </div>
          )}
        </li>
      ))}
    </ul>
  );
  return (
    <>
      <p className="explore-sub">
        {ideas.length} {ideas.length === 1 ? "idea" : "ideas"}. Open one to see where it came up.
      </p>
      {!!further.length && (
        <>
          <h3 className="ideas-head">Explored further</h3>
          {list(further)}
        </>
      )}
      {!!rest.length && (
        <>
          <h3 className="ideas-head">Came up</h3>
          {list(rest)}
        </>
      )}
    </>
  );
}

const GUTTER_X = 30; // where the conversations' dots sit, in the map's gutter

/** Every conversation, newest first, with lines between those that share an idea (solid:
 * an answer built on it; dashed: it came up again). Each opens into its question tree. */
function AllConversations({ onGo }: { onGo: () => void }) {
  const loop = useLoop();
  const [data, setData] = useState<Explored | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [expanded, setExpanded] = useState<Set<string>>(() => new Set([loop.threadId]));
  const [states, setStates] = useState<Map<string, ThreadState>>(new Map());
  const listRef = useRef<HTMLOListElement>(null);
  const [ys, setYs] = useState<Map<string, number>>(new Map());

  // Again after each answer, rename or delete: those change the list of conversations.
  useEffect(() => {
    const ctl = new AbortController();
    fetch("/api/explored", { signal: ctl.signal })
      .then((r) => (r.ok ? r.json() : Promise.reject(new Error(`Error ${r.status}`))))
      .then((d: Explored) => (setData(d), setError(null)))
      .catch((e: Error) => e.name !== "AbortError" && setError(e.message));
    return () => ctl.abort();
  }, [loop.threads]);

  // The open conversation starts unfolded.
  useEffect(() => setExpanded((x) => (x.has(loop.threadId) ? x : new Set(x).add(loop.threadId))), [loop.threadId]);

  // Where each conversation's dot is, for the lines between them.
  useLayoutEffect(() => {
    const list = listRef.current;
    if (!list) return;
    const measure = () => {
      const next = new Map<string, number>();
      list.querySelectorAll<HTMLElement>(":scope > li[data-thread]").forEach((li) => {
        next.set(li.dataset.thread!, li.offsetTop + 16);
      });
      setYs((prev) => (same(prev, next) ? prev : next));
    };
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(list);
    return () => ro.disconnect();
  }, [data, expanded, states, loop.state]);

  const toggle = (thread: string) => {
    setExpanded((x) => {
      const n = new Set(x);
      if (!n.delete(thread)) n.add(thread);
      return n;
    });
    if (thread !== loop.threadId && !states.has(thread)) {
      fetch(`/api/threads/${encodeURIComponent(thread)}`)
        .then((r) => r.json())
        .then((st: ThreadState) => setStates((m) => new Map(m).set(thread, st)))
        .catch(() => {});
    }
  };

  if (error) return <p className="explore-none">{error}</p>;
  if (!data) return <p className="explore-none">Loading…</p>;
  if (!data.conversations.length) return <p className="explore-none">Nothing asked yet.</p>;
  const title = new Map(data.conversations.map((c) => [c.thread, c.title]));
  const lines = arcs(data.links, ys, GUTTER_X);
  const total = data.conversations.reduce((n, c) => n + c.questions, 0);
  return (
    <>
      <p className="explore-sub">
        {data.conversations.length} {data.conversations.length === 1 ? "conversation" : "conversations"}, {total}{" "}
        {total === 1 ? "question" : "questions"}
        {!!data.links.length && `, ${data.links.length} ${data.links.length === 1 ? "link" : "links"} through shared ideas`}
        {!loop.memory && " (ideas aren't remembered, so there are no links)"}
      </p>
      <div className="convmap">
        <svg className="convlines" aria-hidden="true" width={GUTTER_X + 6} height="100%">
          {lines.map((a) => (
            <path key={a.key} d={a.d} className={a.kind}>
              <title>{a.label}</title>
            </path>
          ))}
        </svg>
        <ol ref={listRef}>
          {data.conversations.map((c) => {
            const open = expanded.has(c.thread);
            const st = c.thread === loop.threadId ? loop.state : states.get(c.thread);
            const incoming = data.links.filter((l) => l.to === c.thread);
            return (
              <li key={c.thread} data-thread={c.thread} className={c.thread === loop.threadId ? "on" : undefined}>
                <div className="conv-head">
                  <button
                    className="conv-toggle"
                    aria-expanded={open}
                    aria-label={`${open ? "Hide" : "Show"} the questions in “${c.title}”`}
                    onClick={() => toggle(c.thread)}
                  >
                    {open ? "▾" : "▸"}
                  </button>
                  <button
                    className="conv-title"
                    disabled={loop.busy}
                    onClick={() => (loop.goTo({ thread: c.thread, title: c.title, path: "/turns/0", last: c.started }), onGo())}
                  >
                    {c.title}
                  </button>
                </div>
                <div className="conv-meta">
                  {day(c.started)} · {c.questions} {c.questions === 1 ? "question" : "questions"}
                </div>
                {!!incoming.length && (
                  <ul className="conv-links">
                    {incoming.map((l, i) => (
                      <li key={i} className={l.kind}>
                        {l.kind === "built_on" ? "Built on " : "Also "}
                        {l.id ? (
                          <button
                            className="link-idea"
                            title="Where it came up over time"
                            onClick={() => loop.showExplore({ kind: "trail", id: l.id!, concept: l.concept })}
                          >
                            {l.concept}
                          </button>
                        ) : (
                          l.concept
                        )}
                        {l.kind === "built_on" ? " from " : " in "}
                        <button
                          className="link-from"
                          disabled={loop.busy}
                          onClick={() =>
                            (loop.goTo({ thread: l.from, title: title.get(l.from) ?? "", path: l.from_path, last: l.at ?? 0 }), onGo())
                          }
                        >
                          {title.get(l.from)}
                        </button>
                      </li>
                    ))}
                  </ul>
                )}
                {open &&
                  (st ? (
                    <QuestionTree state={st} thread={c.thread} onGo={onGo} />
                  ) : (
                    <p className="explore-none">Loading…</p>
                  ))}
              </li>
            );
          })}
        </ol>
      </div>
    </>
  );
}

function same(a: Map<string, number>, b: Map<string, number>) {
  return a.size === b.size && [...a].every(([k, v]) => b.get(k) === v);
}

function QuestionTree({ state, thread, onGo }: { state: ThreadState; thread: string; onGo: () => void }) {
  const tree = questionTree(state);
  if (!tree.length) return <p className="explore-none">Nothing asked here yet.</p>;
  const deeper = countQuestions(tree) - tree.length;
  return (
    <>
      {deeper > 0 && (
        <p className="explore-sub tight">
          {tree.length} {tree.length === 1 ? "question" : "questions"}, {deeper} more about parts of the answers
        </p>
      )}
      <ol className="qtree">
        {tree.map((n) => (
          <MapItem key={n.path} n={n} thread={thread} onGo={onGo} />
        ))}
      </ol>
    </>
  );
}

function MapItem({ n, thread, onGo }: { n: MapNode; thread: string; onGo: () => void }) {
  const loop = useLoop();
  const about = n.under && n.under !== n.ask ? n.under : "";
  return (
    <li>
      <button
        className="qnode"
        disabled={loop.busy}
        onClick={() => (loop.goTo({ thread, title: "", path: n.path, last: n.at ?? 0 }), onGo())}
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
            <MapItem key={c.path} n={c} thread={thread} onGo={onGo} />
          ))}
        </ol>
      )}
    </li>
  );
}

/** `value`, once it has stopped changing for `ms`. */
function useDebounced<T>(value: T, ms: number): T {
  const [v, setV] = useState(value);
  useEffect(() => {
    const t = setTimeout(() => setV(value), ms);
    return () => clearTimeout(t);
  }, [value, ms]);
  return v;
}

/** Every place any idea matching the sidebar's search came up, across conversations,
 * newest first: how a topic was explored over time. */
function TopicTimeline({ q, onGo }: { q: string; onGo: () => void }) {
  const loop = useLoop();
  const [topic, setTopic] = useState<Topic | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    const ctl = new AbortController();
    fetch(`/api/memory/topic?q=${encodeURIComponent(q)}`, { signal: ctl.signal })
      .then((r) => (r.ok ? r.json() : Promise.reject(new Error(`Error ${r.status}`))))
      .then(setTopic)
      .catch((e: Error) => e.name !== "AbortError" && setError(e.message));
    return () => ctl.abort();
  }, [q, loop.threads]);
  if (error) return <p className="explore-none">{error}</p>;
  if (!topic) return <p className="explore-none">Loading…</p>;
  if (!topic.steps.length)
    return <p className="explore-none">No remembered idea matches “{q}”. Clear the search to see everything.</p>;
  const threads = new Set(topic.steps.map((s) => s.thread)).size;
  return (
    <>
      <p className="explore-sub">
        {topic.steps.length} {topic.steps.length === 1 ? "place" : "places"}
        {threads > 1 && ` in ${threads} conversations`}
        {!!topic.ideas.length && `, ${topic.ideas.length} remembered ${topic.ideas.length === 1 ? "idea" : "ideas"}`}.
        Clear the search to see everything.
      </p>
      <ol className="trail">
        {topic.steps.map((s, i) => (
          <TopicItem
            key={`${s.thread}${s.path}`}
            s={s}
            many={topic.ideas.length > 1}
            marks={marker(q, topic.ideas.flatMap((i) => [i.concept, ...i.aka]))}
            newThread={i === 0 || topic.steps[i - 1].thread !== s.thread}
            onGo={onGo}
          />
        ))}
      </ol>
    </>
  );
}

function Marked({ text, marks }: { text: string; marks: RegExp | null }) {
  if (!marks) return <>{text}</>;
  const out: React.ReactNode[] = [];
  let last = 0;
  for (const m of text.matchAll(marks)) {
    out.push(text.slice(last, m.index), <mark key={m.index}>{m[0]}</mark>);
    last = m.index! + m[0].length;
  }
  out.push(text.slice(last));
  return <>{out}</>;
}

/** One place on a topic's timeline: what was said about it there first, then what
 * happened and when, then the question it answered, for context. */
function TopicItem({
  s,
  many,
  marks,
  newThread,
  onGo,
}: {
  s: TopicStep;
  many: boolean;
  marks: RegExp | null;
  newThread: boolean;
  onGo: () => void;
}) {
  const loop = useLoop();
  const what = s.kinds.map((k) => KIND[k] ?? k).join(", ");
  const asked = s.asked || (s.under ? `Deeper into ${s.under}` : "");
  return (
    <li className={newThread ? "new-thread" : undefined}>
      {newThread && <div className="trail-thread">{s.title}</div>}
      <button
        className="qnode"
        disabled={loop.busy}
        onClick={() => (loop.goTo({ thread: s.thread, title: s.title, path: s.focus || s.path, last: s.at ?? 0 }), onGo())}
      >
        <span className="q excerpt">
          <Marked text={s.excerpt || asked || "(no longer there)"} marks={marks} />
        </span>
        <span className="meta">
          {what}
          {s.at != null && <> · {when(s.at)}</>}
        </span>
        {asked && s.excerpt && <span className="meta asked">asked: “{asked}”</span>}
      </button>
      {s.ideas.some((i) => many || i.summary) && (
        <div className="step-sums">
          {s.ideas.map((i) => (
            <div key={i.id} className="idea-sum">
              {i.summary && <span className="sum-tag">Summary</span>}
              {many && (
                <button
                  className="link-idea"
                  title="Where this idea came up over time"
                  onClick={() => loop.showExplore({ kind: "trail", id: i.id, concept: i.concept })}
                >
                  {i.concept}
                </button>
              )}
              {i.summary && <span className="sum-text">{i.summary}</span>}
            </div>
          ))}
        </div>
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

function TrailItem({
  s,
  ideas,
  newThread,
  onGo,
  disabled,
}: {
  s: TrailStep;
  ideas?: { id: string; concept: string }[];
  newThread: boolean;
  onGo: () => void;
  disabled: boolean;
}) {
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
      {!!ideas?.length && (
        <div className="step-ideas">
          {ideas.map((i) => (
            <button
              key={i.id}
              className="link-idea"
              title="Where this idea came up over time"
              onClick={() => loop.showExplore({ kind: "trail", id: i.id, concept: i.concept })}
            >
              {i.concept}
            </button>
          ))}
        </div>
      )}
    </li>
  );
}

/** "7 Dec, 14:05". */
function when(unix: number) {
  const t = new Date(unix * 1000).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
  return `${day(unix)}, ${t}`;
}
