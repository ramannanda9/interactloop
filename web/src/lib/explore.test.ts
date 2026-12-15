import { describe, expect, it } from "vitest";
import { arcs, countQuestions, marker, questionTree } from "./explore";
import type { ThreadState } from "../types";

const state = {
  opened: [],
  turns: [
    {
      id: "t0",
      ask: "How do vaccines work?",
      say: "…",
      at: 100,
      view: {
        type: "steps",
        items: [
          {
            label: "Antigen shown",
            detail: "d",
            more: [
              { id: "m0", ask: "Is it live?", say: "No.", at: 110 },
              {
                id: "m1",
                say: "Deeper.",
                view: {
                  type: "cards",
                  items: [{ label: "Adjuvant", detail: "d", more: [{ id: "m2", ask: "Why?", say: "…" }] }],
                },
              },
              { id: "m3", ask: "pending one", say: "", pending: true },
            ],
          },
          { label: "Memory forms", detail: "d" },
        ],
      },
    },
    {
      id: "t1",
      ask: "Compare two",
      say: "…",
      view: {
        type: "panels",
        panels: [{ type: "steps", items: [{ label: "A", detail: "d", more: [{ id: "m4", ask: "And A?", say: "…" }] }] }],
      },
    },
    { id: "t2", ask: "still streaming", say: "", pending: true },
  ],
} as unknown as ThreadState;

describe("questionTree", () => {
  const tree = questionTree(state);
  it("nests questions under the answer whose item they were asked about", () => {
    expect(tree.map((n) => n.ask)).toEqual(["How do vaccines work?", "Compare two"]);
    const [first] = tree;
    expect(first.at).toBe(100);
    expect(first.children.map((n) => [n.path, n.ask, n.under, n.at])).toEqual([
      ["/turns/0/view/items/0/more/0", "Is it live?", "Antigen shown", 110],
      ["/turns/0/view/items/0/more/1", "Antigen shown", "Antigen shown", undefined],
    ]);
    expect(first.children[1].children.map((n) => [n.path, n.ask, n.under])).toEqual([
      ["/turns/0/view/items/0/more/1/view/items/0/more/0", "Why?", "Adjuvant"],
    ]);
  });
  it("finds questions inside panels, and skips answers still streaming", () => {
    expect(tree[1].children.map((n) => n.path)).toEqual(["/turns/1/view/panels/0/items/0/more/0"]);
    expect(countQuestions(tree)).toBe(6);
  });
});

describe("arcs", () => {
  const ys = new Map([
    ["a", 10],
    ["b", 50],
    ["c", 130],
  ]);
  it("draws one curve per link between shown conversations, wider for longer spans", () => {
    const got = arcs(
      [
        { kind: "built_on", from: "a", to: "b", concept: "x" },
        { kind: "shared", from: "a", to: "c", concept: "y" },
        { kind: "shared", from: "a", to: "gone", concept: "z" },
      ],
      ys,
      30,
    );
    expect(got.map((g) => [g.kind, g.label])).toEqual([
      ["built_on", "Built on x"],
      ["shared", "Shares y"],
    ]);
    expect(got[0].d).toBe("M 30 10 C 22 10, 22 50, 30 50");
    expect(got[1].d).toBe("M 30 10 C 2 10, 2 130, 30 130");
  });
});

describe("marker", () => {
  it("marks the search and idea names as whole words, any case, regex characters literal", () => {
    const re = marker("MOE", ["MoE routing"])!;
    const hits = (t: string) => [...t.matchAll(re)].map((m) => m[0]);
    expect(hits("An moe layer; MoE  routing works")).toEqual(["moe", "MoE  routing"]);
    expect(hits("homoeostasis")).toEqual([]);
    const dot = marker("a.b", [])!;
    expect([..."axb a.b".matchAll(dot)].map((m) => m[0])).toEqual(["a.b"]);
    expect(marker(" ", [])).toBeNull();
  });
});
