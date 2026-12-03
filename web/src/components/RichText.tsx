import { useEffect, useState } from "react";
import { splitMath } from "../lib/math";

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

/** Plain text with `inline code` and \( math \) / \[ math \] (rendered as native MathML). */
export function RichText({ text }: { text: string }) {
  const pieces = splitMath(text);
  const katex = useKatex(pieces.some((p) => "tex" in p));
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
function withInlineCode(text: string) {
  const parts = text.split(/`([^`\n]+)`/);
  return parts.length === 1 ? text : parts.map((p, i) => (i % 2 ? <code key={i}>{p}</code> : p));
}
