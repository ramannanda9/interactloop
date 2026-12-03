// Text with math: LaTeX between \( \) inline or \[ \] displayed. $ is never math (prices).

export type Piece = { text: string } | { tex: string; display: boolean };

export function splitMath(text: string): Piece[] {
  const out: Piece[] = [];
  const re = /\\\((.+?)\\\)|\\\[(.+?)\\\]/gs;
  let last = 0;
  for (let m = re.exec(text); m; m = re.exec(text)) {
    if (m.index > last) out.push({ text: text.slice(last, m.index) });
    out.push(m[1] !== undefined ? { tex: m[1].trim(), display: false } : { tex: m[2].trim(), display: true });
    last = re.lastIndex;
  }
  if (last < text.length) out.push({ text: text.slice(last) });
  return out;
}
