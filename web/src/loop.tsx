// The interaction loop on the client: one AG-UI HttpAgent per thread, the list of threads,
// plus the UI-only state (which items are open, folded answers, half-typed questions, chart
// tables) that never goes to the server.

import { HttpAgent } from "@ag-ui/client";
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import { explored, itemsToOpen } from "./lib/paths";
import { emptyState, type Explore, type Place, type ThreadState, type Usage, type WebInfo } from "./types";

export interface ThreadInfo {
  id: string;
  title: string;
  updated: number;
}

const UNDO_MS = 8000; // the server keeps a deleted thread restorable for 60s

export const THREADS_PAGE = 50; // conversations listed at first, and added as the list is scrolled
const uid = () => (crypto.randomUUID?.() ?? String(Math.random()).slice(2)).replace(/-/g, "").slice(0, 16);

export interface Loop {
  threadId: string;
  state: ThreadState;
  busy: boolean;
  canAnswer: boolean;
  llm: string | null;
  /** Model calls, tokens and searches since the server started. */
  usage: Usage | null;
  /** Whether this conversation may look things up (search, read links), and what it can use. */
  web: WebInfo;
  webOn: boolean;
  toggleWeb(): void;
  /** Whether this conversation may look through the local folder. */
  filesOn: boolean;
  toggleFiles(): void;
  /** Put text in the input box (a suggested command), without sending it. */
  prefill(text: string): void;
  prefilled: { text: string; n: number } | null;
  error: string | null;
  /** The slot whose line is streaming in, and the text so far. */
  streaming: { path: string; text: string } | null;

  ask(text: string): void;
  askAbout(itemPath: string, question?: string): void;
  explain(text: string, path: string): void;
  stop(): void;
  openThread(id: string): void;
  newThread(): void;

  /** The latest conversations; `moreThreads` lists older ones too (null: that's all). */
  threads: ThreadInfo[];
  moreThreads: (() => void) | null;
  renameThread(id: string, title: string): void;
  deleteThread(thread: ThreadInfo): void;
  /** The thread just deleted, while it can still be restored. */
  deleted: ThreadInfo | null;
  undoDelete(): void;

  /** Whether ideas are remembered across conversations (the server's memory is on). */
  memory: boolean;
  /** Stop building on an idea in later answers. */
  forget(id: string): void;
  /** Ideas forgotten while this page was open. */
  forgotten: Set<string>;
  /** Open a conversation at the answer or item where an idea came up. */
  goTo(place: Place): void;
  /** The side panel showing what was explored, if open. */
  explore: Explore | null;
  showExplore(e: Explore | null): void;
  /** The sidebar's search: with the map open, it shows that topic over time. */
  search: string;
  setSearch(q: string): void;

  isFolded(turnId: string): boolean;
  toggleFold(turnId: string): void;

  isOpen(path: string): boolean;
  toggle(path: string): void;
  draft(path: string): string;
  setDraft(path: string, text: string): void;
  tableOn(path: string): boolean;
  toggleTable(path: string): void;
}

const LoopContext = createContext<Loop | null>(null);

/** Scroll to an answer or item and flash it, so it's clear what the link pointed at. */
function showPath(path: string) {
  const el = document.querySelector<HTMLElement>(`[data-path="${CSS.escape(path)}"]`);
  if (!el) return;
  el.scrollIntoView({ block: "center", behavior: "smooth" });
  el.classList.remove("flash");
  void el.offsetWidth; // restart the animation
  el.classList.add("flash");
}

export function useLoop(): Loop {
  const loop = useContext(LoopContext);
  if (!loop) throw new Error("useLoop outside <LoopProvider>");
  return loop;
}

/** Conversations with a toggle turned off, kept across reloads. */
const stored = (key: string) => new Set(JSON.parse(localStorage.getItem(key) || "[]") as string[]);

function flip(set: Set<string>, id: string, key: string): Set<string> {
  const n = new Set(set);
  if (!n.delete(id)) n.add(id);
  localStorage.setItem(key, JSON.stringify([...n]));
  return n;
}

type Props = { action: "ask" | "deeper" | "explain"; path?: string; question?: string; text?: string };

