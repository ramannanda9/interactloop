import { useEffect, useRef } from "react";
import { useLoop } from "../loop";
import type { Answer as AnswerT } from "../types";
import { View } from "./View";

/**
 * A line + its view + follow-ups. `path` is the slot: /turns/i, or …/more/k under an item.
 * `itemPath` is set for answers about an item; their follow-ups stay with that item.
 */
export function Answer({
  slot,
  path,
  last,
  itemPath,
}: {
  slot: AnswerT;
  path: string;
  last: boolean;
  itemPath?: string;
}) {
  const loop = useLoop();
  const sayRef = useRef<HTMLParagraphElement>(null);
  const streaming = loop.streaming?.path === path ? loop.streaming.text : null;
  const say = slot.pending ? (streaming ?? slot.say) : slot.say;

  // A new answer scrolls into view once, when it starts; never while you read.
  useEffect(() => {
    if (!slot.pending || !sayRef.current) return;
    const el = sayRef.current, main = el.closest("main");
    const r = el.getBoundingClientRect(), mr = main?.getBoundingClientRect();
    if (mr && (r.top < mr.top || r.bottom > mr.bottom - 40)) {
      el.scrollIntoView({ block: itemPath ? "nearest" : "start", behavior: "smooth" });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [slot.pending]);

  return (
    <div className="turn">
      <p
        ref={sayRef}
        className={`say${itemPath ? " small" : ""}${slot.pending ? " caret" : ""}`}
        data-path={path}
      >
        {say}
      </p>
      {slot.pending ? (
        <div className="skeleton" />
      ) : (
        <>
          {slot.view && <View view={slot.view} path={`${path}/view`} />}
          {last && !!slot.followups?.length && (
            <div className="followups">
              {slot.followups.map((q) => (
                <button
                  key={q}
                  className="chipbtn"
                  disabled={loop.busy || !loop.canAnswer}
                  onClick={() => (itemPath ? loop.askAbout(itemPath, q) : loop.ask(q))}
                >
                  {q}
                </button>
              ))}
            </div>
          )}
        </>
      )}
    </div>
  );
}
