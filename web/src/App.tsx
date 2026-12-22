import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { ExplorePanel } from "./components/Explore";
import { RichText } from "./components/RichText";
import { Answer } from "./components/Answer";
import { turnOf } from "./lib/paths";
import { mergeFound } from "./lib/search";
import { THREADS_PAGE, useLoop } from "./loop";
import type { ThreadInfo } from "./loop";
import type { Found, ThreadState } from "./types";

const EXAMPLES = [
  "How do vaccines train the immune system?",
  "Index funds vs picking stocks",
  "What if interest rates go up 2%?",
  "How did the internet get started?",
];

// With earlier conversations to look back at: shows that you can ask about them.
const LOOK_BACK = "What did we talk about recently?";
const RECENT = 14 * 86400; // "recently", as recall reads it

const WIDE = "(min-width: 900px)";

export function App() {
  const loop = useLoop();
  const turns = loop.state.turns;
  // Wide screens keep the list beside the thread; narrow ones open it over the thread.
  const [side, setSide] = useState(() => matchMedia(WIDE).matches);
  const narrowClose = () => !matchMedia(WIDE).matches && setSide(false);
  return (
    <>
      <Header side={side} onSide={() => setSide(!side)} />
      <div className={`shell${side ? " side-open" : ""}`}>
        {side && <Sidebar onPick={narrowClose} />}
        {side && <div className="scrim" onClick={() => setSide(false)} />}
        <div className="pane">
          <main>
            <div className="thread">
              {!turns.length && !loop.busy && <Hello />}
              {turns.map((t, i) => (
                <Turn key={t.id} turn={t} path={`/turns/${i}`} last={i === turns.length - 1} />
              ))}
              {loop.error && <p className="err">{loop.error}</p>}
            </div>
          </main>
          <Composer />
        </div>
        <ExplorePanel />
      </div>
      <UndoToast />
      <ExplainSelection />
    </>
  );
}

/** A question and its answer. Folding hides the answer down to one line; nothing is lost. */
function Turn({ turn, path, last }: { turn: ThreadState["turns"][number]; path: string; last: boolean }) {
  const loop = useLoop();
  const folded = loop.isFolded(turn.id) && !turn.pending;
  return (
    <div className={`turn-wrap${folded ? " folded" : ""}`}>
      <div className={`ask${turn.ask.startsWith("!") ? " command" : ""}`}>{turn.ask}</div>
      {!turn.pending && (
        <button
          className="fold"
          aria-expanded={!folded}
          aria-label={folded ? "Show answer" : "Fold answer"}
          title={folded ? "Show answer" : "Fold answer"}
          onClick={() => loop.toggleFold(turn.id)}
        >
          <span className="chev" aria-hidden="true">
            ›
          </span>
        </button>
      )}
      {folded ? (
        <button className="folded-say" onClick={() => loop.toggleFold(turn.id)}>
          <RichText text={turn.say} />
        </button>
      ) : (
        <Answer slot={turn} path={path} last={last} />
      )}
    </div>
  );
}

function Header({ side, onSide }: { side: boolean; onSide: () => void }) {
  return (
    <header>
      <button
        className="hbtn icon"
        id="sideBtn"
        aria-label={side ? "Hide conversations" : "Show conversations"}
        aria-expanded={side}
        onClick={onSide}
      >
        ☰
      </button>
      <h1>interactloop</h1>
      <MapButton />
      <UsageChip />
    </header>
  );
}

/** Opens (or closes) the map: of this conversation's questions when it has some, else of
 * the ideas explored across conversations (only with the memory). */
function MapButton() {
  const loop = useLoop();
  const on = loop.explore !== null;
  const here = loop.state.turns.length > 0;
  if (!here && !(loop.memory && loop.threads.length)) return null;
  return (
    <button
      className={`hbtn${on ? " on" : ""}`}
      aria-pressed={on}
      title="What you've explored"
      onClick={() => loop.showExplore(on ? null : { kind: here ? "conversation" : "map" })}
    >
      Map
    </button>
  );
}

