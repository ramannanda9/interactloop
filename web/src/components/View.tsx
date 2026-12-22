import type { View as ViewT } from "../types";
import { Cards, Steps, Timeline } from "../views/Lists";
import { Roundup } from "../views/Roundup";
import { Compare } from "../views/Compare";
import { Tree } from "../views/Tree";
import { Chart } from "../views/Chart";
import { Scatter } from "../views/Scatter";
import { Share } from "../views/Share";
import { WhatIf } from "../views/WhatIf";
import { Diagram } from "../views/Diagram";

export function View({ view, path }: { view: ViewT; path: string }) {
  if (view.type === "panels") {
    return (
      <div className="panels" data-path={path}>
        {view.title && <p className="panels-title">{view.title}</p>}
        {view.panels.map((p, i) => (
          <View key={i} view={p} path={`${path}/panels/${i}`} />
        ))}
      </div>
    );
  }
  return (
    <div className="view" data-path={path}>
      {view.title && <p className="view-title">{view.title}</p>}
      <Body view={view} path={path} />
    </div>
  );
}

function Body({ view, path }: { view: ViewT; path: string }) {
  switch (view.type) {
    case "steps":
      return <Steps view={view} path={path} />;
    case "timeline":
      return <Timeline view={view} path={path} />;
    case "compare":
      return <Compare view={view} path={path} />;
    case "tree":
      return <Tree view={view} path={path} />;
    case "chart":
      return <Chart view={view} path={path} />;
    case "scatter":
      return <Scatter view={view} path={path} />;
    case "share":
      return <Share view={view} path={path} />;
    case "whatif":
      return <WhatIf view={view} path={path} />;
    case "diagram":
      return <Diagram view={view} path={path} />;
    case "roundup":
    case "stories":
      return <Roundup view={view} path={path} />;
    case "cards":
      return <Cards view={view} path={path} />;
    default:
      return null; // panels are laid out by View itself
  }
}
