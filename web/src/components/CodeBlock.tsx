import { useState } from "react";

export function CodeBlock({ code, lang }: { code: string; lang?: string }) {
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
        <code>{code}</code>
      </pre>
      {lang && <span className="lang">{lang}</span>}
      <button type="button" className="copy" onClick={copy}>
        {label}
      </button>
    </div>
  );
}