/** Conversations, newest first: open, rename (double-click or ✎), delete (with undo). */
function Sidebar({ onPick }: { onPick: () => void }) {
  const loop = useLoop();
  const [editing, setEditing] = useState<string | null>(null);
  const query = loop.search;
  const setQuery = loop.setSearch;
  const searching = !!query.trim();
  const { titled, found, more, loading } = useSearch(query);
  const rows = searching
    ? mergeFound(titled, found).filter((m) => m.thread.id !== loop.deleted?.id)
    : loop.threads.map((thread) => ({ thread, via: [] as Found[] }));
  const older = searching ? more : loop.moreThreads;
  const list = useRef<HTMLUListElement>(null);
  useLayoutEffect(() => {
    if (list.current) list.current.scrollTop = 0; // another search, or none: from the top
  }, [query]);
  return (
    <nav className="sidebar" aria-label="Conversations">
      <button className="newbtn" disabled={loop.busy} onClick={() => (loop.newThread(), onPick())}>
        + New conversation
      </button>
      {loop.threads.length > 1 && (
        <input
          className="search"
          type="search"
          placeholder={loop.memory ? "Search titles and ideas…" : "Search titles…"}
          aria-label="Search conversations"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          onKeyDown={(e) => e.key === "Escape" && setQuery("")}
        />
      )}
      {searching && !!found.length && (
        <button
          className="topic-open"
          onClick={() => (loop.showExplore({ kind: "map" }), onPick())}
          title="Every place it came up, across conversations"
        >
          See “{query.trim()}” over time
        </button>
      )}
      <ul ref={list}>
        {!loop.threads.length && <li className="none">No conversations yet.</li>}
        {searching && !loading && !rows.length && <li className="none">Nothing matches.</li>}
        {rows.map(({ thread: t, via }) => (
          <li key={t.id} className={`${t.id === loop.threadId ? "on" : ""}${via.length ? " has-via" : ""}`}>
            {editing === t.id ? (
              <RenameBox
                title={t.title}
                onDone={(title) => {
                  setEditing(null);
                  if (title !== null && title.trim() && title.trim() !== t.title) loop.renameThread(t.id, title);
                }}
              />
            ) : (
              <>
                <button
                  className="open"
                  title={t.title}
                  disabled={loop.busy && t.id !== loop.threadId}
                  aria-current={t.id === loop.threadId ? "page" : undefined}
                  onClick={() => (loop.openThread(t.id), onPick())}
                  onDoubleClick={() => setEditing(t.id)}
                >
                  {t.title}
                </button>
                {!!via.length && (
                  <span className="via">
                    {via.map((f) => (
                      <button
                        key={f.id}
                        className="via-idea"
                        disabled={loop.busy}
                        title={`Open where ${f.concept} came up`}
                        onClick={() => (loop.goTo(f), onPick())}
                      >
                        {f.concept}
                      </button>
                    ))}
                  </span>
                )}
                <button className="act" aria-label={`Rename “${t.title}”`} title="Rename" onClick={() => setEditing(t.id)}>
                  ✎
                </button>
                <button
                  className="act"
                  aria-label={`Delete “${t.title}”`}
                  title="Delete"
                  disabled={loop.busy && t.id === loop.threadId}
                  onClick={() => loop.deleteThread(t)}
                >
                  ×
                </button>
              </>
            )}
          </li>
        ))}
        {older && <ListEnd key={rows.length} onNear={older} />}
      </ul>
    </nav>
  );
}

/** The end of what's drawn of a scrolling list: says when it's about to come into view. */
function ListEnd({ onNear }: { onNear: () => void }) {
  const ref = useRef<HTMLLIElement>(null);
  const near = useRef(onNear);
  near.current = onNear;
  useEffect(() => {
    const el = ref.current!;
    const seen = new IntersectionObserver((e) => e.some((x) => x.isIntersecting) && near.current(), {
      root: el.parentElement,
      rootMargin: "300px",
    });
    seen.observe(el);
    return () => seen.disconnect();
  }, []);
  return <li ref={ref} className="list-end" aria-hidden="true" />;
}

/** What a search finds, asked a moment after typing stops: conversations by title, of all
 * there are, and where matching ideas came up. `more` lists further title matches. */
function useSearch(query: string) {
  const { memory, threads } = useLoop();
  const q = query.trim();
  const [limit, setLimit] = useState(THREADS_PAGE);
  const [got, setGot] = useState<{ q: string; titled: ThreadInfo[]; found: Found[] }>({ q: "", titled: [], found: [] });
  useEffect(() => setLimit(THREADS_PAGE), [q]);
  // `threads` changes after a rename, a delete or an undo: what was found may have too.
  useEffect(() => {
    if (!q) return setGot({ q, titled: [], found: [] });
    const ctl = new AbortController();
    const ask = (url: string) => fetch(url, { signal: ctl.signal }).then((r) => r.json());
    const t = setTimeout(() => {
      const text = encodeURIComponent(q);
      ask(`/api/threads?q=${text}&limit=${limit}`)
        .then((titled) => setGot((g) => ({ q, titled, found: g.q === q ? g.found : [] })))
        .then(() => (memory && q.length > 1 ? ask(`/api/memory/search?q=${text}`) : []))
        .then((found) => setGot((g) => ({ ...g, found })))
        .catch(() => {});
    }, 150);
    return () => (clearTimeout(t), ctl.abort());
  }, [q, memory, limit, threads]);
  const more = got.titled.length >= limit ? () => setLimit(limit + THREADS_PAGE) : null;
  return { ...got, more, loading: got.q !== q };
}

