import { useState } from "react";

/** `changed`: line numbers to mark (a fix to earlier code). */
export function CodeBlock({ code, lang, changed }: { code: string; lang?: string; changed?: Set<number> }) {
  const [label, setLabel] = useState("Copy");
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(code);
      setLabel("Copied");
    } catch {
      setLabel("Select to copy");
    }
    setTimeout(() => setLabel("Copy"), 1500);
  };
  return (
    <div className="code">
      <pre>
        <code>
          {changed?.size
            ? code.split("\n").map((line, i) => (
                <span key={i} className={changed.has(i) ? "line changed" : "line"}>
                  {line}
                  {"\n"}
                </span>
              ))
            : code}
        </code>
      </pre>
      {lang && <span className="lang">{lang}</span>}
      <button type="button" className="copy" onClick={copy}>
        {label}
      </button>
    </div>
  );
}
