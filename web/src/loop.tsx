// The interaction loop on the client: one AG-UI HttpAgent per thread, plus the UI-only state
// (which items are open, half-typed questions, chart tables) that never goes to the server.

import { HttpAgent } from "@ag-ui/client";
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import { explored } from "./lib/paths";
import { emptyState, type ThreadState } from "./types";

const uid = () => (crypto.randomUUID?.() ?? String(Math.random()).slice(2)).replace(/-/g, "").slice(0, 16);

export interface Loop {
  threadId: string;
  state: ThreadState;
  busy: boolean;
  canAnswer: boolean;
  llm: string | null;
  error: string | null;
  /** The slot whose line is streaming in, and the text so far. */
  streaming: { path: string; text: string } | null;

  ask(text: string): void;
  askAbout(itemPath: string, question?: string): void;
  explain(text: string, path: string): void;
  stop(): void;
  openThread(id: string): void;
  newThread(): void;

  isOpen(path: string): boolean;
  toggle(path: string): void;
  draft(path: string): string;
  setDraft(path: string, text: string): void;
  tableOn(path: string): boolean;
  toggleTable(path: string): void;
}

const LoopContext = createContext<Loop | null>(null);

export function useLoop(): Loop {
  const loop = useContext(LoopContext);
  if (!loop) throw new Error("useLoop outside <LoopProvider>");
  return loop;
}

type Props = { action: "ask" | "deeper" | "explain"; path?: string; question?: string; text?: string };

export function LoopProvider({ children }: { children: React.ReactNode }) {
  const [threadId, setThreadId] = useState(() => localStorage.getItem("il-thread") || uid());
  const [state, setState] = useState<ThreadState>(emptyState);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [streaming, setStreaming] = useState<Loop["streaming"]>(null);
  const [info, setInfo] = useState<{ llm: string | null; can_answer: boolean }>({ llm: null, can_answer: true });
  const [open, setOpen] = useState<Set<string>>(new Set());
  const [drafts, setDrafts] = useState<Map<string, string>>(new Map());
  const [tables, setTables] = useState<Set<string>>(new Set());
  const openedSinceRun = useRef(new Set<string>());

  const agent = useMemo(() => new HttpAgent({ url: "/api/agent", threadId }), [threadId]);

  useEffect(() => {
    fetch("/api/info")
      .then((r) => r.json())
      .then(setInfo)
      .catch((e) => setError(String(e)));
  }, []);

  // Load the thread; items someone already asked about start open.
  useEffect(() => {
    localStorage.setItem("il-thread", threadId);
    let live = true;
    fetch(`/api/threads/${encodeURIComponent(threadId)}`)
      .then((r) => r.json())
      .then((s: ThreadState) => {
        if (!live) return;
        setState(s);
        setOpen(new Set(explored(s)));
      })
      .catch((e) => live && setError(String(e)));
    return () => {
      live = false;
    };
  }, [threadId]);

  const run = useCallback(
    async (props: Props, text?: string) => {
      if (busy) return;
      setBusy(true);
      setError(null);
      agent.setMessages(text ? [{ id: uid(), role: "user", content: text }] : []);
      agent.setState({}); // the server owns the thread; its snapshot arrives first
      const opened = [...openedSinceRun.current];
      openedSinceRun.current.clear();
      try {
        await agent.runAgent(
          { runId: uid(), forwardedProps: { ...props, opened } },
          {
            onStateChanged: ({ state: s }) => setState(s as ThreadState),
            onStateDeltaEvent: ({ event }) => {
              for (const op of event.delta as { op: string; path: string; value?: { pending?: boolean } }[]) {
                if (op.op === "add" && op.value?.pending) setStreaming({ path: op.path, text: "" });
              }
            },
            onTextMessageContentEvent: ({ textMessageBuffer }) =>
              setStreaming((s) => (s ? { ...s, text: textMessageBuffer } : s)),
            onRunErrorEvent: ({ event }) => setError(event.message),
          },
        );
      } catch (e) {
        if ((e as Error).name !== "AbortError") setError((e as Error).message);
      } finally {
        setStreaming(null);
        setBusy(false);
      }
    },
    [agent, busy],
  );

  const reloadThread = useCallback(() => {
    fetch(`/api/threads/${encodeURIComponent(threadId)}`)
      .then((r) => r.json())
      .then(setState);
  }, [threadId]);

  const openPath = (path: string) => {
    setOpen((o) => new Set(o).add(path));
    openedSinceRun.current.add(path);
  };

  const loop: Loop = {
    threadId,
    state,
    busy,
    canAnswer: info.can_answer,
    llm: info.llm,
    error,
    streaming,

    ask: (text) => text.trim() && run({ action: "ask" }, text.trim()),
    askAbout: (itemPath, question) => {
      setDrafts((d) => {
        const n = new Map(d);
        n.delete(itemPath);
        return n;
      });
      openPath(itemPath);
      run({ action: "deeper", path: itemPath, question: (question ?? "").trim() });
    },
    explain: (text, path) => run({ action: "explain", text, path }),
    stop: () => {
      agent.abortRun();
      reloadThread(); // drop the half-written slot; the server never saved it
    },
    openThread: (id) => {
      if (busy) return;
      setOpen(new Set());
      setDrafts(new Map());
      setTables(new Set());
      setError(null);
      setThreadId(id);
    },
    newThread: () => loop.openThread(uid()),

    isOpen: (path) => open.has(path),
    toggle: (path) => {
      if (open.has(path)) {
        setOpen((o) => {
          const n = new Set(o);
          n.delete(path);
          return n;
        });
      } else openPath(path);
    },
    draft: (path) => drafts.get(path) ?? "",
    setDraft: (path, text) => setDrafts((d) => new Map(d).set(path, text)),
    tableOn: (path) => tables.has(path),
    toggleTable: (path) =>
      setTables((t) => {
        const n = new Set(t);
        if (!n.delete(path)) n.add(path);
        return n;
      }),
  };

  return <LoopContext.Provider value={loop}>{children}</LoopContext.Provider>;
}
