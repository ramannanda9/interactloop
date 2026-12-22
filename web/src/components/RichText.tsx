import { createContext, useContext, useEffect, useState } from "react";
import { splitEmphasis } from "../lib/emphasis";
import { splitMath } from "../lib/math";
import { useLoop } from "../loop";
import type { Source } from "../types";

/** The numbered sources of the answer being shown: [n] in its text links to source n. */
export const Cites = createContext<Map<number, Source> | null>(null);

type Katex = typeof import("katex");
let katexLoad: Promise<Katex> | null = null;

/** KaTeX loads the first time any text has math; until then the LaTeX shows as typed. */
function useKatex(needed: boolean): Katex | null {
  const [k, setK] = useState<Katex | null>(null);
  useEffect(() => {
    if (!needed || k) return;
    let live = true;
    (katexLoad ??= import("katex").then((m) => (m.default ?? m) as Katex)).then((mod) => live && setK(() => mod));
    return () => {
      live = false;
    };
  }, [needed, k]);
  return k;
}

/** Text with **bold**, *italic*, `inline code` and \( math \) / \[ math \] (rendered as
 * native MathML). `marks`: words to highlight in the text (not inside math or code). */
export function RichText({ text, marks = null }: { text: string; marks?: RegExp | null }) {
  const runs = splitEmphasis(text);
  if (runs.length === 1 && "text" in runs[0]) return <Run text={text} marks={marks} />;
  return (
    <>
      {runs.map((r, i) =>
        "strong" in r ? (
          <strong key={i}>
            <RichText text={r.strong} marks={marks} />
          </strong>
        ) : "em" in r ? (
          <em key={i}>
            <RichText text={r.em} marks={marks} />
          </em>
        ) : (
          <Run key={i} text={r.text} marks={marks} />
        ),
      )}
    </>
  );
}

/** Text of one weight: code, math, citations and marks. */
function Run({ text, marks }: { text: string; marks: RegExp | null }) {
  const cites = useContext(Cites);
  const pieces = splitMath(text);
  const katex = useKatex(pieces.some((p) => "tex" in p));
  const withInlineCode = (t: string) => inlineCode(t, cites, marks);
  if (pieces.length === 1 && "text" in pieces[0]) return <>{withInlineCode(text)}</>;
  return (
    <>
      {pieces.map((p, i) =>
        "text" in p ? (
          <span key={i}>{withInlineCode(p.text)}</span>
        ) : katex ? (
          <span
            key={i}
            className={p.display ? "math display" : "math"}
            dangerouslySetInnerHTML={{
              __html: katex.renderToString(p.tex, { output: "mathml", throwOnError: false, displayMode: p.display }),
            }}
          />
        ) : (
          <span key={i} className="math pending">
            {p.tex}
          </span>
        ),
      )}
    </>
  );
}

/** `name` renders as code; an unclosed backtick (mid-stream) stays as typed. */
function inlineCode(text: string, cites: Map<number, Source> | null, marks: RegExp | null = null) {
  const parts = text.split(/`([^`\n]+)`/);
  if (parts.length === 1) return marked(withCites(text, cites), marks);
  return parts.map((p, i) => {
    if (i % 2) return <code key={i}>{p}</code>;
    const run = marked(withCites(p, cites), marks);
    return typeof run === "string" ? run : <span key={i}>{run}</span>;
  });
}

/** The matches of `marks` in plain text, as <mark>; anything else as it is. */
function marked<T>(run: string | T, marks: RegExp | null): string | T | React.ReactNode[] {
  if (!marks || typeof run !== "string") return run;
  const out: React.ReactNode[] = [];
  let last = 0;
  for (const m of run.matchAll(marks)) {
    out.push(run.slice(last, m.index), <mark key={m.index}>{m[0]}</mark>);
    last = m.index! + m[0].length;
  }
  if (!out.length) return run;
  out.push(run.slice(last));
  return out;
}

/** [n] → a small link to source n, when the answer has that source. Otherwise left as typed. */
function withCites(text: string, cites: Map<number, Source> | null) {
  if (!cites?.size) return text;
  const parts = text.split(/\[(\d{1,2})\]/);
  if (parts.length === 1) return text;
  return parts.map((p, i) => {
    if (i % 2 === 0) return p;
    const src = cites.get(Number(p));
    if (!src) return `[${p}]`;
    if (src.place) return <PlaceCite key={i} n={p} src={src} />;
    return (
      <a key={i} className="cite" href={src.url || undefined} target={src.url.startsWith("#") ? undefined : "_blank"} rel="noopener noreferrer" title={src.title}>
        {p}
      </a>
    );
  });
}

/** [n] for an earlier conversation: opens it at the spot, in the app. */
function PlaceCite({ n, src }: { n: string; src: Source }) {
  const loop = useLoop();
  return (
    <a
      className="cite"
      href="#"
      title={`${src.title} (an earlier conversation)`}
      onClick={(e) => (e.preventDefault(), loop.goTo({ ...src.place!, last: 0 }))}
    >
      {n}
    </a>
  );
}
