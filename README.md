# interactloop

Talk to an LLM without getting a wall of text back. When an answer has a shape, it comes as
**a short line plus something you can explore**: steps to tap through, a comparison table,
a chart, a timeline, a tree of parts (drawn as a map when it's broad), a scatter of how two
numbers relate, a bar of how a whole splits into parts, a diagram (flowchart with boxed
stages like "block ×10", sequence of messages, state machine; press play to watch a
flow run step by step), a roundup of headlines that open (the news, what's new, what studies say), or sliders to play "what if".
A breakdown of something big (an architecture, a company) gets two or three of these
together: its layout, its numbers, its trade-offs. Formulas render as math. When talking is enough
(a correction, a quick fact), it's just a few sentences, and fixed code comes back with the
changed lines marked against what it fixes. Tap any piece to open it, then ask about it in
your own words (or just "go deeper"): the answer grows right there, under that piece. Select
any words to ask what they mean. Conversations live in a sidebar (rename, delete with undo),
and any answer folds down to one line.

```
ask ─▶ text (streams in) + a view if it helps ─▶ tap / drag / select ─▶ it goes deeper in place ─┐
 ▲                                                                                     │
 └──────────────────── follow-ups, built on what you've already opened ◀───────────────┘
```

**Local-first:** conversations live in one SQLite file on your machine
(`~/.interactloop/interactloop.db`, override with `INTERACTLOOP_HOME` or `--db`). Only the
LLM calls leave the device.

## Run it

```bash
pip install -e ".[agent,app]"               # agent-harness + FastAPI/uvicorn + AG-UI
interactloop serve                          # auto-detects an LLM via agent-harness
interactloop serve --provider claude-code   # or anthropic | openai | openai-codex
```

Open http://127.0.0.1:8765.

### Looking things up

Answers can use the web, with every source shown and every `[n]` in the text linking to it.
Nothing leaves your machine for this unless one of these applies:

- **Links you paste are read.** The page is fetched (http/https only, size-capped) and
  given to the model. No key needed.
- **Going deeper reads the articles.** A first answer works from search results (headlines
  and snippets), so it stays quick. "Go deeper" on an item opens the pages that item cites
  (two at most) and answers from their full text.
- **Questions about data follow links.** "Chart payrolls from FRED", "fetch the data and
  plot it": the lookup agent searches, reads the best result and follows its links (a "View
  all" table, a CSV download) to the actual numbers, then the answer charts them. It opens
  only links it was shown (in results, on pages it read, in your question, or cited by an
  earlier answer in the conversation), never this machine or your local network, at most 4
  pages. The answer gets a page's whole text (up to 32,000 characters; past that, its start
  and the parts about what's being looked for); a table keeps its header and newest rows.
  Figures show as their caption, and the agent can look at one (an architecture diagram, a
  chart) when the answer is in the picture: at most 2 images a question, 5 MB each. It searches with the names
  you used, even ones newer than the model.
- **A browser, if you want one,** reads pages that JavaScript builds (dashboards, app-like
  sites), which a plain download sees almost empty. It's only used when a download comes back
  nearly empty, and only navigates and reads (no clicks, typing or downloads):

  ```toml
  [search.browser]
  mcp = "npx @playwright/mcp --headless --isolated"   # a throwaway profile: no cookies
  ```
- **The model's own search** is used when it has one: Anthropic models (`anthropic`,
  `claude-code`) with agent-harness 0.15 or later. Billed by Anthropic per search.
- **Search sources you configure** are used by any other model, through a lookup agent (an
  agent-harness agent, on a small model when there is one) with two tools: `search` (your
  sources; MCP servers connect through the harness's MCP client) and `read_page` (a page and
  its links), plus the folder tools when a folder is open. It decides for itself whether a question needs the web: most don't, and are
  answered after one quick step. What it read is numbered for the answer, and only numbers
  that match a real source are kept, so links are never invented. A source that fails is
  reported to the model, not to you as an error; if the lookup itself fails, the answer
  says so.

With no config file, there are no search sources: only pasted links and the model's own
search. Add sources in `~/.interactloop/config.toml`:

```toml
[search]
mode = "auto"         # auto: search when a question needs it | off
builtin = true        # the model's own search, when it has one
max_searches = 5      # at most, per answer (a query sent to two sources counts once)
fetch = true          # read pasted links
cache_minutes = 60    # reuse a search's results this long, kept in the app's SQLite file (0: never)

[[search.sources]]    # any MCP server with a search tool (pip install -e ".[search]")
name = "linkup"
when = "fallback"     # paid: only when no free source fits, or the one picked finds nothing
mcp = "https://mcp.linkup.so/mcp"            # an https:// URL, or a command to run
headers = { Authorization = "Bearer $LINKUP_API_KEY" }
tool = "linkup-search"

[[search.sources]]    # built in, free, no key: wikipedia | hackernews | stackexchange | arxiv | gdelt
name = "wikipedia"
kind = "wikipedia"

[[search.sources]]
name = "hackernews"
kind = "hackernews"
```

`gdelt` (worldwide news, free) is available but slow: about 10 seconds per search, and
rate-limited. Without it, news questions go to your `fallback` source.

Searching is done by a **search agent** on a small model (`model = "auto"`: Haiku 5.5 with
Anthropic providers; set `model` under `[search]` to any `"<provider>:<model>"` for others,
or `"same"`). It decides whether a question needs a search at all (most don't), sends each
query to the source that fits, reads the results and pages, and hands the answering model
short facts with their source numbers instead of the raw text. If something is missing it
searches once more, within `max_searches`. Configured sources are used instead of the
model's own search.

The search agent sends each query to the source that fits it (news, background, tech,
programming, papers); `when = "fallback"` sources are used only for anything else, or when
the free source picked finds nothing. MCP sources can say what they're for with `about`.

Keys never go in the file: `$NAME` in `headers`, `env` or the command is read from the
environment at startup, and a source whose variable isn't set is skipped with a note.

- `--search-source NAME` uses only that source for one run (repeatable).
- `--no-web-search` turns all of it off, link reading included.
- The **Web** button by the input turns it off for one conversation.

The model is always told today's date.

### Remembering across conversations

Each answer names the ideas it explained ("compound interest", "TCP handshake"), and those
are kept, with when and in which conversation. A later question in another conversation that
builds on them ("what's the rule of 72?") gets them as background, so the answer can skip
what you've already been walked through and point back to it ("like the compounding chart
in *Mortgage math*"). It only ever says an idea *came up*, never that you know it: there are
no quizzes, so it can't know that.

```bash
pip install -e ".[memory]"     # match ideas by meaning (else: by exact name only)
```

- **Two layers.** What happened is an append-only log: the idea, the conversation, where in
  it, and whether you opened it or went deeper. What goes into a prompt is derived from that
  log when asked (at most 5 ideas that bear on the question), never old transcripts.
- **One name per idea.** "Compounding" and "compound interest" are the same idea; "simple
  interest" is not. A local embedding model (`Qwen/Qwen3-Embedding-0.6B`, run on your
  machine) finds the nearest known idea; a very close one is the same, a middling one is
  decided once by the small model and remembered as an alias. `--embedder all-MiniLM-L6-v2`
  is smaller (90 MB) but misses leaps like "rule of 72" → compound interest.
- **You can see it.** An answer that builds on earlier ideas says so under it: *Builds on:
  compound interest · Mortgage math · 3 Dec*, and each opens that conversation at the spot
  where it came up. × on one forgets the idea, so later answers won't build on it.
- **Search finds conversations by what they explained.** The search box in the sidebar
  matches titles as you type, and ideas by name or meaning: "how money doubles" finds the
  conversation that explained the rule of 72, with a link to the spot.
- **The Map shows what you explored.** It opens on this conversation's questions and the
  follow-ups asked inside each answer, and a click jumps there. With the memory, *All ideas*
  groups every idea into topics: the answer that explains an idea names its broad subject,
  and older ideas are grouped by meaning, all on this machine. A topic, an idea or a search
  opens a timeline, newest first, of where it was explained, opened or gone deeper into,
  each step quoting what the answer said there and linking to that spot.
- **Ask about earlier conversations.** "What did we say about compound interest last week?"
  looks back, on this machine and with no extra model call: the dates ("last week",
  "yesterday", "3 days ago") and what it's about are read from the question, places are
  found by idea, title or date, and the answer cites them; a citation opens that
  conversation at the spot. Only a question that refers back ("what did we…", "remind me")
  looks back. When the lookup agent runs anyway (web or folder on), it can recall too.
- **Deleting a conversation forgets what it taught**, at once (and undo brings it back).
- **All of it stays in the same SQLite file.** `--no-memory` turns it off.

### Looking at your files

Start it inside a project and answers can look through that folder:

```bash
cd ~/dev/myproject && interactloop serve     # or: interactloop serve --root ~/dev/myproject
```

Ask "how does auth work here?" or "explore this" and the lookup agent looks through the folder
before the answer, with three read-only tools (`grep`, `glob`, `read_file`). It's the same
agent that searches the web, so one question can use both: "is our auth library affected by
the new CVE?" finds the version here, then searches for it (queries carry names and versions,
never your code). The answer cites the lines it read (`src/auth.py:10-60`), and a citation
opens the file at those lines. Questions that aren't about the folder ("what's a mutex?")
don't read anything.

