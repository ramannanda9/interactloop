import { createContext, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import { parseBlocks, parseInline, type Block, type Inline } from "../lib/markdown";
import { useLoop } from "../loop";
import type { Source } from "../types";

/** The numbered sources of the answer being shown: [n] in its text links to source n. */
export const Cites = createContext<Map<number, Source> | null>(null);

type Katex = typeof import("katex");
let katexLoad: Promise<Katex> | null = null;
let katex: Katex | null = null;

/** Text on one line, with bold, italic, `code`, math and [n] citations (lib/markdown.ts).
 * `marks`: words to highlight in the text (not inside math or code). */
export function RichText({ text, marks = null }: { text: string; marks?: RegExp | null }) {
  const kids = useMemo(() => parseInline(text), [text]);
  return <>{spans(kids, marks)}</>;
}

/** An answer's text: paragraphs and lists. A single paragraph stays one plain run. Each
 * paragraph is a place a link can go to ("<answer path>#p<n>"). */
export function Prose({ text, path }: { text: string; path: string }) {
  const blocks = useMemo(() => parseBlocks(text), [text]);
  if (blocks.length === 1 && blocks[0].t === "p") return <>{spans(blocks[0].kids)}</>;
  return <>{blocks.map((b, i) => drawBlock(b, i, path))}</>;
}

function drawBlock(b: Block, key: number, path: string): ReactNode {
  const place = (para?: number) => (para === undefined ? undefined : `${path}#p${para}`);
  if (b.t === "p")
    return (
      <p key={key} className="para" data-path={place(b.para)}>
        {spans(b.kids)}
      </p>
    );
  const items = b.items.map((it, i) => (
    <li key={i} data-path={place(it.para)}>
      {it.kids.map((k, n) => (k.t === "p" && n === 0 ? <span key={n}>{spans(k.kids)}</span> : drawBlock(k, n, path)))}
    </li>
  ));
  return b.t === "ul" ? (
    <ul key={key}>{items}</ul>
  ) : (
    <ol key={key} start={b.start}>
      {items}
    </ol>
  );
}

function spans(kids: Inline[], marks: RegExp | null = null): ReactNode[] {
  return kids.map((k, i) => {
    if (k.t === "strong") return <strong key={i}>{spans(k.kids, marks)}</strong>;
    if (k.t === "em") return <em key={i}>{spans(k.kids, marks)}</em>;
    if (k.t === "code") return <code key={i}>{k.text}</code>;
    if (k.t === "math") return <Tex key={i} tex={k.tex} display={k.display} />;
    if (k.t === "cite") return <Cite key={i} n={k.n} />;
    if (k.t === "break") return <br key={i} />;
    return marks ? <span key={i}>{marked(k.text, marks)}</span> : k.text;
  });
}

/** Math as native MathML. KaTeX loads the first time any text has some; until then the
 * LaTeX shows as typed. */
function Tex({ tex, display }: { tex: string; display: boolean }) {
  const [k, setK] = useState<Katex | null>(() => katex);
  useEffect(() => {
    if (k) return;
    let live = true;
    katexLoad ??= import("katex").then((m) => (katex = (m.default ?? m) as Katex));
    katexLoad.then((mod) => live && setK(() => mod));
    return () => {
      live = false;
    };
  }, [k]);
  if (!k) return <span className="math pending">{tex}</span>;
  const html = k.renderToString(tex, { output: "mathml", throwOnError: false, displayMode: display });
  return <span className={display ? "math display" : "math"} dangerouslySetInnerHTML={{ __html: html }} />;
}

/** The matches of `marks` in plain text, as <mark>. */
function marked(text: string, marks: RegExp): ReactNode[] {
  const out: ReactNode[] = [];
  let last = 0;
  for (const m of text.matchAll(marks)) {
    out.push(text.slice(last, m.index), <mark key={m.index}>{m[0]}</mark>);
    last = m.index + m[0].length;
  }
  out.push(text.slice(last));
  return out;
}

/** [n] → a small link to source n, when the answer has that source. Otherwise as typed. */
function Cite({ n }: { n: number }) {
  const src = useContext(Cites)?.get(n);
  if (!src) return <>[{n}]</>;
  if (src.place) return <PlaceCite n={n} src={src} />;
  return (
    <a
      className="cite"
      href={src.url || undefined}
      target={src.url.startsWith("#") ? undefined : "_blank"}
      rel="noopener noreferrer"
      title={src.title}
    >
      {n}
    </a>
  );
}

/** [n] for an earlier conversation: opens it at the spot, in the app. */
function PlaceCite({ n, src }: { n: number; src: Source }) {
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
