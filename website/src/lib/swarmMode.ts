/**
 * Swarm mode (docs/request-for-change/rfc-swarm-mode.md): a chat mode of its own
 * beside Conductor mode. A chat is a Swarm mode root when it runs the facilitator
 * (`kirocrew-swarm`) in the template namespace and no session created it. The
 * facts come from the gateway's agent catalog (`swarm_agents`, `swarm_agent`),
 * never a client copy; `swarm_agent` is empty while the `swarm_mode` Feature
 * Preview is off, so the Swarm chip is offered only then.
 */
import { registerModuleStateReset } from './moduleStateReset'

let swarmAgents: ReadonlySet<string> = new Set()
let facilitator = ''

/** Record the catalog's Swarm mode facts. Called by `useAgents` on every load. */
export function setSwarmCatalog(agents: readonly string[] | undefined, agent: string | undefined): void {
  swarmAgents = new Set(agents ?? [])
  facilitator = agent ?? ''
}

export function resetSwarmCatalog(): void {
  swarmAgents = new Set()
  facilitator = ''
}
registerModuleStateReset(resetSwarmCatalog)

/** Whether `name` is one of Swarm mode's own agents (left out of a chat's picker). */
export function isSwarmAgent(name: string | null | undefined): boolean {
  return !!name && swarmAgents.has(name)
}

/** The facilitator the Swarm chip switches to, or `''` when Swarm mode is not offered. */
export function swarmAgent(): string {
  return facilitator
}

/** Whether a slot row is a Swarm mode root (the facilitator, no creator, local). */
export function isSwarmRoot(slot: object | null | undefined): boolean {
  const row = slot as { agent?: unknown; agent_kind?: unknown; created_by?: unknown; parent?: unknown; mode?: unknown; instance_id?: unknown } | null | undefined
  if (!row || row.created_by || row.parent || row.instance_id || row.mode === 'member') return false
  if (row.agent_kind === 'member' || typeof row.agent !== 'string') return false
  return row.agent === (facilitator || 'kirocrew-swarm') && swarmAgents.has(row.agent)
}

/** The Swarm mode chat `row` belongs to (a member, checker or worker it created):
 *  the server's `swarm_root` stamp (`swarm_mode.stamp_member_rows`), `''` otherwise. */
export function swarmRootOf(row: { swarm_root?: string | null } | null | undefined): string {
  return row?.swarm_root || ''
}
