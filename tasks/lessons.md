# Lessons

## 2026-12-02 — Product framing: interaction loop, not learning loop
- **Mistake:** Read "not interactive / natural" as "make the tutor chattier" and planned
  more tutoring (intent routing to got-it/confused/quiz, paced checks). The user meant the
  product itself is mis-framed: it should be a new way to *interact with an LLM* (visual,
  explorable answers instead of a wall of text), not a tutoring/quiz loop.
- **Rule:** Before planning UX changes, restate the product's core interaction in one
  sentence and check it against the user's words ("interactloop" = interaction loop).
  Don't let existing code (quizzes, mastery, policy) define what the product is.
- **Rule:** Quizzes, calibration and mastery meters are opt-in extras at most; the default
  turn is ask → visual answer → poke at it → it goes deeper.

## 2026-12-02 — "Go deeper" was a button with no voice, and couldn't be undone
- **Mistake:** Shipped "go deeper" as a one-shot button (one nested answer per item, no way to
  say *what* you wanted to know), and forced expanded items open so they couldn't collapse.
  The browser check clicked through the happy path but never tried to collapse or ask.
- **Rule:** Every interaction must also accept the person's own words: a tap is a shortcut
  for a question, not a replacement for one. Things that open must close.
- **Rule:** Browser checks should exercise the reverse of each action (collapse, reload) and the
  typed variant of each shortcut, not only the click path.

## 2026-12-03 — A mandatory view turned every reply into boxes
- **Mistake:** Required a view on every answer, so "8 isn't prime" became five cards and a
  code correction became a steps list. That's still a wall of text, only boxed. The model
  also saw only labels from earlier turns, never the code itself, so it couldn't fix that code.
- **Rule:** Structure is chosen per reply, never forced. Conversation (corrections,
  clarifications, short facts) stays conversation; a view earns its place by showing a shape.
- **Rule:** The model must see whatever it may be asked to change (full recent code, not an
  outline), and a fix should show up *against* the original, not as a new artifact.

## 2026-12-03 — Sentence quotas made the text unnatural
- **Mistake:** Kept "1-2 sentences with a view / 1-3 without" from when the text was a caption,
  plus a 1500-char cut. "Not a wall of text" became "barely any text", so explanations that
  needed room were cramped or clipped.
- **Rule:** Don't legislate length with counts. State the principle (answer first, as long as
  needed, no padding, don't narrate the view) and let the question set the length. Hard
  caps are safety bounds only, and they cut at a sentence, never mid-word.

## 2026-12-03 — Built web search around one provider's feature
- **Mistake:** Went straight to Anthropic's server-side search and a harness change, without
  listing what the harness already offers (MCP tools, http_fetch, a text-based tool loop) or
  asking which providers must work. Result: search only for Anthropic, and a proposed
  fallback that needed one vendor's API key (Brave).
- **Rule:** For any capability, start from "works with every model the harness can drive";
  a provider-native feature is an optimization layered on top, never the foundation.
- **Rule:** Before extending a dependency, list what it already does and put those options
  in front of the user with trade-offs.
- **Rule:** Defaults must not require a specific vendor account; make sources pluggable
  (MCP) and say plainly when a keyless default is fragile.

## 2026-12-03 — Defaults and precedence still favored one provider
- **Mistake:** After making search sources pluggable, I still (a) let Anthropic's built-in
  search take priority over sources the user had configured, so Linkup would never have run
  on `claude-code`, and (b) described the cheaper search model as "Haiku" before the setting
  could name a model on any provider. The user had to ask "only for anthropic? make it generic".
- **Rule:** What the user configured beats what a provider offers by default. Check every
  precedence rule against "would the user's explicit choice actually run?"
- **Rule:** A model choice is always `provider:model` (or "same"); provider-specific
  defaults are only a convenience for "auto", and never guessed for providers whose model
  names I can't verify.
- **Rule:** When a real-model check "finds nothing", suspect the check script before the app
  (a swallowed error looked like "no search needed").

## 2026-12-03 — Pitched a library feature without reading it
- **Mistake:** Arguing for moving the files agent onto agent-harness, I said it would gain
  "native tool calls". The harness ReAct loop is JSON in text, the same as my own loop; I
  only found out after reading `agents/base.py`. Its approval gate was also terminal-only.
- **Rule:** Before recommending a library or runtime for a capability, read the code path
  that provides it (a grep is enough) and cite where. "It probably does X" is not a reason.
- **Rule:** When reusing someone's saved permissions (harness allow rules), check how they
  match before trusting them: first-word matching let `git log; rm -rf ~` through.

## Agent decisions go through harness tools, not hand-rolled JSON calls (Dec 2026)
- **What happened:** "Should we search?" was a separate planner call that replied in JSON;
  when the JSON broke, the code treated it as "don't search", so the answer claimed no web
  access. I patched the planner's prompt twice before the user pointed out that tools
  belong in agent-harness.
- **Rule:** When a model has to decide whether and how to use a capability, give it the
  capability as a harness tool inside the agent loop. Don't put a separate classifier call
  in front of it.
- **Rule:** A failed decision step must surface ("the lookup failed"), never default
  silently to doing nothing.
- **Rule:** When a replay fails, check the raw model reply (`RAW: None`) before tuning
  prompts.

## Moving code means reviewing it, not carrying it over (Dec 2026)
- Mistake: moved agent-harness's embedders into their own module and kept `MockEmbedder` /
  `DIM_MOCK` as public library code. The user asked why a mock lives in source. Worse, the
  LanceDB store silently defaulted to it, so a store without an embedder "worked" and
  returned random matches.
