import { useEffect, useMemo, useRef } from "react";
import { changedLines } from "../lib/diff";
import { get } from "../lib/paths";
import { useLoop } from "../loop";
import type { Answer as AnswerT, CommandOutput } from "../types";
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

  // A command's output has no page of its own: its citation jumps to the block above.
  const outputAnchor = `#out-${slot.id}`;
  const cites = useMemo(
    () =>
      new Map(
        (slot.sources ?? [])
          .filter((s) => s.n)
          .map((s) => [s.n!, s.url || !slot.output ? s : { ...s, url: outputAnchor }]),
      ),
    [slot.sources, slot.output, outputAnchor],
  );
  return (
    <Cites.Provider value={cites}>
    <div className="turn">
      {slot.output && <Output id={`out-${slot.id}`} out={slot.output} />}
      <p
        ref={sayRef}
        className={`say${itemPath ? " small" : say.length > 320 ? " long" : ""}${slot.pending ? " caret" : ""}`}
        data-path={path}
      >
        {paragraphs(say, path)}
      </p>
      {slot.pending ? (
        <>
          {slot.status && !slot.output && (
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
          {!!slot.sources?.length && <Sources slot={slot} outputAnchor={outputAnchor} />}
          {!!slot.builds_on?.length && <BuildsOn places={slot.builds_on} />}
          {!!slot.commands?.length && (
            <div className="commands">
              {slot.commands.map((c) => (
                <button
                  key={c}
                  className="chipbtn cmd"
                  title="Put it in the input box: press Enter to run it in your folder"
                  disabled={loop.busy || !loop.canAnswer}
                  onClick={() => loop.prefill(`! ${c}`)}
                >
                  $ {c}
                </button>
              ))}
            </div>
          )}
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

/** What a "!" command printed, as a terminal would show it. Long output scrolls. */
function Output({ id, out }: { id: string; out: CommandOutput }) {
  const failed = out.exit !== 0;
  return (
    <figure className={`term${failed ? " failed" : ""}`} id={id}>
      <figcaption>
        <code>$ {out.cmd}</code>
        {out.exit === null ? (
          <span className="exit">stopped: took too long</span>
        ) : (
          failed && <span className="exit">exit {out.exit}</span>
        )}
      </figcaption>
      <pre>{out.text || "(no output)"}</pre>
      {out.cut && <p className="cut">Output cut short; the start is shown.</p>}
    </figure>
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

/** Blank-line separated paragraphs; a single paragraph stays one plain text run. Each
 * paragraph is a place a link can go to ("<answer path>#p<n>", as explored.py splits). */
function paragraphs(text: string, path: string) {
  const paras = text.split(/\n\s*\n/);
  if (paras.length === 1) return <RichText text={text} />;
  return paras.map((p, i) => (
    <span key={i} className="para" data-path={`${path}#p${i}`}>
      <RichText text={p} />
    </span>
  ));
}

/** Ideas from earlier conversations this answer built on: each opens where it came up. */
function BuildsOn({ places }: { places: NonNullable<AnswerT["builds_on"]> }) {
  const loop = useLoop();
  return (
    <div className="builds-on">
      <span className="builds-head">Builds on</span>
      {places.map((p) => {
        const gone = !!p.id && loop.forgotten.has(p.id);
        return (
          <span key={`${p.thread}${p.path}${p.concept}`} className={`idea-chip${gone ? " gone" : ""}`}>
            <button
              className="idea-open"
              disabled={loop.busy}
              title={`Open “${p.title}” where ${p.concept} came up${gone ? " (forgotten: later answers won't build on it)" : ""}`}
              onClick={() => loop.goTo(p)}
            >
              {p.concept}
              <span className="where">
                {" · "}
                {p.title} · {day(p.last)}
              </span>
            </button>
            {p.id && !gone && loop.memory && (
              <button
                className="idea-trail"
                aria-label={`Where “${p.concept}” came up over time`}
                title="Where it came up over time"
                onClick={() => loop.showExplore({ kind: "trail", id: p.id!, concept: p.concept })}
              >
                ⋯
              </button>
            )}
            {p.id && !gone && (
              <button
                className="idea-forget"
                aria-label={`Forget “${p.concept}”`}
                title="Forget: later answers won't build on it"
                disabled={loop.busy}
                onClick={() => loop.forget(p.id!)}
              >
                ×
              </button>
            )}
          </span>
        );
      })}
    </div>
  );
}

/** "7 Dec", or "7 Dec 2025" when it isn't this year. */
export function day(unix: number) {
  const d = new Date(unix * 1000);
  const year = d.getFullYear() === new Date().getFullYear() ? undefined : "numeric";
  return d.toLocaleDateString(undefined, { day: "numeric", month: "short", year });
}

/** Where an answer came from: the files and pages its text cited, in citation order. */
function Sources({ slot, outputAnchor }: { slot: AnswerT; outputAnchor: string }) {
  const loop = useLoop();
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
            {s.place ? (
              <a
                href="#"
                className="earlier"
                title="Open this earlier conversation there"
                onClick={(e) => (e.preventDefault(), loop.goTo({ ...s.place!, last: 0 }))}
              >
                {s.n && <span className="n">{s.n}</span>}
                <span className="host file">{s.title}</span>
              </a>
            ) : (
              <a
                href={s.url || (slot.output ? outputAnchor : undefined)}
                target={s.url ? "_blank" : undefined}
                rel="noopener noreferrer"
                title={s.url ? undefined : "What the command printed (above)"}
              >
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
            )}
          </li>
        ))}
      </ol>
    </div>
  );
}
