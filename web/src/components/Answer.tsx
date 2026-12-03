import { useEffect, useMemo, useRef } from "react";
import { changedLines } from "../lib/diff";
import { get } from "../lib/paths";
import { useLoop } from "../loop";
import type { Answer as AnswerT } from "../types";
import { CodeBlock } from "./CodeBlock";
import { Cites, RichText } from "./RichText";
import { View } from "./View";

/**
 * Text, then a view and/or code when the answer has them, then follow-ups. `path` is the slot: /turns/i, or …/more/k under an item.
 * `itemPath` is set for answers about an item; their follow-ups stay with that item.
 */
export function Answer({
  slot,
  path,
  last,
  itemPath,
}: {
  slot: AnswerT;
  path: string;
  last: boolean;
  itemPath?: string;
}) {
  const loop = useLoop();
  const sayRef = useRef<HTMLParagraphElement>(null);
  const streaming = loop.streaming?.path === path ? loop.streaming.text : null;
  const say = slot.pending ? (streaming ?? slot.say) : slot.say;

  // A new answer scrolls into view once, when it starts; never while you read.
  useEffect(() => {
    if (!slot.pending || !sayRef.current) return;
    const el = sayRef.current, main = el.closest("main");
    const r = el.getBoundingClientRect(), mr = main?.getBoundingClientRect();
    if (mr && (r.top < mr.top || r.bottom > mr.bottom - 40)) {
      el.scrollIntoView({ block: itemPath ? "nearest" : "start", behavior: "smooth" });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [slot.pending]);

  const cites = useMemo(
    () => new Map((slot.sources ?? []).filter((s) => s.n).map((s) => [s.n!, s])),
    [slot.sources],
  );
  return (
    <Cites.Provider value={cites}>
    <div className="turn">
      <p
        ref={sayRef}
        className={`say${itemPath ? " small" : say.length > 320 ? " long" : ""}${slot.pending ? " caret" : ""}`}
        data-path={path}
      >
        {paragraphs(say)}
      </p>
      {slot.pending ? (
        <>
          {slot.status && (
            <p className="searching" role="status">
              {slot.status}
            </p>
          )}
          <div className="skeleton" />
        </>
      ) : (
        <>
          {slot.code && <Code slot={slot} />}
          {slot.view && <View view={slot.view} path={`${path}/view`} />}
          {!!slot.sources?.length && <Sources slot={slot} />}
          {last && !!slot.followups?.length && (
            <div className="followups">
              {slot.followups.map((q) => (
                <button
                  key={q}
                  className="chipbtn"
                  disabled={loop.busy || !loop.canAnswer}
                  onClick={() => (itemPath ? loop.askAbout(itemPath, q) : loop.ask(q))}
                >
                  {q}
                </button>
              ))}
            </div>
          )}
        </>
      )}
    </div>
    </Cites.Provider>
  );
}

/** An answer's own code. A fix to earlier code names what it fixes and marks changed lines. */
function Code({ slot }: { slot: AnswerT }) {
  const { state } = useLoop();
  const original = slot.fixes ? (get(state, slot.fixes) as { code?: string; label?: string; ask?: string }) : undefined;
  const changed = useMemo(
    () => (original?.code ? changedLines(original.code, slot.code!) : undefined),
    [original?.code, slot.code],
  );
  const name = original?.label ?? original?.ask;
  return (
    <div className="answer-code">
      {original?.code && (
        <p className="fixnote">
          Fixed{name ? ` “${name}”` : ""}
          {changed?.size ? ` · ${changed.size} line${changed.size === 1 ? "" : "s"} changed` : ""}
        </p>
      )}
      <CodeBlock code={slot.code!} lang={slot.lang} changed={changed} />
    </div>
  );
}

/** Blank-line separated paragraphs; a single paragraph stays one plain text run. */
function paragraphs(text: string) {
  const paras = text.split(/\n\s*\n/);
  if (paras.length === 1) return <RichText text={text} />;
  return paras.map((p, i) => (
    <span key={i} className="para">
      <RichText text={p} />
    </span>
  ));
}

/** Where a web-searched answer came from: the sources its text cited, in citation order. */
function Sources({ slot }: { slot: AnswerT }) {
  const host = (url: string) => {
    try {
      return new URL(url).hostname.replace(/^www\./, "");
    } catch {
      return url;
    }
  };
  return (
    <div className="sources">
      <p className="sources-head" title={slot.searches?.length ? `Searched: ${slot.searches.join(" · ")}` : undefined}>
        Sources
      </p>
      <ol>
        {slot.sources!.map((s) => (
          <li key={s.url}>
            <a href={s.url} target="_blank" rel="noopener noreferrer">
              {s.n && <span className="n">{s.n}</span>}
              <span className="host">{host(s.url)}</span>
              {s.title && s.title !== s.url && <span className="title">{s.title}</span>}
            </a>
          </li>
        ))}
      </ol>
    </div>
  );
}
