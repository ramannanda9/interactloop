// Answers' text, parsed: paragraphs, lists, bold, italic, `code`, math and [n] citations.
// markdown-it does the parsing. Everything else Markdown has (headings, images, links,
// tables, HTML) is off, and stays as typed: views show those better, or answers never
// should. Math and citations are ours, as rules inside the parser, so all of them nest.

import MarkdownIt from "markdown-it";

export type Inline =
  | { t: "text"; text: string }
  | { t: "code"; text: string }
  | { t: "math"; tex: string; display: boolean }
  | { t: "cite"; n: number }
  | { t: "break" }
  | { t: "strong"; kids: Inline[] }
  | { t: "em"; kids: Inline[] };

/** `para`: set on the first block or list item of each blank-line separated paragraph, its
 * number: where a link to "<answer>#p<n>" goes, counted as explored.py does. */
export type Block =
  | { t: "p"; kids: Inline[]; para?: number }
  | { t: "ul" | "ol"; start: number; items: { kids: Block[]; para?: number }[] };

const md = new MarkdownIt("zero").enable(["list", "emphasis", "backticks", "newline"]);

// Stars inside a word are arithmetic or code (x**2, a*b*c) far more often than emphasis,
// and underscores are names (__init__), so only stars around whole words count.
const State = md.inline.State;
md.inline.State = class extends State {
  scanDelims(start: number) {
    const run = super.scanDelims(start, false);
    return this.src[start] === "_" ? { ...run, can_open: false, can_close: false } : run;
  }
};

const MATH = { "\\(": "\\)", "\\[": "\\]" } as const;

// \( … \) and \[ … \]. Dollars are never math: they're prices.
md.inline.ruler.push("math", (state, silent) => {
  const open = state.src.slice(state.pos, state.pos + 2) as keyof typeof MATH;
  if (!Object.hasOwn(MATH, open)) return false;
  const end = state.src.indexOf(MATH[open], state.pos + 2);
  const tex = end < 0 ? "" : state.src.slice(state.pos + 2, end).trim();
  if (!tex) return false; // not closed (yet, while it streams)
  if (!silent) Object.assign(state.push("math", "", 0), { content: tex, meta: { display: open === "\\[" } });
  state.pos = end + 2;
  return true;
});

md.inline.ruler.push("cite", (state, silent) => {
  const m = state.src[state.pos] === "[" && /^\[(\d{1,2})\]/.exec(state.src.slice(state.pos, state.pos + 4));
  if (!m) return false;
  if (!silent) state.push("cite", "", 0).meta = { n: Number(m[1]) };
  state.pos += m[0].length;
  return true;
});

// A formula over several lines is one block, so a line of it that starts with "-" or "+"
// isn't taken for a list.
md.block.ruler.before(
  "list",
  "math_lines",
  (state, start, end, silent) => {
    const line = (n: number) => state.src.slice(state.bMarks[n] + state.tShift[n], state.eMarks[n]);
    const at = line(start).lastIndexOf("\\[");
    if (at < 0 || line(start).includes("\\]", at)) return false;
    let last = start + 1;
    while (last < end && !line(last).includes("\\]")) last++;
    if (last >= end) return false;
    if (silent) return true;
    state.line = last + 1;
    state.push("paragraph_open", "p", 1).map = [start, state.line];
    const inline = state.push("inline", "", 0);
    inline.content = state.getLines(start, state.line, state.blkIndent, false).trim();
    inline.children = [];
    state.push("paragraph_close", "p", -1);
    return true;
  },
  { alt: ["paragraph"] },
);

type Token = ReturnType<typeof md.parse>[number];

/** Text on one line: an item's detail, a caption, an excerpt. */
export const parseInline = (text: string): Inline[] => inline(md.parseInline(text, {})[0]?.children ?? []);

export function parseBlocks(text: string): Block[] {
  const paraAt: number[] = []; // line → the paragraph it's in
  let para = 0;
  let blank = false;
  text.split("\n").forEach((line, i) => {
    if (!line.trim()) blank = i > 0;
    else if (blank) (para++, (blank = false));
    paraAt.push(para);
  });
  const used = new Set<number>();
  const place = (tok: Token) => {
    const n = paraAt[tok.map?.[0] ?? 0];
    return used.has(n) ? {} : (used.add(n), { para: n });
  };
  const toks = md.parse(text, {});
  let i = 0;
  const blocks = (until?: string): Block[] => {
    const out: Block[] = [];
    for (; i < toks.length && toks[i].type !== until; i++) {
      const tok = toks[i];
      if (tok.type === "paragraph_open") {
        out.push({ t: "p", ...place(tok), kids: inline(toks[++i].children ?? []) });
        i++; // its close
      } else if (tok.type === "bullet_list_open" || tok.type === "ordered_list_open") {
        const close = tok.type.replace("open", "close");
        const items = [];
        for (i++; toks[i].type !== close; i++) {
          const at = place(toks[i++]); // list_item_open
          items.push({ ...at, kids: blocks("list_item_close") });
        }
        out.push({ t: tok.tag as "ul" | "ol", start: Number(tok.attrGet("start") ?? 1), items });
      }
    }
    return out;
  };
  return blocks();
}

function inline(toks: Token[]): Inline[] {
  const out: Inline[] = [];
  const open: Inline[][] = [out];
  for (const tok of toks) {
    const here = open[open.length - 1];
    if (tok.type === "strong_open" || tok.type === "em_open") {
      const kids: Inline[] = [];
      here.push({ t: tok.type === "em_open" ? "em" : "strong", kids });
      open.push(kids);
    } else if (tok.type === "strong_close" || tok.type === "em_close") open.pop();
    else if (tok.type === "code_inline") here.push({ t: "code", text: tok.content });
    else if (tok.type === "math") here.push({ t: "math", tex: tok.content, display: tok.meta?.display === true });
    else if (tok.type === "cite") here.push({ t: "cite", n: Number(tok.meta?.n) });
    else if (tok.type === "hardbreak") here.push({ t: "break" });
    else {
      const text = tok.type === "softbreak" ? " " : tok.content;
      const prev = here[here.length - 1];
      if (prev?.t === "text") prev.text += text;
      else if (text) here.push({ t: "text", text });
    }
  }
  return out;
}
