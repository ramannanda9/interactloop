# interactloop

Talk to an LLM without getting a wall of text back. When an answer has a shape, it comes as
**a short line plus something you can explore**: steps to tap through, a comparison table,
a chart, a timeline, a tree of parts, a diagram (flowchart, sequence of messages, state
machine), or sliders to play "what if". Formulas render as math. When talking is enough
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

**Web search.** With an Anthropic model (`anthropic` or `claude-code`) and agent-harness
0.15 or later, the model can search the web when a question needs current information
(news, prices, "this week"). The page shows what it's searching for, and every
search-backed answer lists the sources its text cited. Each search is billed by
Anthropic, and an answer can run up to 3 of them. Turn it off with
`--no-web-search`. The model is always told today's date.

## How it works

| Piece | What it does |
|---|---|
| `views.py` | The fixed view catalog — `steps`, `timeline`, `compare`, `tree`, `chart`, `whatif`, `diagram`, `cards` — and strict validation. The model fills a view; it never invents layout. What-if formulas are a whitelisted arithmetic expression, checked over every slider's full range. |
| `web/src/lib/mermaid.ts` | Diagram JSON → Mermaid source. The model never writes Mermaid; ids and escaping are ours, so diagrams can't fail to parse. Mermaid and KaTeX load only when an answer needs them. |
| `llm/responder.py` | One call per turn. The model writes the line, a marker, then the view JSON; the line streams token by token, the view is validated, and a bad view gets one repair call (the line on screen is kept). |
| `conversation.py` | The loop, spoken as [AG-UI](https://docs.ag-ui.com) events. Thread state is `{"turns": [...], "opened": [...]}`; a run streams `TEXT_MESSAGE_*` for the line and `STATE_DELTA` (JSON Patch) for the view. A question about an item appends to that item's own list (`/turns/0/view/items/2/more/0`), so each item is a small nested thread. Recent turns (as outlines) and the items you opened go into each prompt. |
| `app/server.py` | `POST /api/agent` takes an AG-UI `RunAgentInput` and streams SSE. Any AG-UI client can drive it. `/api/threads` lists, reads, renames (`PATCH`) and deletes conversations; a delete can be undone (`POST …/restore`) for 60 s, then it's purged from the database. |
| `web/` | The page: React + TypeScript (Vite), talking to the server through `@ag-ui/client`'s `HttpAgent`. One component per view type, charts with hover and a table view, sliders that recompute locally, per-item ask boxes, select-to-explain, stop, thread history. Built into `interactloop/app/static/` and committed, so running the app needs no Node. |

`forwardedProps.action` picks what a run does: `ask` (the last user message), `deeper`
(`path` of a tappable item, optional `question`; none means "go deeper"), or `explain` (`text` the person selected, `path` for context).

`knowledge/` and `learner/` (concept registry, evidence log with Beta beliefs) are kept as
libraries for cross-conversation memory; the loop doesn't use them yet.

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

- [ ] Use interaction history across conversations ("you've already explored compounding")
      via the concept registry
- [ ] Per-item sources (citations are kept per answer today)
- [ ] Web search for OpenAI providers
- [ ] More views: labeled picture, map, scatter/area charts, wide tables
- [ ] Recall study vs a plain-text answer (does exploring beat reading?)
