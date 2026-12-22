import { useContext } from "react";
import { Item } from "../components/Item";
import { Cites } from "../components/RichText";
import { sourceName } from "../lib/format";
import type { Finding, Roundup as RoundupT } from "../types";

/** Separate findings (the news, what's new, what studies say): headlines that say the thing
 * itself, each with where it's from and when. Going deeper reads the source it cites. */
export function Roundup({ view, path }: { view: RoundupT; path: string }) {
  return (
    <div className="roundup">
      {view.sections.map((s, i) => (
        <section key={i}>
          {s.title && <h3 className="roundup-title">{s.title}</h3>}
          <ol>
            {s.items.map((it, k) => (
              <li key={k}>
                <Item item={it} path={`${path}/sections/${i}/items/${k}`} row={<Headline finding={it} />} about="this" />
              </li>
            ))}
          </ol>
        </section>
      ))}
    </div>
  );
}

function Headline({ finding }: { finding: Finding }) {
  const cites = useContext(Cites);
  // The sources its detail cites: taken from the sources themselves, never written by the model.
  const from = [...finding.detail.matchAll(/\[(\d{1,2})\]/g)].flatMap((m) => {
    const src = cites?.get(Number(m[1]));
    return src ? [sourceName(src)] : [];
  });
  const meta = [...new Set(from), ...(finding.when ? [finding.when] : [])];
  return (
    <span className="headline">
      <span className="lbl">{finding.label}</span>
      {meta.length > 0 && <span className="byline">{meta.join(" · ")}</span>}
    </span>
  );
}
