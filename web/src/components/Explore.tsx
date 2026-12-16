import { useEffect, useState } from "react";
import { countQuestions, marker, questionTree, type MapNode } from "../lib/explore";
import { useLoop } from "../loop";
import type { Explore, IdeaRow, IdeaTopic, Topic, TopicStep, Trail, TrailStep } from "../types";
import { day } from "./Answer";
import { RichText } from "./RichText";

const WIDE = "(min-width: 900px)";

/** The side panel: what this conversation explored (its questions and the questions
 * asked inside its answers); the ideas explored across conversations, in topics; where a
 * topic's ideas or one idea were explored over time; or, with a search, where the search
 * was. Each entry opens its place. */
export function ExplorePanel() {
  const loop = useLoop();
  const e = loop.explore;
  const q = useDebounced(loop.search.trim(), 250);
  const search = e?.kind === "map" && loop.memory && q.length >= 2;
  useEffect(() => {
    if (!e) return;
    const onKey = (ev: KeyboardEvent) => ev.key === "Escape" && loop.showExplore(null);
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [e, loop]);
  if (!e) return null;
  // Narrow screens: the panel covers the thread, so going somewhere closes it.
  const leave = () => !matchMedia(WIDE).matches && loop.showExplore(null);
  const title = search
    ? `“${q}” over time`
    : e.kind === "conversation"
      ? "This conversation"
      : e.kind === "map"
        ? "What you've explored"
        : e.kind === "topic"
          ? e.name
          : e.concept;
  const back: Explore | null = e.kind === "trail" ? (e.back ?? { kind: "map" }) : e.kind === "topic" ? { kind: "map" } : null;
  // Both scopes, when there is a conversation to map and a memory to span the others.
  const scopes = !search && (e.kind === "conversation" || e.kind === "map") && loop.memory && loop.state.turns.length > 0;
  return (
    <aside className="explore" aria-label={e.kind === "trail" && !search ? `Trail of ${e.concept}` : title}>
      <div className="explore-head">
        {back && (
          <button className="act back" aria-label="Back" title="Back" onClick={() => loop.showExplore(back)}>
            ‹
          </button>
        )}
        <h2>{title}</h2>
        <button className="act" aria-label="Close" title="Close (Esc)" onClick={() => loop.showExplore(null)}>
          ×
        </button>
      </div>
      {scopes && (
        <div className="scopes" role="group" aria-label="Map of">
          {(
            [
              ["conversation", "This conversation"],
              ["map", "All ideas"],
            ] as const
          ).map(([kind, label]) => (
            <button key={kind} aria-pressed={e.kind === kind} onClick={() => loop.showExplore({ kind })}>
              {label}
            </button>
          ))}
        </div>
      )}
      {search ? (
        <TopicTimeline key={q} q={q} about={q} onGo={leave} />
      ) : e.kind === "conversation" ? (
        <QuestionMap onGo={leave} />
      ) : e.kind === "map" ? (
        <IdeasOverview />
      ) : e.kind === "topic" ? (
        <TopicTimeline key={e.ids.join()} ids={e.ids} about={e.name} onGo={leave} />
      ) : (
        <IdeaTrail key={e.id} id={e.id} about={e.concept} onGo={leave} />
      )}
    </aside>
  );
}

/** The open conversation's questions, and under each the questions asked about items in
 * its answer, however deep. From the conversation alone: no memory needed. */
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
        <span className="q">
          <Text text={n.under && !about ? `Deeper into ${n.under}` : n.ask} />
        </span>
        {(about || n.at) && (
          <span className="meta">
            {about && (
              <>
                about <Text text={about} />
              </>
            )}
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

/** Every idea remembered, in topics (the subject answers put them under, or ideas close
 * in meaning, grouped on this machine), newest first. A topic opens where its ideas were
 * explored, over time; an idea opens its trail. Ideas in no topic are listed after. */
function IdeasOverview() {
  const loop = useLoop();
  const [topics, setTopics] = useState<IdeaTopic[] | null>(null);
  const [error, setError] = useState<string | null>(null);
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
            const others = t.ideas.map((i) => i.concept).filter((n) => n !== t.name);
            return (
              <li key={t.ideas[0].id}>
                <button
                  className="topic-row"
                  title="Where this topic was explored, over time"
                  onClick={() => loop.showExplore({ kind: "topic", name: t.name, ids: t.ideas.map((i) => i.id) })}
                >
                  <span className="topic-name">
                    {t.name}
                    <span className="chev">›</span>
                  </span>
                  <span className="meta">
                    {t.ideas.length} ideas · {t.places} {t.places === 1 ? "place" : "places"}
                    {t.conversations > 1 && <> · {t.conversations} conversations</>} · {when(t.last)}
                  </span>
                  <span className="topic-also">
                    {others.slice(0, 4).join(" · ")}
                    {others.length > 4 && ` · +${others.length - 4} more`}
                  </span>
                </button>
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
              <span className="sum-text">
                <Text text={i.summary} />
              </span>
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

/** Every place any idea matching the sidebar's search (`q`), or any of a topic's ideas
 * (`ids`), was explored, across conversations, newest first: a topic over time. */
function TopicTimeline({
  q = "",
  ids,
  about,
  onGo,
}: {
  q?: string;
  ids?: string[];
  about: string;
  onGo: () => void;
}) {
  const loop = useLoop();
  const [topic, setTopic] = useState<Topic | null>(null);
  const [error, setError] = useState<string | null>(null);
  const query = ids ? `ids=${encodeURIComponent(ids.join(","))}` : `q=${encodeURIComponent(q)}`;
  useEffect(() => {
    const ctl = new AbortController();
    fetch(`/api/memory/topic?${query}`, { signal: ctl.signal })
      .then((r) => (r.ok ? r.json() : Promise.reject(new Error(`Error ${r.status}`))))
      .then(setTopic)
      .catch((e: Error) => e.name !== "AbortError" && setError(e.message));
    return () => ctl.abort();
  }, [query, loop.threads]);
  if (error) return <p className="explore-none">{error}</p>;
  if (!topic) return <p className="explore-none">Loading…</p>;
  if (!topic.steps.length)
    return (
      <p className="explore-none">
        {ids ? "It no longer comes up anywhere." : <>No remembered idea matches “{q}”. Clear the search to see everything.</>}
      </p>
    );
  const threads = new Set(topic.steps.map((s) => s.thread)).size;
  return (
    <>
      <p className="explore-sub">
        {topic.steps.length} {topic.steps.length === 1 ? "place" : "places"}
        {threads > 1 && ` in ${threads} conversations`}
        {!!topic.ideas.length && `, ${topic.ideas.length} remembered ${topic.ideas.length === 1 ? "idea" : "ideas"}`}.
        {!ids && " Clear the search to see everything."}
      </p>
      <AskBack about={about} onGo={onGo} />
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

/** Text from an answer, as the answer draws it (math, `code`), with `marks` highlighted.
 * Its [n] citations are left out: there are no sources to link them to here. */
function Text({ text, marks = null }: { text: string; marks?: RegExp | null }) {
  return <RichText text={text.replace(/ ?\[\d{1,2}\]/g, "")} marks={marks} />;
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
          <Text text={s.excerpt || asked || "(no longer there)"} marks={marks} />
        </span>
        <span className="meta">
          {what}
          {s.at != null && <> · {when(s.at)}</>}
        </span>
        {asked && s.excerpt && (
          <span className="meta asked">
            asked: “<Text text={asked} />”
          </span>
        )}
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
                  onClick={() => loop.showExplore({ kind: "trail", id: i.id, concept: i.concept, back: loop.explore ?? undefined })}
                >
                  {i.concept}
                </button>
              )}
              {i.summary && (
                <span className="sum-text">
                  <Text text={i.summary} />
                </span>
              )}
            </div>
          ))}
        </div>
      )}
    </li>
  );
}

