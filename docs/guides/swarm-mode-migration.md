# Moving a running operator onto Swarm mode

How to move an existing agent operator (a Conductor chat or another swarm tool that
posts reports, answers a chat channel and submits runs) onto a Swarm mode chat
without a double reply or a double submit.

## The rule: one writer, one submitter, the old side paused first

At every moment exactly one side may post to the channel and exactly one side may
submit a run. The old side is paused before the new side is turned on, never the
other way round, and the two are never on together.

1. **Run from a pinned install, not a working tree.** The gateway that runs the
   operator runs a build installed from a reviewed commit, with its own data home
   and port. A tree someone is editing is for tests on another port only.
2. **Install the deny profiles** (`swarm-member-denies.md`) with your own values,
   and check them with a member-shaped call before the first run. Start refuses
   without them. Then make the credential boundary real: the gateway's agents must
   run with an AWS config that holds no production profile (a separate
   `AWS_CONFIG_FILE` for the gateway, or the strict sandbox tier), because the
   command rules do not read a script a member writes and runs.
3. **Pause the old side's automation.** Pause its daily wake, its channel
   responder and its mail check (`kirocrew cron pause <id>` on the host that owns
   them), note the job ids, and record a cutover line in your decision log. Leave
   runs already in flight alone and let them finish; do not stop shared daemons.
4. **Carry the run names over.** Run names are unique on one host. Give the new
   orchestrator the names the old side already used (its decision log, its run
   folders) in its first message, so it does not reuse one. A name already
   submitted elsewhere is never submitted again.
5. **Turn on one responder.** Adopt or re-create the channel responder as exactly
   one scheduled worker on the new host, and check the cron list on both hosts:
   one responder active, the old one paused. Keep the responder's "already
   replied" check (a reaction or a thread marker), so a restart cannot reply twice.
6. **Make the first wake by hand.** Have the orchestrator add its daily wake with
   `cron_add`, trigger it once, read the reply in the Swarm chat, and only then
   leave it on its schedule. Leave YOLO auto-start off until one run has gone end
   to end with a person pressing Start.
7. **Keep a rollback for a day.** To roll back, pause the new side's wake and
   responder first, then resume the old side's. Both sets are never on at once.

## Ceilings, folders and names across chats

- The daily credit ceiling (`agent.swarm_daily_credit_ceiling`) is per Swarm mode
  chat. A second Swarm chat (the cutover chat, a fork) gets its own. Run the
  operator from one chat, or lower each chat's ceiling so their sum is the day's
  limit.
- Run folders outlive the chat. Deleting the chat deletes its boards, but each
  ended run's folder keeps `run.json` and `board.jsonl` (a copy of the board). The
  Swarm panel's Purge removes ended runs' folders while the chat exists; after a
  delete, remove them by hand from the workspace's `swarm-runs/` folder.
- Run names stay taken after a chat is deleted (`swarms/names.json`).

## What Kiro Crew enforces and what it does not

Kiro Crew refuses a reused run name on the host, a run past the chat's daily credit
ceiling, and a Start without the deny profiles. It does not know about another
host or another tool: the pause-first order, the responder count and the names
carried over are the operator's to keep.
