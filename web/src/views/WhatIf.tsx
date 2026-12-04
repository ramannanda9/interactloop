import { useId, useMemo, useState } from "react";
import { withUnit } from "../lib/format";
import { parseFormula } from "../lib/formula";
import type { WhatIf as WhatIfT } from "../types";
import { LineChart } from "./Chart";

/** Sliders feed the formula locally; the curve shows the output across the slider last moved. */
export function WhatIf({ view }: { view: WhatIfT; path: string }) {
  const f = useMemo(() => parseFormula(view.formula), [view.formula]);
  const [vals, setVals] = useState<Record<string, number>>(() =>
    Object.fromEntries(view.params.map((p) => [p.name, p.value])),
  );
  const [focus, setFocus] = useState(view.params[0].name);
  const p = view.params.find((q) => q.name === focus)!;
  const curve = useMemo(
    () =>
      Array.from({ length: 41 }, (_, k) => {
        const x = p.min + ((p.max - p.min) * k) / 40;
        return [x, f({ ...vals, [p.name]: x })] as [number, number];
      }),
    [f, p, vals],
  );
  const out = f(vals);
  return (
    <div className="whatif">
      <div className="out">
        <span className="big">{withUnit(out, view.output.unit)}</span>
        <span className="what">{view.output.label}</span>
      </div>
      {view.params.map((q) => (
        <Slider
          key={q.name}
          label={q.label}
          value={vals[q.name]}
          min={q.min}
          max={q.max}
          step={q.step}
          shown={withUnit(vals[q.name], q.unit)}
          onChange={(v) => {
            setVals((s) => ({ ...s, [q.name]: v }));
            setFocus(q.name);
          }}
        />
      ))}
      <LineChart
        series={[{ name: view.output.label, points: curve }]}
        xLabel={`${p.label}${p.unit ? ` (${p.unit})` : ""}`}
        yLabel={view.output.label}
        marker={[vals[p.name], out]}
      />
      {view.insight && <p className="insight">{view.insight}</p>}
    </div>
  );
}

function Slider(props: {
  label: string;
  value: number;
  min: number;
  max: number;
  step: number;
  shown: string;
  onChange: (v: number) => void;
}) {
  const id = useId();
  return (
    <div className="slider">
      <label htmlFor={id}>{props.label}</label>
      <output htmlFor={id}>{props.shown}</output>
      <input
        id={id}
        type="range"
        min={props.min}
        max={props.max}
        step={props.step}
        value={props.value}
        onChange={(e) => props.onChange(Number(e.target.value))}
      />
    </div>
  );
}
