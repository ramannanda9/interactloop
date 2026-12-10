import { describe, expect, it } from "vitest";
import { splitMath } from "./math";
import { esc, nodeIndex, toMermaid } from "./mermaid";
import { edgeEnds, walkFrames } from "./walk";
import type { Diagram } from "../types";

const node = (id: string, label: string) => ({ id, label, detail: "d" });

describe("toMermaid", () => {
  it("writes flowcharts with our own ids, so a node called end can't break it", () => {
    const v: Diagram = {
      type: "diagram",
      kind: "flow",
      direction: "LR",
      nodes: [node("start", "Request"), node("end", 'Cache "hot" [L1]')],
      edges: [{ from: "start", to: "end", label: "a|b" }],
    };
    expect(toMermaid(v)).toBe(
      ["flowchart LR", '  n0["Request"]', '  n1["Cache #34;hot#34; #91;L1#93;"]', '  n0 -->|"a#124;b"| n1'].join("\n"),
    );
  });
  it("writes sequences with numbered messages and states with start/end", () => {
    const seq: Diagram = {
      type: "diagram",
      kind: "sequence",
      nodes: [node("c", "Client"), node("s", "Server")],
      edges: [{ from: "c", to: "s", label: "SYN; seq=x", detail: "d" }],
    };
    expect(toMermaid(seq)).toContain("  n0->>n1: SYN#59; seq=x");
    expect(toMermaid(seq)).toContain("autonumber");
    const st: Diagram = {
      type: "diagram",
      kind: "state",
      nodes: [node("idle", "Idle")],
      edges: [{ from: "[*]", to: "idle" }, { from: "idle", to: "[*]", label: "stop" }],
    };
    expect(toMermaid(st)).toBe(
      ["stateDiagram-v2", '  state "Idle" as n0', "  [*] --> n0", "  n0 --> [*] : stop"].join("\n"),
    );
  });
  it("draws groups as subgraphs holding their nodes, and lets edges reach a group", () => {
    const v: Diagram = {
      type: "diagram",
      kind: "flow",
      nodes: [node("embed", "Embedding"), node("gdn", "Gated DeltaNet"), node("qsa", "Sparse attention"), node("out", "Head")],
      groups: [{ id: "block", label: "Block", repeat: 10, nodes: ["gdn", "qsa"] }],
      edges: [
        { from: "embed", to: "block" },
        { from: "gdn", to: "qsa" },
        { from: "block", to: "out" },
      ],
    };
    expect(toMermaid(v)).toBe(
      [
        "flowchart TD",
        '  n0["Embedding"]',
        '  n3["Head"]',
        '  subgraph g0["Block ×10"]',
        '    n1["Gated DeltaNet"]',
        '    n2["Sparse attention"]',
        "  end",
        "  n0 --> g0",
        "  n1 --> n2",
        "  g0 --> n3",
      ].join("\n"),
    );
  });
  it("escapes everything Mermaid could read as syntax", () => {
    expect(esc("a:b (c) {d} <e> #f\\g\n h")).not.toMatch(/[:(){}<>\\\n]|#f/);
  });
  it("maps rendered elements back to nodes", () => {
    const el = (id: string) => ({ id, getAttribute: () => null }) as unknown as Element;
    expect(nodeIndex(el("flowchart-n3-12"))).toBe(3);
    expect(nodeIndex(el("state-n0-4"))).toBe(0);
    expect(nodeIndex(el("something-else"))).toBeNull();
  });
});

describe("splitMath", () => {
  it("finds inline and display math, never dollars", () => {
    expect(splitMath("Scale by \\(\\sqrt{d_k}\\) costs $5:\\[ a^2 \\]")).toEqual([
      { text: "Scale by " },
      { tex: "\\sqrt{d_k}", display: false },
      { text: " costs $5:" },
      { tex: "a^2", display: true },
    ]);
    expect(splitMath("no math, $3 and \\( unclosed")).toEqual([{ text: "no math, $3 and \\( unclosed" }]);
  });
});

describe("walkFrames", () => {
  const stack = (repeat?: number): Diagram => ({
    type: "diagram",
    kind: "flow",
    nodes: [node("embed", "Embed"), node("mix", "Mix"), node("ffn", "FFN"), node("head", "Head")],
    groups: [{ id: "block", label: "Block", nodes: ["mix", "ffn"], ...(repeat ? { repeat } : {}) }],
    edges: [
      { from: "embed", to: "block" },
      { from: "mix", to: "ffn" },
      { from: "block", to: "head" },
    ],
    walk: ["embed", "mix", "ffn", "head"].map((at) => ({ at, note: at })),
  });
  const seq = (v: Diagram) =>
    walkFrames(v).map((f) => f.at + (f.pass ? `${f.pass.skipped ? "~" : ""}${f.pass.n}/${f.pass.of}` : ""));

  it("plays each step once outside a repeated block", () => {
    expect(seq(stack())).toEqual(["embed", "mix", "ffn", "head"]);
  });

  it("plays every pass of a short block, and the first two and last of a long one", () => {
    expect(seq(stack(2))).toEqual(["embed", "mix1/2", "ffn1/2", "mix2/2", "ffn2/2", "head"]);
    expect(seq(stack(40))).toEqual(
      ["embed", "mix1/40", "ffn1/40", "mix2/40", "ffn2/40", "mix~40/40", "ffn~40/40", "head"],
    );
  });

  it("finds the arrow into or out of a whole group", () => {
    expect(edgeEnds(stack(), "embed", "mix")).toEqual([["n0"], ["n1", "g0"]]);
    expect(edgeEnds(stack(), "ffn", "head")).toEqual([["n2", "g0"], ["n3"]]);
  });
});
