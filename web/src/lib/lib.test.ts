import { describe, expect, it } from "vitest";
import { changedLines } from "./diff";
import { niceTicks, tickFormat, withUnit } from "./format";
import { parseFormula } from "./formula";
import { explored, get, itemsToOpen, turnOf } from "./paths";
import { matchThreads } from "./search";

describe("formula", () => {
  // Expected values computed with interactloop.views.evaluate (Python precedence).
  it.each([
    ["-x**2", { x: 3 }, -9],
    ["2**3**2", {}, 512],
    ["1000*(1+rate/100)**years", { rate: 7, years: 30 }, 7612.255042662042],
    ["max(a,b)-min(a,b)/2", { a: 3, b: 8 }, 6.5],
    ["-(2)**2", {}, -4],
    ["pmt*((1+r/1200)**(n*12)-1)/(r/1200)", { pmt: 500, r: 7, n: 30 }, 609985.4978879724],
    ["sqrt(16)+exp(0)+log(1)+abs(-2)+pow(2,3)+round(2.4)", {}, 17],
    ["1e3 * .5", {}, 500],
  ])("%s", (src, env, want) => {
    expect(parseFormula(src)(env)).toBeCloseTo(want, 9);
  });

  it("rejects trailing junk", () => {
    expect(() => parseFormula("1 + 2 )")).toThrow();
    expect(() => parseFormula("(1 + 2")).toThrow();
  });
});

describe("format", () => {
  it("keeps years plain and compacts big ticks", () => {
    expect(tickFormat([1900, 1950, 2000])(1950)).toBe("1950");
    expect(tickFormat([0, 500000, 1000000])(500000)).toMatch(/500K/i);
  });
  it("puts units where people expect them", () => {
    expect(withUnit(500, "$")).toBe("$500");
    expect(withUnit(7, "%")).toBe("7%");
    expect(withUnit(30, "yrs")).toBe("30 yrs");
  });
  it("covers the range with round ticks", () => {
    const t = niceTicks(-0.4, 1.3);
    expect(t[0]).toBeLessThanOrEqual(-0.4);
    expect(t[t.length - 1]).toBeGreaterThanOrEqual(1.3);
    expect(t).toContain(0);
  });
});

describe("paths", () => {
  const state = {
    turns: [
      {
        view: {
          items: [
            { label: "a", detail: "", more: [{ view: { items: [{ label: "b", detail: "", more: [{}] }] } }] },
            { label: "c", detail: "" },
          ],
        },
      },
    ],
  };
  it("finds explored items at any depth", () => {
    expect(explored(state)).toEqual(["/turns/0/view/items/0", "/turns/0/view/items/0/more/0/view/items/0"]);
  });
  it("resolves pointers and turns", () => {
    expect(get(state, "/turns/0/view/items/1/label")).toBe("c");
    expect(turnOf("/turns/12/view/items/0")).toBe("/turns/12");
  });
});

describe("changedLines", () => {
  it("marks only edited and added lines", () => {
    const before = "q, n = 97, 4\ns = make(q, n)\nprint(s)";
    const after = "q, n, m = 97, 4, 8\ns = make(q, n)\nA = rows(m)\nprint(s)";
    expect([...changedLines(before, after)]).toEqual([0, 2]);
  });
  it("is empty for identical code and ignores trailing spaces", () => {
    expect(changedLines("a\nb", "a  \nb").size).toBe(0);
  });
});

describe("itemsToOpen", () => {
  it("opens every item on the way down to an answer or item", () => {
    expect(itemsToOpen("/turns/0")).toEqual([]);
    expect(itemsToOpen("/turns/0/view/items/2/more/0")).toEqual(["/turns/0/view/items/2"]);
    expect(itemsToOpen("/turns/1/view/items/0/more/1/view/rows/3")).toEqual([
      "/turns/1/view/items/0",
      "/turns/1/view/items/0/more/1/view/rows/3",
    ]);
  });
});

describe("matchThreads", () => {
  const t = (id: string, title: string) => ({ id, title, updated: 0 });
  const threads = [
    t("a", "Mortgage math"),
    t("b", "Saving for a house"),
    t("c", "Vaccines"),
  ];
  const f = (id: string, concept: string, thread: string) => ({
    id,
    concept,
    thread,
    title: "",
    path: "/turns/0",
    last: 0,
  });

  it("lists every conversation when not searching", () => {
    expect(matchThreads(threads, "  ", []).map((m) => m.thread.id)).toEqual([
      "a",
      "b",
      "c",
    ]);
  });

  it("puts title matches first, then conversations found through an idea", () => {
    const found = [
      f("i1", "compound interest", "b"),
      f("i1", "compound interest", "a"),
      f("i2", "amortization", "a"),
    ];
    const got = matchThreads(threads, "mortgage", found);
    expect(got.map((m) => [m.thread.id, m.via.map((v) => v.concept)])).toEqual([
      ["a", ["compound interest", "amortization"]],
      ["b", ["compound interest"]],
    ]);
  });

  it("drops ideas from conversations that aren't listed, and repeats of one idea", () => {
    const found = [f("i1", "x", "gone"), f("i2", "y", "c"), f("i2", "y", "c")];
    expect(matchThreads(threads, "zzz", found)).toEqual([
      { thread: threads[2], via: [found[1]] },
    ]);
  });
});
