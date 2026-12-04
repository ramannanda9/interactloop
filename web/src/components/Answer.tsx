import { useEffect, useMemo, useRef, useState } from "react";
import { changedLines } from "../lib/diff";
import { get } from "../lib/paths";
import { useLoop } from "../loop";
import type { Answer as AnswerT, Approval } from "../types";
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
          {slot.status && !slot.approval && (
            <p className="searching" role="status">
              {slot.status}
            </p>
          )}
          {slot.approval && <AskToRun key={slot.approval.id} req={slot.approval} />}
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

/** The files agent wants to run a command: nothing runs until you say so. */
function AskToRun({ req }: { req: Approval }) {
  const [instead, setInstead] = useState("");
  const [sent, setSent] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const answer = (decision: "once" | "session" | "no" | "instead", text = "") => {
    setSent(true);
    fetch(`/api/approvals/${encodeURIComponent(req.id)}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ decision, text }),
    })
      .then((r) => {
        if (!r.ok) throw new Error(r.status === 404 ? "Too late: it already moved on." : `Failed: ${r.status}`);
      })
      .catch((e) => (setError(String(e.message ?? e)), setSent(false)));
  };
  return (
    <div className="asktorun" role="alertdialog" aria-label="Allow this command?">
      <p className="asktorun-head">Run this in {req.folder}?</p>
      <pre className="asktorun-cmd">{req.cmd}</pre>
      <div className="asktorun-buttons">
        <button className="chipbtn primary" disabled={sent} onClick={() => answer("once")}>
          Run once
        </button>
        {req.word && (
          <button
            className="chipbtn"
            disabled={sent}
            title={`Every command starting with “${req.word}” runs without asking until the server restarts.`}
            onClick={() => answer("session")}
          >
            Allow “{req.word}” this session
          </button>
        )}
        <button className="chipbtn" disabled={sent} onClick={() => answer("no")}>
          Don’t run
        </button>
      </div>
      <form
        className="asktorun-instead"
        onSubmit={(e) => {
          e.preventDefault();
          if (instead.trim()) answer("instead", instead.trim());
        }}
      >
        <input
          value={instead}
          disabled={sent}
          placeholder="Or tell it what to do instead…"
          onChange={(e) => setInstead(e.target.value)}
        />
      </form>
      {error && <p className="asktorun-error">{error}</p>}
    </div>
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

/** Where an answer came from: the files and pages its text cited, in citation order. */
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
          <li key={s.n ?? s.url}>
            <a href={s.url || undefined} target="_blank" rel="noopener noreferrer" title={s.url ? undefined : "Output of a command run in your folder"}>
              {s.n && <span className="n">{s.n}</span>}
              {!s.url || s.url.startsWith("/api/file") ? (
                <span className="host file">{s.title}</span>
              ) : (
                <>
                  <span className="host">{host(s.url)}</span>
                  {s.title && s.title !== s.url && <span className="title">{s.title}</span>}
                </>
              )}
            </a>
          </li>
        ))}
      </ol>
    </div>
  );
}
