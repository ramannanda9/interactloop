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
