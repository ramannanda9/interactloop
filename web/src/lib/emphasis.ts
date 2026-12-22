// Bold and italic in answers' text: **bold** and *italic*, as models write them.

export type Run = { text: string } | { strong: string } | { em: string };

// Code and math are matched first, so stars inside them are left alone. A marker hugs its
// words and never touches a letter outside them: "2 * 3", "x**2", "*.py" and "**kwargs"
// stay as typed, and so does one that isn't closed (yet, while streaming).
const RUNS =
  /`[^`\n]+`|\\\(.+?\\\)|\\\[.+?\\\]|(?<![\w*])\*\*(?=[^\s*])(.+?)(?<=[^\s*])\*\*(?![\w*])|(?<![\w*])\*(?=[^\s*])([^*\n]+?)(?<=\S)\*(?![\w*])/gs;

export function splitEmphasis(text: string): Run[] {
  const out: Run[] = [];
  let last = 0;
  for (const m of text.matchAll(RUNS)) {
    if (m[1] === undefined && m[2] === undefined) continue; // code or math
    if (m.index > last) out.push({ text: text.slice(last, m.index) });
    out.push(m[1] !== undefined ? { strong: m[1] } : { em: m[2] });
    last = m.index + m[0].length;
  }
  if (last < text.length || !out.length) out.push({ text: text.slice(last) });
  return out;
}
