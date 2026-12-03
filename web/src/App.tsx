import { useEffect, useRef, useState } from "react";
import { Answer } from "./components/Answer";
import { turnOf } from "./lib/paths";
import { useLoop } from "./loop";

const EXAMPLES = [
  "How do vaccines train the immune system?",
  "Index funds vs picking stocks",
  "What if interest rates go up 2%?",
  "How did the internet get started?",
];

export function App() {
  const loop = useLoop();
  const turns = loop.state.turns;
  return (
    <>
      <Header />
      <main>
        <div className="thread">
          {!turns.length && !loop.busy && <Hello />}
          {turns.map((t, i) => (
            <div key={t.id} className="turn-wrap">
              <div className="ask">{t.ask}</div>
              <Answer slot={t} path={`/turns/${i}`} last={i === turns.length - 1} />
            </div>
          ))}
          {loop.error && <p className="err">{loop.error}</p>}
        </div>
      </main>
      <Composer />
      <ExplainSelection />
    </>
  );
}

function Header() {
  const loop = useLoop();
  const [list, setList] = useState<{ id: string; title: string }[] | null>(null);
  useEffect(() => {
    if (!list) return;
    const close = (e: MouseEvent) => !(e.target as Element).closest(".history, #historyBtn") && setList(null);
    document.addEventListener("click", close);
    return () => document.removeEventListener("click", close);
  }, [list]);
  return (
    <header>
      <h1>interactloop</h1>
      <span className="chip">{loop.llm ?? "no LLM"}</span>
      <button
        id="historyBtn"
        className="hbtn"
        aria-expanded={!!list}
        onClick={async () => setList(list ? null : await (await fetch("/api/threads")).json())}
      >
        History
      </button>
      <button className="hbtn" disabled={loop.busy} onClick={() => (setList(null), loop.newThread())}>
        New
      </button>
      {list && (
        <div className="history">
          {!list.length && <div className="none">Nothing yet.</div>}
          {list.map((t) => (
            <button
              key={t.id}
              className={t.id === loop.threadId ? "on" : ""}
              onClick={() => (setList(null), loop.openThread(t.id))}
            >
              {t.title}
            </button>
          ))}
        </div>
      )}
    </header>
  );
}

function Hello() {
  const loop = useLoop();
  return (
    <div className="hello">
      <h2>Ask anything.</h2>
      <p>
        You'll get a short answer and something to explore: steps to tap through, a comparison, a chart, or sliders to
        play with. Tap anything to open it and ask about it. Select any words to ask what they mean.
      </p>
      {loop.canAnswer ? (
        <div className="chips">
          {EXAMPLES.map((q) => (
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
          disabled={loop.busy || !loop.canAnswer}
          placeholder={!loop.canAnswer ? "No LLM configured" : loop.state.turns.length ? "Ask a follow-up…" : "Ask anything…"}
          onChange={(e) => (setText(e.target.value), autosize())}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
              e.preventDefault();
              submit();
            }
          }}
        />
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
