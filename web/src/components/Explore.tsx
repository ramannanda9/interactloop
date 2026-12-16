import { useEffect, useState } from "react";
import { marker } from "../lib/explore";
import { useLoop } from "../loop";
import type { IdeaRow, IdeaTopic, Topic, TopicStep, Trail, TrailStep } from "../types";
import { day } from "./Answer";

const WIDE = "(min-width: 900px)";

/** The side panel: the ideas explored across conversations, in topics; where one idea
 * came up over time; or, with a search, where a topic did. Each entry opens its place. */
export function ExplorePanel() {
  const loop = useLoop();
  const e = loop.explore;
  const q = useDebounced(loop.search.trim(), 250);
  const topic = e?.kind === "map" && loop.memory && q.length >= 2;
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
      {topic ? (
        <TopicTimeline key={q} q={q} onGo={leave} />
      ) : e.kind === "map" ? (
        <IdeasOverview />
      ) : (
        <IdeaTrail key={e.id} id={e.id} onGo={leave} />
      )}
    </aside>
  );
}

/** Every idea remembered, in topics (ideas close in meaning, grouped on this machine),
 * newest first. A topic unfolds into its ideas; an idea opens its trail. Ideas close to
 * no other are listed after the topics. */
function IdeasOverview() {
  const loop = useLoop();
  const [topics, setTopics] = useState<IdeaTopic[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [open, setOpen] = useState<Set<string>>(new Set());
  useEffect(() => {
    const ctl = new AbortController();
    fetch("/api/memory/ideas", { signal: ctl.signal })
      .then((r) => (r.ok ? r.json() : Promise.reject(new Error(`Error ${r.status}`))))
      .then((d: IdeaTopic[]) => (setTopics(d), setError(null)))
      .catch((e: Error) => e.name !== "AbortError" && setError(e.message));
    return () => ctl.abort();
  }, [loop.threads]);
  if (error) return <p className="explore-sub">Couldn't load the ideas: {error}</p>;
  if (!topics) return <p className="explore-sub">Loading…</p>;
  if (!topics.length) return <p className="explore-sub">No ideas yet: they're remembered as you ask.</p>;
  const grouped = topics.filter((t) => t.ideas.length > 1);
  const alone = topics.filter((t) => t.ideas.length === 1).map((t) => t.ideas[0]);
  const count = topics.reduce((n, t) => n + t.ideas.length, 0);
  const toggle = (name: string) =>
    setOpen((o) => {
      const next = new Set(o);
      if (!next.delete(name)) next.add(name);
      return next;
    });
  return (
    <>
      <p className="explore-sub">
        {count} {count === 1 ? "idea" : "ideas"}
        {!!grouped.length && `, ${grouped.length} ${grouped.length === 1 ? "topic" : "topics"}`}. Open one to see
        where it came up.
      </p>
      {!!grouped.length && (
        <ul className="topics">
          {grouped.map((t) => {
            const key = t.ideas[0].id;
            const isOpen = open.has(key);
            const others = t.ideas.map((i) => i.concept).filter((n) => n !== t.name);
            return (
              <li key={key} className={isOpen ? "open" : undefined}>
                <button className="topic-row" aria-expanded={isOpen} onClick={() => toggle(key)}>
                  <span className="topic-name">
                    <span className="chev">{isOpen ? "▾" : "▸"}</span>
                    {t.name}
                  </span>
                  <span className="meta">
                    {t.ideas.length} ideas · {t.places} {t.places === 1 ? "place" : "places"}
                    {t.conversations > 1 && <> · {t.conversations} conversations</>} · {when(t.last)}
                  </span>
                  {!isOpen && (
                    <span className="topic-also">
                      {others.slice(0, 4).join(" · ")}
                      {others.length > 4 && ` · +${others.length - 4} more`}
                    </span>
                  )}
                </button>
                {isOpen && <IdeaList ideas={t.ideas} />}
              </li>
            );
          })}
        </ul>
      )}
      {!!alone.length && (
        <>
          <h3 className="ideas-head">{grouped.length ? "Other ideas" : "Ideas"}</h3>
          <IdeaList ideas={[...alone].sort((a, b) => b.last - a.last)} />
        </>
      )}
    </>
  );
}

/** Ideas, one row each: name, how much and when, and its summary (tagged as one). */
function IdeaList({ ideas }: { ideas: IdeaRow[] }) {
  const loop = useLoop();
  return (
    <ul className="ideas">
      {ideas.map((i) => (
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
}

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
        {threads > 1 && ` in ${threads} conversations`}, since {day(trail.steps[trail.steps.length - 1].at)}.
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
