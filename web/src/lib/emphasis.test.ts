import { describe, expect, it } from "vitest";
import { splitEmphasis } from "./emphasis";

describe("splitEmphasis", () => {
  it("finds bold and italic, with code, math and citations inside", () => {
    expect(splitEmphasis("**Long runs:** use *House v. NCAA* [2].")).toEqual([
      { strong: "Long runs:" },
      { text: " use " },
      { em: "House v. NCAA" },
      { text: " [2]." },
    ]);
    expect(splitEmphasis("**`m` is \\(x^2\\) [1]**")).toEqual([{ strong: "`m` is \\(x^2\\) [1]" }]);
    expect(splitEmphasis("**a *b* c**")).toEqual([{ strong: "a *b* c" }]);
  });

  it.each([
    "2 * 3 * 4",
    "x**2 + y**2",
    "a*b*c",
    "*.py and *.ts",
    "f(*args, **kwargs)",
    "`a ** b ** c` and `*p = *q`",
    "\\(a *b* c\\)",
    "**not closed yet",
    "",
  ])("leaves %s as typed", (text) => {
    expect(splitEmphasis(text)).toEqual([{ text }]);
  });
});
