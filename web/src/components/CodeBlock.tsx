import { useEffect, useState } from "react";
import { codeLines, highlight, type Piece } from "../lib/highlight";

/** `changed`: line numbers to mark (a fix to earlier code). Shown plain at once; colored
 * when the language's grammar has loaded (see lib/highlight). */
export function CodeBlock({ code, lang, changed }: { code: string; lang?: string; changed?: Set<number> }) {
  const [label, setLabel] = useState("Copy");
  // Colors are kept with the code they were made for, so a stale result never shows.
  const [colored, setColored] = useState<{ code: string; lines: Piece[][] } | null>(null);
  useEffect(() => {
    let live = true;
    highlight(code, lang).then((lines) => {
      if (live) setColored(lines ? { code, lines } : null);
    });
    return () => {
      live = false;
    };
  }, [code, lang]);

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(code);
      setLabel("Copied");
    } catch {
      setLabel("Select to copy");
    }
    setTimeout(() => setLabel("Copy"), 1500);
  };
  const lines = codeLines(code, colored?.code === code ? colored.lines : null);
  // Each line is a block (no "\n" inside, or copied text gets blank lines between). A
  // final newline ends the last line; it doesn't start another, as in a plain <pre>.
  if (lines.length > 1 && code.endsWith("\n")) lines.pop();
  return (
    <div className="code">
      <pre>
        <code>
          {lines.map((pieces, i) => (
            <span key={i} className={changed?.has(i) ? "line changed" : "line"}>
              {pieces.map((p, j) =>
                p.style ? (
                  <span key={j} className="tok" style={p.style}>
                    {p.text}
                  </span>
                ) : (
                  p.text
                ),
              )}
            </span>
          ))}
        </code>
      </pre>
      {lang && <span className="lang">{lang}</span>}
      <button type="button" className="copy" onClick={copy}>
        {label}
      </button>
    </div>
  );
}
