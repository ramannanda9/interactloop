import { Item } from "../components/Item";
import type { Tree as TreeT, TreeItem } from "../types";

export function Tree({ view, path }: { view: TreeT; path: string }) {
  return (
    <div>
      {view.root && <div className="root">{view.root}</div>}
      <Branch items={view.items} path={`${path}/items`} />
    </div>
  );
}

function Branch({ items, path }: { items: TreeItem[]; path: string }) {
  return (
    <ul className="tree">
      {items.map((it, i) => (
        <li key={i}>
          <Item item={it} path={`${path}/${i}`} />
          {!!it.children?.length && <Branch items={it.children} path={`${path}/${i}/children`} />}
        </li>
      ))}
    </ul>
  );
}
