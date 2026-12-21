# Workers in a Swarm mode chat

Read this before your first `work_dispatch`. It is the part of the worker procedure
a Swarm mode orchestrator needs, written for your own tools. You do not need any
other skill to dispatch a worker: if one did not load, dispatch anyway.

## Worker or swarm

Pick per piece of the goal, and say the pick with a one-line reason in your reply.

- **A worker** for a piece with one clear answer or one deliverable that one agent
  can produce: look something up, read or summarise named files, write a notes
  line, a count, a single edit, a post, a mail search.
- **A swarm** only when the piece gains from several independent views:
  contrasting ideas, an open design or research question, a decision that needs
  challenge or checking.
- **When unsure and the ask is small, use a worker.** A swarm costs several
  members' turns; a worker costs one session.
- **Neither** for a plain chat question you can answer from what you already have:
  answer it.

## 1. Open the ledger once

`work_ledger_record action=goal` with the goal in one or two sentences, once per
goal. Every later item lands on that ledger.

## 2. Dispatch

`work_dispatch` with:

- `title`: what the item delivers. On a planned goal it starts with the step id
  (`S2: ...`).
- `acceptance`: a bar `accept_eval` can assert:
  - `{"kind": "file", "path": "<absolute path>"}` for a file. Kiro Crew writes each
    Swarm worker's done report to `<notes_folder>/workers/<slug of its title>.md`;
    name that path for a worker whose result is its report. `swarm_status` names
    `notes_folder`.
  - `{"kind": "git_commit", ...}` or `{"kind": "pr_checks" | "pr_merged", ...}` for
    code.
  - `{"kind": "human_approval"}` only for a plan step marked `person: true`; any
    other is refused (`unplanned_person_gate`).
- `agent`:
  - `kirocrew-swarm-worker` for plain work (files, commands, lookups);
  - `kirocrew-swarm-poster` for one post to a destination the person listed in
    `notes/destinations.md`;
  - `kirocrew-swarm-mail-reader` for a mail search (metadata only).
- `seed`: what to do, what done looks like, where things are (real paths from
  `swarm_status`), and one budget line, e.g. "Budget: about 1 credit; stop and
  report when you reach it." For a file bar under `notes/workers/`, say "Kiro Crew
  writes the acceptance file from your done report; write no file yourself."

## 3. While it works

The gateway runs this chat's patrol and wakes you on every worker report. Never
arm a monitor yourself. On a wake, read `work_ledger_read` and `swarm_status` and
do the next step. A worker's `question` on a step with a fallback is answered by
Kiro Crew; otherwise answer it yourself with `session_send` (steer) when the goal
or the seed decides it, and ask the person only for what only they can give.

`session_send`, `session_read_message` and `session_close` reach only workers you
dispatched for this goal.

## 4. Done and close

A worker's `done` is a claim, never an acceptance. Run `accept_eval` on the item,
then close it with the verdict: `work_ledger_record action=decide` (accepted or
rejected, with the evidence `accept_eval` returned). A rejected item is re-dispatched
once with what was missing, or reported to the person. A worker whose report says
the effect did not happen (a refused post, `outcome: refused`) does not pass its
file bar; tell the person what it needs.

When every item of the goal is closed and no run is live, close the goal with
`swarm_status close_goal=<reason>`; Kiro Crew writes the final total.
