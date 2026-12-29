---
paths:
  - "decks/**"
  - "anki_common/**"
---

# Touching the Anki collection

Facts and known hazards: `docs/ANKI_NOTES.md`. Refresh steps: `JEOPARDY_PREP_DECK.md`, "Safe live-refresh procedure".

- Trivia scripts write SQLite with Anki **closed**; language scripts use AnkiConnect with Anki **open**. Never kill Anki.
- Measure and rehearse on a scratch copy. With Anki open, copy `collection.anki2` and `-wal` together, then on the copy run `PRAGMA wal_checkpoint(TRUNCATE)` and `PRAGMA journal_mode=DELETE`, or the Anki-closed check rejects it.
- Going live needs the user's approval of that change, a uniquely named restore point, and a before/after check that review history and every field you did not mean to change are identical.
- A change to scores or tiers is quantified and approved first. Never run `study_optimizer.py` (rewrites ease) or `new_card_order.py` (rewrites new-card order) on the live collection unasked.
- Keep the collection under AnkiWeb's 314,572,800 bytes. It was 309,547,008 on 2026-12-29.
- Nothing fails silently: a missing input or an empty result stops the script with a plain message.
- A limit or cut-off comes from the data, a definition or the user. If a rule needs one the user has not given, ask.