function RenameBox({ title, onDone }: { title: string; onDone: (title: string | null) => void }) {
  const [text, setText] = useState(title);
  const done = useRef(false);
  const finish = (value: string | null) => {
    if (done.current) return; // Enter, then the blur it causes
    done.current = true;
    onDone(value);
  };
  return (
    <input
      className="rename"
      aria-label="Conversation name"
      autoFocus
      value={text}
      maxLength={80}
      onFocus={(e) => e.target.select()}
      onChange={(e) => setText(e.target.value)}
      onBlur={() => finish(text)}
      onKeyDown={(e) => {
        if (e.key === "Enter") finish(text);
        if (e.key === "Escape") finish(null);
      }}
    />
  );
}

function UndoToast() {
  const loop = useLoop();
  if (!loop.deleted) return null;
  return (
    <div className="toast" role="status">
      <span>Deleted “{loop.deleted.title}”</span>
      <button onClick={loop.undoDelete}>Undo</button>
    </div>
  );
}

function Hello() {
  const loop = useLoop();
  const now = Date.now() / 1000;
  const back = loop.memory && loop.threads.some((t) => t.id !== loop.threadId && now - t.updated < RECENT);
  return (
    <div className="hello">
      <h2>Ask anything.</h2>
      <p>
        You'll get a short answer and something to explore: steps to tap through, a comparison, a chart, or sliders to
        play with. Tap anything to open it and ask about it. Select any words to ask what they mean.
      </p>
      {loop.canAnswer ? (
        <div className="chips">
          {back && (
            <button className="chipbtn back" title="Looks back at your earlier conversations" onClick={() => loop.ask(LOOK_BACK)}>
              {LOOK_BACK}
            </button>
          )}
          {EXAMPLES.slice(0, back ? 3 : undefined).map((q) => (
            <button key={q} className="chipbtn" onClick={() => loop.ask(q)}>
              {q}
            </button>
          ))}
        </div>
      ) : (
        <p className="err">
          No LLM is configured. Restart with <code>interactloop serve --provider …</code>.
        </p>
      )}
    </div>
  );
}

/** The model, and what's been spent since the server started (details on hover). */
function UsageChip() {
  const { llm, usage } = useLoop();
  const counts = Object.entries(usage?.searches ?? {});
  const searches = counts.reduce((n, [, c]) => n + c, 0);
  const k = (n: number) => (n >= 10_000 ? `${Math.round(n / 1000)}k` : n.toLocaleString());
  const title = usage
    ? [
        `Since the server started: ${usage.calls} model call${usage.calls === 1 ? "" : "s"},` +
          ` ${k(usage.tokens_in)} tokens in, ${k(usage.tokens_out)} out` +
          (usage.cost_usd ? ` (~$${usage.cost_usd.toFixed(2)})` : ""),
        searches || usage.cached
          ? `Searches: ${counts.map(([s, c]) => `${s} ${c}`).join(", ") || "none"}` +
            (usage.cached ? `; ${usage.cached} from the local cache (free)` : "")
          : "No web searches yet",
      ].join("\n")
    : undefined;
  return (
    <span className="chip" id="usage" title={title}>
      {llm ?? "no LLM"}
      {searches ? ` · ${searches} search${searches === 1 ? "" : "es"}` : ""}
    </span>
  );
}

/** Per conversation: may this one look things up? Off means nothing leaves the machine but
 * the question to the model. Hidden when there's nothing to look things up with. */
function WebToggle() {
  const loop = useLoop();
  const { builtin, sources, fetch } = loop.web;
  if (!loop.canAnswer || !(builtin || sources.length || fetch)) return null;
  const can = [
    ...(builtin || sources.length ? [`search the web (${[...(builtin ? ["built-in"] : []), ...sources].join(", ")})`] : []),
    ...(fetch ? ["read links you paste"] : []),
  ].join(" and ");
  return (
    <button
      type="button"
      id="webToggle"
      className={`webtoggle${loop.webOn ? " on" : ""}`}
      aria-pressed={loop.webOn}
      title={loop.webOn ? `Web on: may ${can}. Click to turn off for this conversation.` : `Web off for this conversation: nothing is searched or fetched. Click to allow it to ${can}.`}
      onClick={loop.toggleWeb}
    >
      Web
    </button>
  );
}