export function LoopProvider({ children }: { children: React.ReactNode }) {
  const [threadId, setThreadId] = useState(() => localStorage.getItem("il-thread") || uid());
  const [state, setState] = useState<ThreadState>(emptyState);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [streaming, setStreaming] = useState<Loop["streaming"]>(null);
  const [info, setInfo] = useState<{ llm: string | null; can_answer: boolean; web?: WebInfo; memory?: boolean }>({
    llm: null,
    can_answer: true,
  });
  const [usage, setUsage] = useState<Usage | null>(null);
  const [webOff, setWebOff] = useState<Set<string>>(() => stored("il-web-off"));
  const [filesOff, setFilesOff] = useState<Set<string>>(() => stored("il-files-off"));
  const [prefilled, setPrefilled] = useState<Loop["prefilled"]>(null);
  const [open, setOpen] = useState<Set<string>>(new Set());
  const [drafts, setDrafts] = useState<Map<string, string>>(new Map());
  const [tables, setTables] = useState<Set<string>>(new Set());
  const [folded, setFolded] = useState<Set<string>>(new Set());
  const [threads, setThreads] = useState<ThreadInfo[]>([]);
  const [deleted, setDeleted] = useState<(ThreadInfo & { wasOpen: boolean }) | null>(null);
  const [forgotten, setForgotten] = useState<Set<string>>(new Set());
  const [explore, setExplore] = useState<Explore | null>(null);
  const [search, setSearch] = useState("");
  const focus = useRef<Place | null>(null); // where to scroll once its thread has loaded
  const openedSinceRun = useRef(new Set<string>());
  const runs = useRef(0); // a thread load that lands after a run started must not undo it
  const undoTimer = useRef<ReturnType<typeof setTimeout>>(undefined);

  const [threadLimit, setThreadLimit] = useState(THREADS_PAGE);
  const listing = useRef<AbortController>(undefined);
  const refreshThreads = useCallback(() => {
    listing.current?.abort(); // only the latest list counts
    listing.current = new AbortController();
    fetch(`/api/threads?limit=${threadLimit}`, { signal: listing.current.signal })
      .then((r) => r.json())
      .then(setThreads)
      .catch(() => {});
  }, [threadLimit]);
  // A finished run can add a thread or change its title and order, and adds to usage.
  useEffect(() => {
    if (!busy) refreshThreads();
  }, [busy, threadId, refreshThreads]);
  useEffect(() => {
    if (busy) return;
    fetch("/api/usage")
      .then((r) => r.json())
      .then((u) => setUsage("calls" in u ? u : null))
      .catch(() => {});
  }, [busy, threadId]);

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
    const startedAt = runs.current;
    fetch(`/api/threads/${encodeURIComponent(threadId)}`)
      .then((r) => r.json())
      .then((s: ThreadState) => {
        if (!live || runs.current !== startedAt) return;
        setState(s);
        const at = focus.current?.thread === threadId ? focus.current : null;
        focus.current = null;
        setOpen(new Set([...explored(s), ...(at ? itemsToOpen(at.path) : [])]));
        if (at) requestAnimationFrame(() => requestAnimationFrame(() => showPath(at.path)));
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
      runs.current++;
      agent.setMessages(text ? [{ id: uid(), role: "user", content: text }] : []);
      agent.setState({}); // the server owns the thread; its snapshot arrives first
      const opened = [...openedSinceRun.current];
      openedSinceRun.current.clear();
      try {
        await agent.runAgent(
          { runId: uid(), forwardedProps: { ...props, opened, web: !webOff.has(threadId), files: !filesOff.has(threadId) } },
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
    [agent, busy, webOff, filesOff, threadId],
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
    usage,
    web: info.web ?? { builtin: false, sources: [], fetch: false, folder: null },
    webOn: !webOff.has(threadId),
    toggleWeb: () => setWebOff((w) => flip(w, threadId, "il-web-off")),
    filesOn: !filesOff.has(threadId),
    toggleFiles: () => setFilesOff((f) => flip(f, threadId, "il-files-off")),
    prefill: (text) => setPrefilled((p) => ({ text, n: (p?.n ?? 0) + 1 })),
    prefilled,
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
      setFolded(new Set());
      setError(null);
      setThreadId(id);
    },
    newThread: () => loop.openThread(uid()),

    threads,
    moreThreads: threads.length >= threadLimit ? () => setThreadLimit(threadLimit + THREADS_PAGE) : null,
    renameThread: (id, title) => {
      if (!title.trim()) return;
      setThreads((ts) => ts.map((t) => (t.id === id ? { ...t, title: title.trim() } : t)));
      fetch(`/api/threads/${encodeURIComponent(id)}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ title }),
      })
        .catch((e) => setError(String(e)))
        .finally(refreshThreads);
    },
    deleteThread: (t) => {
      const id = t.id;
      if (busy && id === threadId) return;
      setThreads((ts) => ts.filter((x) => x.id !== id));
      const wasOpen = id === threadId;
      if (wasOpen) loop.newThread();
      fetch(`/api/threads/${encodeURIComponent(id)}`, { method: "DELETE" })
        .then((r) => {
          if (!r.ok) throw new Error(`Could not delete: ${r.status}`);
          clearTimeout(undoTimer.current);
          setDeleted({ ...t, wasOpen });
          undoTimer.current = setTimeout(() => setDeleted(null), UNDO_MS);
        })
        .catch((e) => setError(String(e)))
        .finally(refreshThreads); // the next one takes its place
    },
    deleted,
    undoDelete: () => {
      if (!deleted) return;
      clearTimeout(undoTimer.current);
      setDeleted(null);
      fetch(`/api/threads/${encodeURIComponent(deleted.id)}/restore`, { method: "POST" })
        .then((r) => {
          if (!r.ok) throw new Error("Too late to undo");
          // Back to it, unless something new was started meanwhile.
          if (deleted.wasOpen && !state.turns.length) loop.openThread(deleted.id);
        })
        .catch((e) => setError(String(e)))
        .finally(refreshThreads);
    },

    memory: !!info.memory,
    forgotten,
    forget: (id) => {
      setForgotten((f) => new Set(f).add(id));
      fetch(`/api/memory/${encodeURIComponent(id)}`, { method: "DELETE" })
        .then((r) => {
          if (!r.ok && r.status !== 404) throw new Error(`forget failed: ${r.status}`); // 404: already gone
        })
        .catch((e) => {
          setForgotten((f) => new Set([...f].filter((x) => x !== id)));
          setError(String(e));
        });
    },
    goTo: (place) => {
      if (busy) return;
      if (place.thread === threadId) {
        setOpen((o) => new Set([...o, ...itemsToOpen(place.path)]));
        const turn = state.turns[parseInt(place.path.split("/")[2], 10)]; // "3", or "3#p1"
        if (turn) setFolded((f) => (f.has(turn.id) ? new Set([...f].filter((x) => x !== turn.id)) : f));
        requestAnimationFrame(() => requestAnimationFrame(() => showPath(place.path)));
        return;
      }
      focus.current = place;
      loop.openThread(place.thread);
    },
    explore,
    showExplore: setExplore,
    search,
    setSearch,

    isFolded: (id) => folded.has(id),
    toggleFold: (id) =>
      setFolded((f) => {
        const n = new Set(f);
        if (!n.delete(id)) n.add(id);
        return n;
      }),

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
