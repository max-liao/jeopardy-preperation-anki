# Jeopardy Preparation & Language Decks — Claude Code Guide

## Documentation & File Naming

- **README.md** exists only at the repo root. All other documentation must use descriptive filenames (e.g., `TRIVIA_DECKS.md`, `LANGUAGE_DECKS.md`, `JEOPARDY_PREP_DECK.md`). This holds for all future `.md` files — no generic `README.md` in subdirectories.

## Python

- **PDM only** for dependencies (`pdm install` / `pdm add` / `pdm remove`); `pdm.lock` is canonical; use the PDM-managed `.venv`.
- **Ruff is the only linter/formatter** (`pdm run ruff check .`, `pdm run ruff format .`) — no black, no isort.
- **Pyright must report 0 errors** (`npx --yes pyright`) before finishing any Python change. Config is `pyrightconfig.json`; never delete the `sys.path.insert` calls its `extraPaths` mirrors.

## Git Operations

- **NEVER commit or push without explicit user authorization** — this is non-negotiable for any agent or automated process.

## Read before working in an area

- Any code change: `coding-requirements.md`.
- Anki collection facts and hazards: `docs/ANKI_NOTES.md`; live-write rules load from `.claude/rules/anki-collection.md`.
- Jeopardy: `decks/trivia/jeopardy/JEOPARDY_PREP_DECK.md`. Language decks: `decks/language/LANGUAGE_DECKS.md`.
- Parallel sessions, prompts and thread files: `docs/SESSION_WORKFLOW.md`.

## Threads

- A prompt starting `THREAD: J## - <name>` sets the session's id: every message starts `J## -`. Claim ids with the command in `docs/SESSION_WORKFLOW.md`, never by eye.
- Before starting work, check `threads/ROSTER.md` and `ListAgents` for a thread that already owns it.
- Show the user only prompts that can start now. The rest get an id, a saved prompt and a `WAIT:` line.
- One thread writes to the live collection at a time, after the user approves that change.
- Findings go into the area's doc in the same turn as the result.

## Decisions and models

- Ask one decision at a time through `AskUserQuestion`, recommended option first.
- Every inquiry starts on haiku at low effort and stays there until the prompt is ready; the work then runs in a new session on the one model and effort the prompt names. A session over its level says so and stops.
- Every Agent call and Workflow `agent()` names its `model`: haiku for fixed-answer work, sonnet for bounded judgment, opus for hard calls, fable above opus.