/** Asks, in the open conversation, what was said about this before: the answer looks back
 * at the earlier conversations (recall) and cites them. */
function AskBack({ about, onGo }: { about: string; onGo: () => void }) {
  const loop = useLoop();
  if (!loop.canAnswer) return null;
  return (
    <button
      className="ask-back"
      disabled={loop.busy}
      title="Asks here; the answer looks back at your earlier conversations and links to them"
      onClick={() => (loop.ask(`What did we say about ${about}?`), onGo())}
    >
      Ask what we said about “{about}”
    </button>
  );
}

const KIND: Record<string, string> = {
  asked: "explained",
  explain: "explained a passage",
  deeper: "went deeper",
  opened: "opened",
};

function IdeaTrail({ id, about, onGo }: { id: string; about: string; onGo: () => void }) {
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
        {trail.summary && (
          <>
            <Text text={trail.summary[0].toUpperCase() + trail.summary.slice(1)} />.{" "}
          </>
        )}
        Came up {trail.steps.length} {trail.steps.length === 1 ? "time" : "times"}
        {threads > 1 && ` in ${threads} conversations`}, since {day(trail.steps[trail.steps.length - 1].at)}.
      </p>
      <AskBack about={about} onGo={onGo} />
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
        <span className="q">
          <Text text={what} />
        </span>
        <span className="meta">
          {s.kinds.map((k) => KIND[k] ?? k).join(", ")} · {when(s.at)}
        </span>
        {(about || grewFrom) && (
          <span className="meta">
            {about && (
              <>
                about <Text text={about} />
              </>
            )}
            {about && grewFrom && " · "}
            {grewFrom && (
              <>
                from “<Text text={grewFrom} />”
              </>
            )}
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
              onClick={() => loop.showExplore({ kind: "trail", id: i.id, concept: i.concept, back: loop.explore ?? undefined })}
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
