// Syntax colors for code snippets, with Shiki (VS Code's grammars). Nothing loads until
// the first snippet: the highlighter and the GitHub light/dark themes come in one lazy
// chunk, and each language's grammar on the first snippet in it. The JavaScript regex
// engine is used, so no WebAssembly.
//
// Tokens come per line, with both themes' colors as CSS variables (--shiki-light,
// --shiki-dark), so the page's light/dark switch needs no re-render and a line can still
// be marked as changed.

import type { HighlighterCore, ThemedToken } from "shiki/core";

/** One colored piece of a line. `style` holds the --shiki-* variables. */
export type Piece = { text: string; style?: Record<string, string> };

/** Beyond this, snippets stay plain: a slow grammar on a huge paste isn't worth it. */
export const MAX_HIGHLIGHT = 20_000;

const LANGS = {
  python: () => import("shiki/langs/python.mjs"),
  javascript: () => import("shiki/langs/javascript.mjs"),
  typescript: () => import("shiki/langs/typescript.mjs"),
  tsx: () => import("shiki/langs/tsx.mjs"),
  jsx: () => import("shiki/langs/jsx.mjs"),
  json: () => import("shiki/langs/json.mjs"),
  shellscript: () => import("shiki/langs/shellscript.mjs"),
  rust: () => import("shiki/langs/rust.mjs"),
  go: () => import("shiki/langs/go.mjs"),
  java: () => import("shiki/langs/java.mjs"),
  kotlin: () => import("shiki/langs/kotlin.mjs"),
  swift: () => import("shiki/langs/swift.mjs"),
  c: () => import("shiki/langs/c.mjs"),
  cpp: () => import("shiki/langs/cpp.mjs"),
  csharp: () => import("shiki/langs/csharp.mjs"),
  ruby: () => import("shiki/langs/ruby.mjs"),
  php: () => import("shiki/langs/php.mjs"),
  sql: () => import("shiki/langs/sql.mjs"),
  html: () => import("shiki/langs/html.mjs"),
  css: () => import("shiki/langs/css.mjs"),
  yaml: () => import("shiki/langs/yaml.mjs"),
  toml: () => import("shiki/langs/toml.mjs"),
  markdown: () => import("shiki/langs/markdown.mjs"),
  diff: () => import("shiki/langs/diff.mjs"),
} as const;

type Lang = keyof typeof LANGS;

const ALIASES: Record<string, Lang> = {
  py: "python", python3: "python",
  js: "javascript", mjs: "javascript", cjs: "javascript", node: "javascript",
  ts: "typescript", mts: "typescript", cts: "typescript",
  jsonc: "json", json5: "json",
  sh: "shellscript", bash: "shellscript", zsh: "shellscript", shell: "shellscript",
  console: "shellscript",
  rs: "rust", golang: "go", kt: "kotlin", kts: "kotlin",
  h: "c", "c++": "cpp", cc: "cpp", hpp: "cpp", cs: "csharp", "c#": "csharp",
  rb: "ruby", htm: "html", yml: "yaml", md: "markdown", patch: "diff",
};

/** The grammar for a snippet's `lang`, or null when there's none (it stays plain). */
export function grammarFor(lang: string | undefined): Lang | null {
  const key = (lang ?? "").trim().toLowerCase();
  if (Object.hasOwn(LANGS, key)) return key as Lang;
  return Object.hasOwn(ALIASES, key) ? ALIASES[key] : null;
}

let core: Promise<HighlighterCore> | undefined;
const loading = new Map<Lang, Promise<void>>();

function highlighter(): Promise<HighlighterCore> {
  core ??= Promise.all([import("shiki/core"), import("shiki/engine/javascript")]).then(
    ([{ createHighlighterCore }, { createJavaScriptRegexEngine }]) =>
      createHighlighterCore({
        themes: [import("shiki/themes/github-light.mjs"), import("shiki/themes/github-dark.mjs")],
        langs: [],
        engine: createJavaScriptRegexEngine(),
      }),
  );
  return core;
}

async function withGrammar(lang: Lang): Promise<HighlighterCore> {
  const h = await highlighter();
  let load = loading.get(lang);
  if (!load) {
    load = LANGS[lang]().then((m) => h.loadLanguage(m.default));
    loading.set(lang, load);
    load.catch(() => loading.delete(lang)); // a failed chunk load can be retried
  }
  await load;
  return h;
}

/** `code` as lines of colored pieces, or null to show it plain: no grammar for `lang`,
 * too long, or the highlighter failed. Never throws. */
export async function highlight(code: string, lang: string | undefined): Promise<Piece[][] | null> {
  const grammar = grammarFor(lang);
  if (!grammar || code.length > MAX_HIGHLIGHT) return null;
  try {
    const h = await withGrammar(grammar);
    const { tokens } = h.codeToTokens(code, {
      lang: grammar,
      themes: { light: "github-light", dark: "github-dark" },
      defaultColor: false,
    });
    return toPieces(tokens);
  } catch {
    return null;
  }
}

function toPieces(lines: ThemedToken[][]): Piece[][] {
  return lines.map((line) =>
    line.map((t) => {
      const style = t.htmlStyle as Record<string, string> | undefined;
      return style && Object.keys(style).length ? { text: t.content, style } : { text: t.content };
    }),
  );
}

/** The lines to show: the highlighted ones, or `code` split plain. Always one entry per
 * line of `code`, so line numbers (for marking changed lines) match either way. */
export function codeLines(code: string, colored: Piece[][] | null): Piece[][] {
  const plain = code.split("\n");
  if (colored && colored.length === plain.length) return colored;
  return plain.map((text) => [{ text }]);
}