- Rule: when moving or re-exporting code, check each piece still belongs. Test doubles go in
  tests; a library default must never be a fake that fails silently: require the argument.

## Measure on the task the feature does, not a nearby one (Dec 2026)
- Mistake: recommended MiniLM after testing "same concept vs related" pairs, where models
  barely differ. The feature's main lookup is question → concepts seen before, where Qwen3
  found 11/11 against MiniLM's 9/11 and scored the leaps ("rule of 72" → compound interest)
  0.64 vs 0.13. Recommendation reversed after measuring the real lookup.
- Rule: before picking a model or threshold, test it on the exact call the product makes
  (same inputs, same direction, same prompt), and set cutoffs per model from that data.

## Every screen needs a job someone comes to do (Dec 2026)
- Mistake: built "What it remembers" as a flat list of every idea, newest first. It answered
  "what's in memory?", which nobody asks, and grew by 1-4 rows per answer with no way to find
  anything. The user found it weird. Replaced with forget on the "Builds on" chip (control
  where memory is used) and sidebar search by idea (finding a conversation again).
- Rule: before adding a view, name the task a person comes to it for, and check it still
  works at 100x the data. Show data where it's acted on, not in a separate inventory.

## Only run the formatter the project configures (Dec 2026)
- Mistake: twice ran a formatter the repo doesn't pin (a newer ruff in agent-harness,
  `npx prettier` in web/), which rewrote whole files; caught by the diff size, reverted.
- Rule: use the project's own lint/format commands (CI, package.json, pre-commit). Check
  `git diff --stat` after any formatter; a diff far bigger than the edit means revert.

## The user's running server serves the web page from my working tree
`interactloop serve` reads `interactloop/app/static/` from the repo folder on every load. Checking out a
branch cut before a merged PR swapped in an older bundle, and the user's page went blank on a
conversation that used a newer view (panels).
- Branch from the current main after a PR merges; when stacking on an open PR, merge main into it first.
- Before leaving a branch checked out, ask: does its static bundle render everything already saved?

## An effect that scrolls must scroll only on the change it's for
- The walk's "keep the lit shape on screen" effect also re-ran on every conversation update
  (each server snapshot is a new `view` object), so after one step every later answer yanked
  the page back up to the diagram.
- Rule: any `scrollIntoView` in an effect is guarded by "did the thing I scroll for actually
  change" (compare to a ref), never by the effect's deps alone. Test it in e2e: scroll to the
  bottom, cause updates, assert scrollTop never went down.

## Check live state before reporting status
- Said agent-harness PR #81 was "still open" from memory of the session; the user had already merged and released it.
- Rule: before stating whether a PR is open/merged or a release exists, run `gh pr view` / `gh release list`. Never report status from conversation memory.

## Build the scope the person asked for, not the easiest slice of it
- Asked for a graph of "what we explored … question x over time" right after talking about
  ideas across chats; built a Map of the open conversation only, and offered the
  cross-conversation map as a later extra on a new branch. The user meant across
  conversations all along.
- Rule: when a request could be one conversation or all of them, look at what the
  conversation was about just before (here: memory across chats) and take the wider
  reading, or ask in one line before building. Never ship the narrow slice as the feature.

## A word in an answer is not the idea being explored there
- Topic steps linked any answer that used the word ("MoE" inside a fine-tuning answer);
  then showed the idea's model-written summary as if it were a quote from the answer.
- Rule: a place counts only where memory recorded the idea as explained or gone deeper
  into. Show the answer's own sentence and link to it; a summary is labeled as a summary.

## Test new reply fields through a real reply, not by calling the store directly
- `aka` was tested via `record()`; the reply validator (`views._concepts`) dropped it, so
  it never reached memory from real answers.
- Rule: a field the model returns is tested end to end through a reply.

## CI installs only [dev]: optional imports need to be there too
- Grouping used numpy (brought by [memory]); passed locally, failed in CI where the
  fallback ran.
- Rule: when code imports something optional, make sure [dev] installs it, or the tests
  exercise only the fallback.

## Prefer local and offline; group before listing
- A flat list of 70 ideas read as noise; a conversations map was unwanted. The user wants
  the overview to work without internet and without extra LLM calls.
- Rule: summarize large lists into groups; get labels from the call already being made,
  never a new one.

## Cutting one view is not cutting its neighbour
- "No conversations tab" meant the all-conversations map; I also lost the open
  conversation's question tree, so the Map only listed ideas.
- Rule: when the user drops a view, remove exactly that one, and say which nearby views
  stay or go before removing them.

## Fix a general prompt with a general rule, not a topic's name
- The model overused a roundup's larger first item, so I wrote "only for the news"; then
  proposed a news-only freshness cutoff. The user: "are we making news specific prompts, if
  not then why hardcode?"
- Rule: a prompt rule names the property that matters (how fresh the question needs it, how
  many subjects it covers); a topic appears only as an example. If the general wording
  doesn't work in real runs, drop the feature rather than special-case a topic.

## Nested formats need a parser, not another regex
- One regex for one flat thing (`[2]`) is fine. When formats can sit inside each other (bold
  in a list item, with code in it), use an established parser with our own rules added.
- Trigger: about to add a pattern that has to repeat or skip around another pattern.
- When text looks wrong on the page, check what was saved too: the display fix alone would
  have missed that saving removed the line breaks of lists.
