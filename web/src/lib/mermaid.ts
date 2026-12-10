// Validated diagram JSON → Mermaid source. The model never writes Mermaid, so a diagram can't
// fail to parse: ids are ours (n0, n1, …; a node called "end" would break a flowchart), and
// every label is entity-escaped so quotes, brackets, pipes and semicolons stay text.

import type { Diagram } from "../types";

const SPECIAL = /[#";<>{}[\]|()\\:]/g;
export const esc = (text: string) => text.replace(/\s+/g, " ").replace(SPECIAL, (c) => `#${c.charCodeAt(0)};`);

export function toMermaid(view: Diagram): string {
  const id = new Map(view.nodes.map((n, i) => [n.id, `n${i}`]));
  const ref = (r: string) => (r === "[*]" ? "[*]" : id.get(r)!);
  const lines: string[] = [];
  if (view.kind === "sequence") {
    lines.push("sequenceDiagram", "  autonumber");
    view.nodes.forEach((n, i) => lines.push(`  participant n${i} as ${esc(n.label)}`));
    view.edges.forEach((e) => lines.push(`  ${ref(e.from)}->>${ref(e.to)}: ${esc(e.label ?? "")}`));
  } else if (view.kind === "state") {
    lines.push("stateDiagram-v2");
    view.nodes.forEach((n, i) => lines.push(`  state "${esc(n.label)}" as n${i}`));
    view.edges.forEach((e) => lines.push(`  ${ref(e.from)} --> ${ref(e.to)}${e.label ? ` : ${esc(e.label)}` : ""}`));
  } else {
    // Groups are subgraphs g0, g1, …: their nodes are declared inside them, the rest outside.
    const groups = view.groups ?? [];
    groups.forEach((g, i) => id.set(g.id, `g${i}`));
    const inGroup = new Set(groups.flatMap((g) => g.nodes));
    const decl = (nid: string) => {
      const i = view.nodes.findIndex((n) => n.id === nid);
      return `n${i}["${esc(view.nodes[i].label)}"]`;
    };
    lines.push(`flowchart ${view.direction ?? "TD"}`);
    view.nodes.forEach((n) => inGroup.has(n.id) || lines.push(`  ${decl(n.id)}`));
    groups.forEach((g, i) => {
      lines.push(`  subgraph g${i}["${esc(g.repeat ? `${g.label} ×${g.repeat}` : g.label)}"]`);
      g.nodes.forEach((nid) => lines.push(`    ${decl(nid)}`));
      lines.push("  end");
    });
    view.edges.forEach((e) => lines.push(`  ${ref(e.from)} -->${e.label ? `|"${esc(e.label)}"|` : ""} ${ref(e.to)}`));
  }
  return lines.join("\n");
}

/** Which node a rendered SVG element belongs to: Mermaid ids look like flowchart-n3-12 / state-n3-4. */
export function nodeIndex(el: Element): number | null {
  const m = (el.getAttribute("data-id") ?? el.id).match(/(?:^|-)n(\d+)(?:-|$)/);
  return m ? Number(m[1]) : null;
}
