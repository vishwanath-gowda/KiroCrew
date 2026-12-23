/** Swarm mode's board as `GET /api/chat/slots/{slot}/swarm` answers it
 *  (`swarm_board.board_view` plus the runtime's spend). */
export interface SwarmSlot {
  slot: string
  role: 'member' | 'checker'
  state: string
  session: string
  attempts: number
  replaced: boolean
  reason: string
  dispatch_note?: string
  /** Set while the member waits on a person's approval card. */
  approval_wait?: { since: number; approval_id: string }
  interrupted: { attempt: string; title: string }[]
  /** The dispatch title (the member chat's name). */
  title?: string
  /** The name the member chose on joining (the slot id stays its key). */
  name?: string
  /** The member's own folder (its working directory). */
  folder?: string
  /** The model its session runs on ("" = the gateway default). */
  model?: string
  /** Its board writes: count, and the last one's time and kind. */
  writes?: number
  last_at?: number
  last_kind?: string
}
/** One board message: `who` is the display name, `slot` the writer id it was posted as. */
export interface SwarmPost { seq: number; who: string; text: string; at?: number | null; slot?: string }
export interface SwarmThread { thread: string; title: string; posts: SwarmPost[] }
export interface SwarmFindingVersion { version: number; who: string; text: string; sources: string[]; seq: number }
export interface SwarmFinding { finding: string; versions: SwarmFindingVersion[]; latest: SwarmFindingVersion | null }
export interface SwarmProposal {
  proposal: string; by: string; text: string; cites: Record<string, number>; status: string
  endorsed_by: string[]; open_challenges: { by: string; reason: string }[]; live_voters: string[]
  need_majority: number; need_quiet: number; quiet_deadline: number; stale_cites: string[]; verdict: string; follows?: Record<string, number>; counted_endorsers?: string[]; lapsed_challenges?: { by: string; reason: string }[]
  /** True on the proposal whose acceptance ended the run (listed first). */
  ended_run?: boolean
}
/** One run of the chat, for the Runs tab. */
export interface SwarmRun {
  run: number; name?: string; state: string; objective?: string; started_at?: number | null
  outcome?: { kind?: string; reason?: string; proposal?: string | null }; spend?: number | null
  /** That run's members (slot, state, session), for Agents' other-run groups. */
  members?: { slot: string; state: string; session: string; role: string; name?: string }[]
}
/** One worker item from the orchestrator's own work ledger. */
export interface SwarmWorker {
  item_id: string; title: string; state: string; status: string; summary: string
  session: string; last_report_at?: string | null; spend?: number | null
}
export interface SwarmBrief {
  objective: string; done_when: string; style: 'free' | 'research'; style_reason: string
  members_at_start: number; member_cap: number; time_limit_min: number; budget_credits: number | null; pre_approved_raise?: number
  memory: string; tools: string; quiet_secs: number; max_checks: number; check_limit_min: number
  model?: string; member_models?: string[]; name?: string
  /** Block AWS access for this run's members (default off: AWS open, production denied). */
  block_aws?: boolean; inputs?: string[]
}
export interface SwarmBoard {
  exists: boolean
  state: string
  error?: string
  brief?: SwarmBrief
  brief_lines?: string[]
  /** The brief's AWS line for Block AWS off and on (the card shows the ticked one before Start). */
  brief_aws_lines?: { open: string; blocked: string }
  started_at?: number
  deadline?: number
  seconds_left?: number | null
  slots?: SwarmSlot[]
  members?: SwarmSlot[]
  checkers?: SwarmSlot[]
  member_cap?: number
  members_planned?: number
  threads?: SwarmThread[]
  findings?: SwarmFinding[]
  proposals?: SwarmProposal[]
  recruits?: { seq: number; who: string; reason: string; outcome: string; slot: string }[]
  asks?: SwarmPost[]
  notes?: SwarmPost[]
  refusals?: { seq: number; what: string; reason: string }[]
  checks?: { seq: number; proposal: string; slot: string; result: string; evidence: string }[]
  check?: { proposal: string; slot: string; verification: number; deadline: number | null } | null
  checks_left?: number | null
  budget?: number | null
  allowance?: number | null
  /** `by`: each agent's settled share (`facilitator`, `m1`, ...); `final` once the ended run settled. */
  spend?: { settled?: number; in_flight?: number; reserve?: number; margin?: number; rate?: number; over?: number; running?: string[]; by?: Record<string, number>; final?: boolean; estimated?: number; estimated_by?: Record<string, number>; spend_rate?: number; needed?: number | null; finish_turn?: number | null; self_release?: { needed: number; budget: number } | null }
  /** Each raise of the run's budget, oldest first. */
  budget_changes?: { from: number | null; to: number; who: string; at?: number }[]
  outcome?: { kind: string; reason: string; proposal?: string | null }
  start_enabled?: boolean
  hold?: { reasons: string[]; owed: number }
  /** Every run of the chat, oldest first; the newest is the current one. */
  runs?: SwarmRun[]
  current_run?: number
  /** The run this view shows. */
  run?: number
  /** The run's shared folder every member reads and writes. */
  shared_folder?: string
  /** `yolo` / `trust` when the run started without a Start press. */
  auto_started?: string
  /** This chat's spend since 00:00 UTC and its ceiling (`agent.swarm_daily_credit_ceiling`). */
  daily?: { spent: number; ceiling: number; reserved?: number }
  /** Gateway downtime given back to the run's time limit, in seconds. */
  downtime_secs?: number
  /** The person servers the run's open members carry (by name). */
  servers?: string[]
  /** What the server list means: all configured, named in the brief, or none. */
  servers_scope?: string
  /** Open requests the orchestrator recorded for a person (swarm_request). */
  requests?: { id: string; what: string; owner: string; due: string; unblocks: string; state: string }[]
  /** Slack channel ids the person listed in notes/destinations.md. */
  destinations?: string[]
  poster_dry_run?: boolean
  /** The orchestrator's own model (the chat's pick), "" for the gateway default. */
  orchestrator_model?: string
  /** The goal's state (notes/goal.json) and the orchestrator's remaining plan. */
  goal?: { state?: string; at?: number; reason?: string; after_close?: number }
  plan?: string
  /** The goal's plan steps (notes/plan.json): state, what holds a step, what it waits on. */
  plan_steps?: { id: string; title: string; state: string; held_by: string; waits_on: string[]; item?: string; run?: number | null; note?: string }[]
  /** The largest member cap a brief may set (`agent.swarm_max_member_cap`). */
  max_member_cap?: number
  /** Members waiting on a person's approval card, oldest first. */
  approval_waits?: { slot: string; name: string; since: number; approval_id: string; tool?: string; input?: string }[]
  /** The posture (`trust` / `yolo`) the live run started under, set while the chat no longer holds it. */
  posture_lost?: string
  /** The gateway's member-start admission: host free memory, the floor, one member's cost. */
  host_memory?: { free_gb: number; floor_gb: number; cost_gb: number; held_runs: number }
  /** The chat's operator notes folder (runs.json, decisions.md, requests.md, permissions.md). */
  operator_notes?: string
  /** Set while host free memory below the floor keeps a member from opening. */
  memory_hold?: { free_gb: number; floor_gb: number }
  /** Most runs proposed or live at once (`agent.swarm_max_live_runs`). */
  max_live_runs?: number
  /** The orchestrator's workers, outside every swarm's budget. */
  workers?: SwarmWorker[]
  /** The chat's total: every run's members, the facilitator once, every worker. */
  chat_spend?: { members: number; facilitator: number; workers: number; total: number; estimated?: number }
}
/** One entry of a run's folders (the Files tab, `GET .../swarm/files`). */
export interface SwarmFileEntry {
  name: string; path: string; dir: boolean; size: number; mtime: number; children?: SwarmFileEntry[]
}
export interface SwarmFolder { path: string; abs: string; exists: boolean; children: SwarmFileEntry[] }
export interface SwarmFiles {
  root: string; shared: SwarmFolder; members: Record<string, SwarmFolder>; truncated: boolean
}
/** One file read for the preview (`GET .../swarm/file`), capped at `cap` bytes. */
export interface SwarmFileRead {
  path: string; abs: string; size: number; truncated: boolean; cap: number; mime: string
  kind: 'text' | 'image' | 'binary'; text?: string; data?: string
}
