import { describe, expect, it } from "vitest";
import { MAX_HIGHLIGHT, codeLines, grammarFor, highlight } from "./highlight";

const text = (lines: { text: string }[][]) => lines.map((l) => l.map((p) => p.text).join(""));

describe("grammarFor", () => {
  it("knows names and common aliases, in any case", () => {
    expect(grammarFor("python")).toBe("python");
    expect(grammarFor(" PY ")).toBe("python");
    expect(grammarFor("bash")).toBe("shellscript");
    expect(grammarFor("c++")).toBe("cpp");
    expect(grammarFor("yml")).toBe("yaml");
  });
  it("has none for unknown or missing languages", () => {
    expect(grammarFor("brainfuck")).toBeNull();
    expect(grammarFor("")).toBeNull();
    expect(grammarFor(undefined)).toBeNull();
    expect(grammarFor("constructor")).toBeNull(); // not an inherited object key
  });
});

describe("highlight", () => {
  it("colors code for both themes, one entry per line, text unchanged", async () => {
    const code = 'def f(x):\n    """doc\n    more"""\n    return x + 1\n';
    const lines = await highlight(code, "py");
    expect(lines).not.toBeNull();
    expect(text(lines!)).toEqual(code.split("\n"));
    const styles = lines!.flat().flatMap((p) => (p.style ? [p.style] : []));
    expect(styles.length).toBeGreaterThan(2);
    expect(styles.every((s) => "--shiki-light" in s && "--shiki-dark" in s)).toBe(true);
    expect(new Set(styles.map((s) => s["--shiki-light"])).size).toBeGreaterThan(1);
  });
  it("leaves unknown languages and very long code plain", async () => {
    expect(await highlight("x = 1", "brainfuck")).toBeNull();
    expect(await highlight("x = 1", undefined)).toBeNull();
    expect(await highlight("x".repeat(MAX_HIGHLIGHT + 1), "python")).toBeNull();
  });
});

describe("codeLines", () => {
  it("splits plain code so line numbers match the highlighted lines", () => {
    expect(codeLines("a\n\nb", null)).toEqual([[{ text: "a" }], [{ text: "" }], [{ text: "b" }]]);
  });
  it("uses colors only when they line up with the code", () => {
    const colored = [[{ text: "a", style: { "--shiki-light": "#000" } }]];
    expect(codeLines("a", colored)).toBe(colored);
    expect(codeLines("a\nb", colored)).toEqual([[{ text: "a" }], [{ text: "b" }]]);
  });
});