**Commands are yours to run.** Start a message with `!` and it runs in the folder:

```
! git log --oneline -10
! pytest tests/test_auth.py -x
```

The output shows as a terminal block, then the answer explains it (citing it as [1], which
jumps to the block). Follow-up questions can refer to it. The agent never runs commands
itself: when one would help, the answer suggests it as a chip, and clicking it only puts
`! command` in the input box for you to read, edit, and send. So nothing in your files can
get a command run, and nothing runs that you didn't type or send.

- `grep`, `glob` and `read` stay inside the folder: `..` and symlinks out are refused.
  Commands run in the folder, without input, stop after 30s, and stop when you press Stop.
- Skips what git ignores (or the usual build and dependency folders outside git), `.env`
  files, keys and certificates, credential files, `*.local.*`, binaries and files over 512 KB.
- Never your home folder or `/` by default: started there, it reads no files (and runs no
  commands) unless you name a folder with `--root`. `--no-files` turns both off; the folder
  button by the composer turns them off for one conversation.
- The server only answers requests addressed to this machine (127.0.0.1 / localhost), and
  refuses changes posted from another site's page, so a web page can't run commands here.
- What it reads is sent to your model provider with the question, like everything else in
  the conversation.

## How it works

| Piece | What it does |
|---|---|
| `views.py` | The fixed view catalog — `steps`, `timeline`, `compare`, `tree`, `chart`, `scatter`, `share`, `whatif`, `diagram`, `roundup`, `cards`, and `panels` (2-3 of them together) — and strict validation. The model fills a view; it never invents layout. What-if formulas are a whitelisted arithmetic expression, checked over every slider's full range. |
| `web/src/lib/mermaid.ts` | Diagram JSON → Mermaid source. The model never writes Mermaid; ids and escaping are ours, so diagrams can't fail to parse. Mermaid and KaTeX load only when an answer needs them. |
| `web/src/lib/walk.ts`, `views/Walk.tsx` | A diagram's `walk` played as an animation: each step lights a node or group, a dot runs along the arrow, the note says what happens; a repeated block plays its passes (all up to 3, else the first two and the last). |
| `llm/responder.py` | One call per turn. The model writes the line, a marker, then the view JSON; the line streams token by token, the view is validated, and a bad view gets one repair call (the line on screen is kept). |
| `conversation.py` | The loop, spoken as [AG-UI](https://docs.ag-ui.com) events. Thread state is `{"turns": [...], "opened": [...]}`; a run streams `TEXT_MESSAGE_*` for the line and `STATE_DELTA` (JSON Patch) for the view. A question about an item appends to that item's own list (`/turns/0/view/items/2/more/0`), so each item is a small nested thread. Recent turns (as outlines) and the items you opened go into each prompt. |
| `app/server.py` | `POST /api/agent` takes an AG-UI `RunAgentInput` and streams SSE. Any AG-UI client can drive it. `/api/threads` lists, reads, renames (`PATCH`) and deletes conversations; a delete can be undone (`POST …/restore`) for 60 s, then it's purged from the database. |
| `web/` | The page: React + TypeScript (Vite), talking to the server through `@ag-ui/client`'s `HttpAgent`. One component per view type, charts with hover and a table view, sliders that recompute locally, per-item ask boxes, select-to-explain, stop, thread history. Built into `interactloop/app/static/` and committed, so running the app needs no Node. |

`forwardedProps.action` picks what a run does: `ask` (the last user message), `deeper`
(`path` of a tappable item, optional `question`; none means "go deeper"), or `explain` (`text` the person selected, `path` for context).

`memory.py` keeps ideas across conversations, through the concept registry in `knowledge/`.
`recall.py` finds what earlier conversations said: for a question that refers back, and for the lookup agent's `recall` tool.
`learner/` (an evidence log with Beta beliefs, for mastery) is kept as a library; the loop
doesn't use it: without quizzes there's no evidence of mastery.

## Develop

```bash
pip install -e ".[dev]"
pytest                                  # + tests/test_e2e.py if playwright and Chrome are installed
ruff check . && ruff format --check .

cd web && npm install
npm run dev        # hot-reloading page on :5173, API proxied to `interactloop serve` on :8765
npm test           # vitest
npm run build      # rebuild interactloop/app/static/ — commit it (CI checks it's current)
```

## Design rules

1. **Talk by default, show when it helps.** A view only when the answer has a shape; it's
   for exploring, not decoration. Never force a reply into one.
2. **Small catalog, the LLM fills it.** Layout is never generated; every view is validated.
3. **Depth grows where it was asked.** Questions about an item nest under it, not at the bottom.
4. **Interest is a quiet signal.** What someone opens shapes the next answer; no quizzes, no scores.

## Next

- [x] Use interaction history across conversations ("you've already explored compounding")
      via the concept registry
- [x] Ask about past conversations ("what did we say about X last week?"): a `recall` tool
      for the lookup agent
- [x] See what you've explored: the Map (this conversation's questions, ideas in topics,
      an idea's trail, a search over time)
- [ ] Forget an idea from the Map (today only × on a *Builds on* chip)
- [ ] Per-item sources (citations are kept per answer today)
- [x] Scatter, and a broad tree drawn as a map
- [ ] Labeled picture, on figures from pages it looked up
- [ ] Recall study vs a plain-text answer (does exploring beat reading?)
