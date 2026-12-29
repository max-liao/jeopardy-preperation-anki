# Session workflow

For running a few sessions side by side. A single small task needs none of this.

## Threads

- Ids are `J1`, `J2`, … A prompt starts `THREAD: J2 - <short name>`, and that session starts every message with `J2 -`.
- Claim an id from the repo root with this command, never by eye:

  ```bash
  flock -x threads/.claim.lock bash -c 'l=threads/.claimed-ids; n=$({ echo 0; cat $l; ls threads | sed -n "s/^J\([0-9][0-9]*\)$/\1/p"; } | sort -n | tail -1); n=$((n+1)); mkdir "threads/J$n" && echo $n >>$l && echo "claimed J$n"'
  ```

- `threads/` is gitignored. `ROSTER.md` lists each open thread, what it waits for and the files it owns. `J##/PROMPT.md` is its prompt; `J##/NOTES.md` is its state.
- Before starting work, check the roster and `ListAgents` so two sessions never do the same job.
- When a thread is done and its findings are in the docs, delete its folder and roster row.

## Prompts

- Show the user only prompts that can start now. A blocked one gets an id, a saved prompt and a `WAIT: <what must happen first>` line in its notes, and is named in one line.
- When a thread finishes, it checks whether that unblocks another. If so, it updates that prompt and shows it.
- One fenced block (four backticks) per prompt, with one line above it naming one model and effort.
- Say what to read, the goal, the files owned, how to check the result and where to stop for approval.

## Side by side and going live

- Shared files are changed with small edits, never rewritten whole.
- One thread writes to the collection at a time, after the user approves that change. Rules: `.claude/rules/anki-collection.md`.
- Combine changes that need a rescore into one refresh, since each one means another AnkiWeb upload. Change card order last.
