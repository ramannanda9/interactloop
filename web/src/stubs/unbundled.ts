// Stand-in for layout engines Mermaid only needs for diagram kinds we never draw (mindmap,
// architecture, ELK layouts). Our flow, sequence and state diagrams use dagre. Saves ~2 MB.
export default function unbundled(): never {
  throw new Error("This diagram layout isn't bundled in interactloop.");
}
