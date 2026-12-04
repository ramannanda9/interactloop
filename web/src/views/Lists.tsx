import { Item } from "../components/Item";
import type { Cards as CardsT, Steps as StepsT, Timeline as TimelineT } from "../types";

export function Steps({ view, path }: { view: StepsT; path: string }) {
  return (
    <ol className="steps">
      {view.items.map((it, i) => (
        <li key={i}>
          <Item item={it} path={`${path}/items/${i}`} head={<span className="num">{i + 1}</span>} />
        </li>
      ))}
    </ol>
  );
}

export function Timeline({ view, path }: { view: TimelineT; path: string }) {
  return (
    <ol className="timeline">
      {view.items.map((it, i) => (
        <li key={i}>
          <Item item={it} path={`${path}/items/${i}`} head={<span className="when">{it.when}</span>} />
        </li>
      ))}
    </ol>
  );
}

export function Cards({ view, path }: { view: CardsT; path: string }) {
  return (
    <div className="cards">
      {view.items.map((it, i) => (
        <Item key={i} item={it} path={`${path}/items/${i}`} />
      ))}
    </div>
  );
}
