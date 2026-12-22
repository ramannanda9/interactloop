import { describe, expect, it } from "vitest";
import { parseBlocks, parseInline, type Block } from "./markdown";

const text = (t: string) => ({ t: "text", text: t });
const p = (t: string, para?: number) => ({ t: "p", ...(para !== undefined && { para }), kids: [text(t)] });

describe("parseInline", () => {
  it("nests bold, italic, code, math and citations", () => {
    expect(parseInline("**Runs `m` at \\(x^2\\) [1]:** see *House v. NCAA* [12].")).toEqual([
      {
        t: "strong",
        kids: [
          text("Runs "),
          { t: "code", text: "m" },
          text(" at "),
          { t: "math", tex: "x^2", display: false },
          text(" "),
          { t: "cite", n: 1 },
          text(":"),
        ],
      },
      text(" see "),
      { t: "em", kids: [text("House v. NCAA")] },
      text(" "),
      { t: "cite", n: 12 },
      text("."),
    ]);
    expect(parseInline("***both***")).toEqual([{ t: "em", kids: [{ t: "strong", kids: [text("both")] }] }]);
  });

  it.each([
    "2 * 3 * 4",
    "x**2 + y**2",
    "a*b*c",
    "*.py and *.ts",
    "f(*args, **kwargs)",
    "snake_case_name and __init__.py",
    "**not closed yet",
    "costs $5 and \\( unclosed",
    "a [link](https://x.example), ![img](y) and <b>html</b>",
    "[2026] and [x]",
  ])("leaves %s as typed", (t) => {
    expect(parseInline(t)).toEqual([text(t)]);
  });

  it("leaves stars alone in code and math", () => {
    expect(parseInline("`a ** b ** c` \\[ a *b* c \\]")).toEqual([
      { t: "code", text: "a ** b ** c" },
      text(" "),
      { t: "math", tex: "a *b* c", display: true },
    ]);
  });
});

describe("parseBlocks", () => {
  it("reads lists right after a line, nested and numbered", () => {
    expect(parseBlocks("Two things:\n- one\n- two\n  1. deep\n\nEnd.")).toEqual([
      p("Two things:", 0),
      {
        t: "ul",
        start: 1,
        items: [
          { kids: [p("one")] },
          { kids: [p("two"), { t: "ol", start: 1, items: [{ kids: [p("deep")] }] }] },
        ],
      },
      p("End.", 1),
    ]);
  });

  it("numbers paragraphs by blank lines, as the server does, items of a loose list too", () => {
    const say = "Intro.\n\n- a\n\n- b\n  more b\n\n\nEnd.";
    const seen: number[] = [];
    const walk = (bs: Block[]) => {
      for (const b of bs) {
        if (b.t === "p") b.para !== undefined && seen.push(b.para);
        else for (const it of b.items) (it.para !== undefined && seen.push(it.para), walk(it.kids));
      }
    };
    walk(parseBlocks(say));
    expect(seen).toEqual(say.split(/\n\s*\n/).map((_, i) => i));
  });

  it("keeps a formula over several lines whole", () => {
    expect(parseBlocks("So:\n\\[ x = a\n- b\n+ c \\]\nDone.")).toEqual([
      p("So:", 0),
      { t: "p", kids: [{ t: "math", tex: "x = a\n- b\n+ c", display: true }] },
      p("Done."),
    ]);
  });

  it("leaves headings, rules and an empty text alone", () => {
    expect(parseBlocks("# Not a heading\n\n---")).toEqual([p("# Not a heading", 0), p("---", 1)]);
    expect(parseBlocks("")).toEqual([]);
  });
});
