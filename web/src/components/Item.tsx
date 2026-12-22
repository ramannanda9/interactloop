import type { ReactNode } from "react";
import { useLoop } from "../loop";
import type { Item as ItemT } from "../types";
import { Answer } from "./Answer";
import { CodeBlock } from "./CodeBlock";
import { RichText } from "./RichText";

/**
 * One tappable item: label row → detail (+ code) → its own little thread of answers asked
 * about it → a box to ask about it (empty = "go deeper"). Everything stays nested in place.
 * `head` goes before the label (step number, date); `row` replaces the label (compare cells).
 * `about` names the item in its ask box when the label is too long to.
 */
export function Item({
  item,
  path,
  head,
  row,
  about,
}: {
  item: ItemT;
  path: string;
  head?: ReactNode;
  row?: ReactNode;
  about?: string;
}) {
  const loop = useLoop();
  const open = loop.isOpen(path);
  const more = item.more ?? [];
  return (
    <div className={`item${open ? " open" : ""}`} data-path={path}>
      <button className="head" aria-expanded={open} onClick={() => loop.toggle(path)}>
        {head}
        {row ?? <span className="lbl">{item.label}</span>}
        {item.code && !open && (
          <span className="codetag" title="Has code">
            {"</>"}
          </span>
        )}
        {more.length > 0 && !open && <span className="dot" title="You asked about this" />}
        <span className="chev">›</span>
      </button>
      {open && (
        <div className="body">
          <p className="detail">
            <RichText text={item.detail} />
          </p>
          {item.code && <CodeBlock code={item.code} lang={item.lang} />}
          {more.length > 0 && (
            <div className="more">
              {more.map((m, k) => (
                <div key={m.id} className="more-entry">
                  {m.ask && <div className="ask">{m.ask}</div>}
                  <Answer slot={m} path={`${path}/more/${k}`} last={k === more.length - 1} itemPath={path} />
                </div>
              ))}
            </div>
          )}
          <ItemAsk item={item} path={path} about={about ?? `“${item.label}”`} />
        </div>
      )}
    </div>
  );
}

function ItemAsk({ item, path, about }: { item: ItemT; path: string; about: string }) {
  const loop = useLoop();
  const text = loop.draft(path);
  const disabled = loop.busy || !loop.canAnswer;
  return (
    <form
      className="itemask"
      onSubmit={(e) => {
        e.preventDefault();
        loop.askAbout(path, text);
      }}
    >
      <input
        value={text}
        placeholder={`Ask about ${about}…`}
        aria-label={`Ask about ${item.label}`}
        disabled={disabled}
        onChange={(e) => loop.setDraft(path, e.target.value)}
      />
      <button disabled={disabled}>{text.trim() ? "Ask" : item.more?.length ? "Tell me more" : "Go deeper"}</button>
    </form>
  );
}
