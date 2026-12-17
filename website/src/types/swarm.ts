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
  interrupted: { attempt: string; title: string }[]
}
export interface SwarmPost { seq: number; who: string; text: string; at?: number }
export interface SwarmThread { thread: string; title: string; posts: SwarmPost[] }
export interface SwarmFindingVersion { version: number; who: string; text: string; sources: string[]; seq: number }
export interface SwarmFinding { finding: string; versions: SwarmFindingVersion[]; latest: SwarmFindingVersion | null }
export interface SwarmProposal {
  proposal: string; by: string; text: string; cites: Record<string, number>; status: string
  endorsed_by: string[]; open_challenges: { by: string; reason: string }[]; live_voters: string[]
  need_majority: number; need_quiet: number; quiet_deadline: number; stale_cites: string[]; verdict: string
}
export interface SwarmBrief {
  objective: string; done_when: string; style: 'free' | 'research'; style_reason: string
  members_at_start: number; member_cap: number; time_limit_min: number; budget_credits: number | null
  memory: string; tools: string; quiet_secs: number; max_checks: number; check_limit_min: number
}
export interface SwarmBoard {
  exists: boolean
  state: string
  error?: string
  brief?: SwarmBrief
  brief_lines?: string[]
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
  asks?: { seq: number; who: string; text: string }[]
  notes?: { seq: number; who: string; text: string }[]
  refusals?: { seq: number; what: string; reason: string }[]
  checks?: { seq: number; proposal: string; slot: string; result: string; evidence: string }[]
  check?: { proposal: string; slot: string; verification: number; deadline: number | null } | null
  checks_left?: number | null
  budget?: number | null
  allowance?: number | null
  spend?: { settled?: number; in_flight?: number; reserve?: number; margin?: number; rate?: number; over?: number; running?: string[] }
  outcome?: { kind: string; reason: string; proposal?: string | null }
  start_enabled?: boolean
  hold?: { reasons: string[]; owed: number }
}
