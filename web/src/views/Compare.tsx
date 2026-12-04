import type { CSSProperties } from "react";
import { Item } from "../components/Item";
import type { Compare as CompareT } from "../types";

export function Compare({ view, path }: { view: CompareT; path: string }) {
  const cols = { "--cols": `minmax(110px, 1.1fr) repeat(${view.columns.length}, minmax(110px, 1fr)) 14px` } as CSSProperties;
  return (
    <div className="compare" style={cols}>
      <div className="crow chead">
        <span />
        {view.columns.map((c) => (
          <span key={c}>{c}</span>
        ))}
        <span />
      </div>
      {view.rows.map((row, i) => (
        <Item
          key={i}
          item={row}
          path={`${path}/rows/${i}`}
          row={
            <>
              <span className="lbl">{row.label}</span>
              {row.cells.map((c, j) => (
                <span key={j} className="cell">
                  {c}
                </span>
              ))}
            </>
          }
        />
      ))}
    </div>
  );
}
