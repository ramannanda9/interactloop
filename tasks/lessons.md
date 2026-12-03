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
