# Swarm member and worker denies

A Swarm mode run under YOLO or Trust all answers its members' tool asks with no
person. To keep a command or tool refused there anyway, install a governance
profile (Level 2) bound to the agent that runs the call. A profile deny refuses the
call at the tool gate before any grant is asked, and no approval mode, Trust row or
deny-override card can answer it. A custom row in the denied-commands list does not
give that: a live YOLO answers its override card (`dashboard/grant_answers.py`).

**A swarm does not start without them.** Start, and a YOLO or Trust all auto-start,
are refused (`deny_profiles`) while no profile is bound to the member spec the run
opens or to `kirocrew-swarm-worker`, or while a bound profile still holds the
example values below.

The examples in [swarm-denies/](swarm-denies/) are tested as shipped
(`test/test_swarm_member_denies.py`). Copy them, replace the example values with
your own, and put the files in the data home's `profiles/` folder
(`~/.kiro/crew/profiles/` by default). The profile store reloads on change, so no
restart is needed.

| File | Binds | Refuses |
|---|---|---|
| `swarm-member-open.json` | `kirocrew-swarm-member-open` (and, copied by Kiro Crew, each run's own open member spec when its brief names `servers`) | Production names in any shell command, agent launchers and AWS credential files, the code-review and wiki CLIs' writes, the production write tool by name on any server, every MCP tool named like a write (`create_*`, `*_update`, `run_*`, ...; the shell's own tool id `run_command` on KAS is left to the command rules, so ordinary shell runs), and the listed write tools of the chat, mail, document, file-sharing, code-review, ticket, security and package servers. |
| `swarm-member-read.json` | `kirocrew-swarm-member-read` (the read-only member and the research-mode checker) | The same. |
| `swarm-worker.json` | `kirocrew-swarm-worker`, the spec a Swarm mode chat's `work_dispatch` opens | Production names, launchers and credential files, the production tool, every listed MCP write tool, and Kiro Crew's own tools that message, schedule or start another agent (`send_message`, `spawn_*`, `task_run`, `workflow_run`, cron, mate and chorus, `session_create` and `session_send`). The spec itself mounts no cron, mate, computer-use or chorus server, and is served only a read-only allowlist of `@kirocrew-core` tools (`memory_recall`, `resource_status`, `skill_search`, `skill_fetch`, `local_knowledge_search`, `search_chat_history`, `learn_list`, `knowledge_list_sources`): every other core tool, one added in a later release included, is refused, so lessons, pinned memory, knowledge documents, file sends, Slack edits, monitors and the browser are not reachable. A swarm worker writes files and runs commands, the code-review CLI included, but does not post, mail or share. It keeps `@kirocrew-work` to report. Conductor mode's `kirocrew-worker` is not bound and not changed. |

What to replace:

- `Example-Prod-Profile` and `111122223333`: the production AWS profile name and
  account id. The rules also match the two ends of the profile name in any case
  (`*[Ee]xample*[Pp]rofile*`) and the account id split in three, so quoting the
  name in parts, building it from a variable or writing it in lower case still
  meets a rule.
- `example-cred refresh`: a credential-refresh command no member should run.
  Replace it with yours.
- `example_prod_write_tool`: an MCP tool that writes to production. The `tools`
  rule matches it by name on any server; the `commands` rule catches a script
  command line that names it.
- `@slack/...`, `@mail/...`, `@docs/...`, `@files/...`, `@code-review/...`,
  `@tickets/...`, `@security/...`, `@packages/...`: use the server names from your
  `mcp.json`. A whole server written `@server` refuses all its tools, reads
  included, so list the write tools one by one. The verb rules in `tools` catch a
  write tool a new server adds, as long as its name says what it does.
- The `cr` and `raw` rows: the code-review and wiki CLIs' writes. Drop them if you
  use other CLIs.

How the rules read a call: `commands` patterns are case-sensitive globs on the
command text; `"command_chains": "each"` also asks every command of a chain, so
`git status && cr --parent HEAD^` meets `cr *`. `tools` patterns are
case-insensitive globs on the tool name and the call's title. The verb rules leave
out the forms that would hit a member's own tools (`fs_write`, `swarm_post`), and
they can refuse a read whose name contains a write verb (`ListPermits`); that errs
on the side of refusing.

A run whose brief names `servers` gets its own open member spec. Kiro Crew copies
`swarm-member-open.json` onto it at Start, at each member start and every ten
seconds while the run is live, so a tightened profile reaches that run's members too.

Agent launchers are matched behind the usual wrappers (`env`, `nohup`, `timeout`,
`sh -c '...'`, a backtick, `$(...)`, a tab): `kiro-cli` anywhere in the command, and
`kirocrew`, `claude` and `codex` as a word after a separator (a workspace path
containing `kirocrew-` is not a match). The rules err on refusing: a command that
only names `kiro-cli` (`grep kiro-cli x.log`, `ls ~/.kiro-cli`) or `q chat` is
refused too.

What this does not cover, and what the deployment must do:

- A script the member wrote and then runs (`bash step.sh`): the rules read the
  command line, not the file. The boundary for production is the credentials: run
  the gateway so a member's AWS config has no production profile (a separate
  `AWS_CONFIG_FILE` for the gateway's agents, or the `strict` sandbox tier with
  the tools' own launchers reaching AWS).
- A tool that reaches production with no production name in its arguments (a
  default profile set on the host). Same answer: keep the production profile out of
  the member's environment.
