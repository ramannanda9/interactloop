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
