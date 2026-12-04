// What-if formulas: the same whitelist the server checked (interactloop/views.py), evaluated
// with Python's precedence — unary minus binds looser than **, and ** is right-associative.

type Env = Record<string, number>;
type Fn = (env: Env) => number;

const FUNCS: Record<string, (...a: number[]) => number> = {
  min: Math.min,
  max: Math.max,
  abs: Math.abs,
  round: Math.round,
  sqrt: Math.sqrt,
  exp: Math.exp,
  log: Math.log,
  pow: Math.pow,
};

export function parseFormula(src: string): Fn {
  const toks = src.match(/\d*\.?\d+(?:e[+-]?\d+)?|[a-z_][a-z0-9_]*|\*\*|[-+*/(),]/gi) ?? [];
  let i = 0;
  const peek = () => toks[i];
  const take = (want?: string) => {
    if (i >= toks.length || (want && toks[i] !== want)) throw new Error(`bad formula: ${src}`);
    return toks[i++];
  };

  const expr = (): Fn => {
    let a = term();
    while (peek() === "+" || peek() === "-") {
      const op = take(), l = a, r = term();
      a = op === "+" ? (e) => l(e) + r(e) : (e) => l(e) - r(e);
    }
    return a;
  };
  const term = (): Fn => {
    let a = unary();
    while (peek() === "*" || peek() === "/") {
      const op = take(), l = a, r = unary();
      a = op === "*" ? (e) => l(e) * r(e) : (e) => l(e) / r(e);
    }
    return a;
  };
  const unary = (): Fn => {
    if (peek() === "-") {
      take();
      const a = unary();
      return (e) => -a(e);
    }
    if (peek() === "+") {
      take();
      return unary();
    }
    return power();
  };
  const power = (): Fn => {
    const a = atom();
    if (peek() !== "**") return a;
    take();
    const b = unary();
    return (e) => a(e) ** b(e);
  };
  const atom = (): Fn => {
    const t = take();
    if (t === "(") {
      const a = expr();
      take(")");
      return a;
    }
    if (/^[\d.]/.test(t)) {
      const n = Number(t);
      return () => n;
    }
    if (peek() === "(" && FUNCS[t]) {
      take("(");
      const args: Fn[] = [];
      if (peek() !== ")") {
        args.push(expr());
        while (peek() === ",") {
          take();
          args.push(expr());
        }
      }
      take(")");
      return (e) => FUNCS[t](...args.map((a) => a(e)));
    }
    return (e) => e[t];
  };

  const f = expr();
  if (i !== toks.length) throw new Error(`bad formula: ${src}`);
  return f;
}