/** Per conversation: may this one look through the folder the server was started in? */
function FolderToggle() {
  const loop = useLoop();
  const folder = loop.web.folder;
  if (!loop.canAnswer || !folder) return null;
  return (
    <button
      type="button"
      id="folderToggle"
      className={`webtoggle${loop.filesOn ? " on" : ""}`}
      aria-pressed={loop.filesOn}
      title={
        loop.filesOn
          ? `May read files in ${folder} (what it reads is sent to the model), and runs commands you type with “!”. Click to turn off for this conversation.`
          : `Not reading ${folder} or running commands in this conversation. Click to allow it.`
      }
      onClick={loop.toggleFiles}
    >
      {folder}
    </button>
  );
}

function Composer() {
  const loop = useLoop();
  const [text, setText] = useState("");
  const ref = useRef<HTMLTextAreaElement>(null);
  const autosize = () => {
    const t = ref.current;
    if (!t) return;
    t.style.height = "auto";
    t.style.height = `${Math.min(t.scrollHeight, 160)}px`;
  };
  useEffect(() => {
    if (!loop.busy && loop.canAnswer && matchMedia("(pointer: fine)").matches) ref.current?.focus({ preventScroll: true });
  }, [loop.busy, loop.canAnswer]);
  // A suggested command lands here to be read (and edited) before Enter runs it.
  useEffect(() => {
    if (!loop.prefilled) return;
    setText(loop.prefilled.text);
    requestAnimationFrame(() => (autosize(), ref.current?.focus()));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [loop.prefilled]);
  const folder = loop.web.folder && loop.filesOn ? loop.web.folder : null;
  const submit = () => {
    if (!text.trim() || loop.busy) return;
    loop.ask(text);
    setText("");
    requestAnimationFrame(autosize);
  };
  return (
    <div className="composer">
      <form
        onSubmit={(e) => {
          e.preventDefault();
          submit();
        }}
      >
        <textarea
          ref={ref}
          id="input"
          rows={1}
          value={text}
          className={text.startsWith("!") ? "command" : undefined}
          disabled={loop.busy || !loop.canAnswer}
          placeholder={
            !loop.canAnswer
              ? "No LLM configured"
              : (loop.state.turns.length ? "Ask a follow-up…" : "Ask anything…") +
                (folder ? `   (! command runs it in ${folder})` : "")
          }
          onChange={(e) => (setText(e.target.value), autosize())}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
              e.preventDefault();
              submit();
            }
          }}
        />
        <FolderToggle />
        <WebToggle />
        {loop.busy ? (
          <button type="button" className="send stop" aria-label="Stop" onClick={loop.stop}>
            ■
          </button>
        ) : (
          <button className="send" aria-label="Send" disabled={!loop.canAnswer}>
            ↑
          </button>
        )}
      </form>
    </div>
  );
}

/** Select words in an answer → "What's “…”?" */
function ExplainSelection() {
  const loop = useLoop();
  const [pick, setPick] = useState<{ text: string; path: string; left: number; top: number } | null>(null);
  useEffect(() => {
    const onChange = () => {
      const sel = getSelection();
      const text = sel?.toString().replace(/\s+/g, " ").trim() ?? "";
      const node = sel?.anchorNode?.parentElement;
      if (!text || text.length > 300 || !sel?.rangeCount || !node?.closest(".turn") || node.closest("button, textarea, input")) {
        return setPick(null);
      }
      const r = sel.getRangeAt(0).getBoundingClientRect();
      const path =
        (node.closest(".item") as HTMLElement | null)?.dataset.path ??
        turnOf((node.closest("[data-path]") as HTMLElement | null)?.dataset.path ?? "");
      setPick({ text, path, left: r.left + scrollX, top: r.top + scrollY });
    };
    document.addEventListener("selectionchange", onChange);
    return () => document.removeEventListener("selectionchange", onChange);
  }, []);
  if (!pick || loop.busy || !loop.canAnswer) return null;
  const short = pick.text.length > 32 ? `${pick.text.slice(0, 31)}…` : pick.text;
  return (
    <button
      id="explain"
      className="explain"
      style={{ left: Math.max(8, Math.min(pick.left, innerWidth - 270)), top: pick.top - 40 }}
      onPointerDown={(e) => e.preventDefault()} // keep the selection
      onClick={() => {
        getSelection()?.removeAllRanges();
        setPick(null);
        loop.explain(pick.text, pick.path);
      }}
    >
      What's “{short}”?
    </button>
  );
}
