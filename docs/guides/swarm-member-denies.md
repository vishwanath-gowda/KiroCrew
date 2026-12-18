# Swarm member and worker denies

A Swarm mode run under YOLO or Trust all answers its members' tool asks with no
person. To keep a command or tool refused there anyway, install a governance
profile (Level 2) bound to the agent that runs the call. A profile deny refuses the
call at the tool gate before any grant is asked, and no approval mode, Trust row or
deny-override card can answer it. A custom row in the denied-commands list does not
give that: a live YOLO answers its override card (`dashboard/grant_answers.py`).

The examples in [swarm-denies/](swarm-denies/) are tested as shipped
(`test/test_swarm_member_denies.py`). Copy them, replace the example values with
your own, and put the files in the data home's `profiles/` folder
(`~/.kiro/crew/profiles/` by default). The profile store reloads on change, so no
restart is needed.

| File | Binds | Refuses |
|---|---|---|
| `swarm-member-open.json` | `kirocrew-swarm-member-open` | Production names in any shell command, the production write tool by name on any server, and the write tools of the chat, mail, document, code-review and ticket servers. Also the code-review and wiki CLIs' write commands. |
| `swarm-member-read.json` | `kirocrew-swarm-member-read` (the read-only member and the research-mode checker) | The same. The read-only member has no shell or person server today, so this file only keeps the rule if that changes. |
| `worker.json` | `kirocrew-worker` | Production names and the production write tool only. Workers do the chat, mail and file work, so their write tools stay allowed. This binds every `kirocrew-worker` on the host, Conductor mode's included. |

What to replace:

- `Example-Prod-Profile` and `111122223333`: the production AWS profile name and
  account id. A command that names either is refused, whatever the tool (`aws`,
  your credential helper, an environment assignment).
- `ada credentials update`: a credential command no member should run. Keep or
  replace it with yours.
- `example_prod_write_tool`: an MCP tool that writes to production. The `tools`
  rule matches it by name on any server; the `commands` rule catches a script that
  names it.
- `@slack/...`, `@mail/...`, `@docs/...`, `@code-review/...`, `@tickets/...`: each
  `@server/tool` your person servers expose that writes (post, edit, send, draft,
  upload, comment, create, update, delete). Use the server names from your
  `mcp.json`. A whole server written `@server` refuses all its tools, reads
  included, so list the write tools one by one.
- `cr`, `raw write`, `raw delete` and the other `raw` rows: the code-review and
  wiki CLIs' writes. Drop them if you use other CLIs.

How the rules read a command: `commands` patterns are case-sensitive globs on the
command text. `"command_chains": "each"` also asks every command of a chain, so
`git status && cr --parent HEAD^` meets `cr *`. A pattern written `*name*` matches
anywhere in the command.

What this does not cover: a tool that reaches production with no production name
in its arguments (a default profile set on the host, say). Keep the production
profile out of the member's environment for that.
