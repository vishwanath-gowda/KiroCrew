/**
 * Swarm mode board drive for swarm-mode.spec.ts: the facilitator's and the
 * members' board writes, made the way the `kirocrew-swarm-board` MCP server makes
 * them (`POST /api/swarm/facilitator` and `POST /api/swarm/member` with the
 * gateway's internal secret and the caller's session key, over the gateway's Unix
 * socket). Agent turns cannot post on a STUB gateway, so this stands in for the
 * agents' tool calls ONLY. Nothing the person sees is checked through here: every
 * assertion in the spec reads the page.
 *
 * Needs the gateway's data home in SWARM_E2E_HOME (the secret and the socket live
 * there); the port comes from PLAYWRIGHT_BASE_URL.
 */
import { readFileSync, existsSync } from 'node:fs'
import { request as httpRequest } from 'node:http'
import { join } from 'node:path'
import type { Page } from '@playwright/test'

function home(): string {
  const h = process.env.SWARM_E2E_HOME
  if (!h) throw new Error('SWARM_E2E_HOME must name the gateway data home (KIROCREW_HOME) for the board drive')
  return h
}

function port(): string {
  const base = new URL(process.env.PLAYWRIGHT_BASE_URL || 'http://localhost:5476')
  return base.port || '80'
}

function secret(): string {
  const run = join(home(), 'run')
  for (const name of [`gateway-${port()}-127.0.0.1.secret`, `gateway-${port()}.secret`]) {
    const p = join(run, name)
    if (existsSync(p)) return readFileSync(p, 'utf8').trim()
  }
  const shared = join(home(), '.local_secret')
  if (existsSync(shared)) return readFileSync(shared, 'utf8').trim()
  throw new Error(`no internal secret for port ${port()} under ${run}`)
}

/** One internal POST over the gateway's Unix socket, answered as parsed JSON. */
function internalPost(path: string, sessionKey: string, body: object): Promise<{ status: number; json: Record<string, unknown> }> {
  const data = JSON.stringify(body)
  return new Promise((resolve, reject) => {
    const req = httpRequest({
      socketPath: join(home(), `dashboard-${port()}.sock`),
      path,
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'Content-Length': Buffer.byteLength(data),
        'X-Internal-Secret': secret(),
        'X-Session-Key': sessionKey,
      },
    }, res => {
      let raw = ''
      res.setEncoding('utf8')
      res.on('data', c => { raw += c })
      res.on('end', () => {
        try { resolve({ status: res.statusCode ?? 0, json: JSON.parse(raw || '{}') }) } catch (e) { reject(e) }
      })
    })
    req.on('error', reject)
    req.end(data)
  })
}

async function ok(path: string, key: string, body: object): Promise<Record<string, unknown>> {
  const r = await internalPost(path, key, body)
  if (r.status >= 300) throw new Error(`${path} ${JSON.stringify(body).slice(0, 120)} -> ${r.status} ${JSON.stringify(r.json)}`)
  return r.json
}

/** The facilitator's swarm_start (records the brief; starts nothing). */
export function facilitatorStart(rootKey: string, brief: Record<string, unknown>) {
  return ok('/api/swarm/facilitator', rootKey, { op: 'start', ...brief })
}

/** A member's (or checker's) swarm_read. */
export function memberRead(memberKey: string) {
  return ok('/api/swarm/member', memberKey, { op: 'read' })
}

/** A member's (or checker's) swarm_post of one board write. */
export function memberPost(memberKey: string, post: Record<string, unknown>) {
  return ok('/api/swarm/member', memberKey, { op: 'post', ...post })
}

interface Row { slot: string; session: string; state: string }

const BOUND = new Set(['dispatched', 'seeding', 'seeded', 'joined'])

/**
 * Join each named member or checker with its first swarm_read as soon as dispatch
 * gives it a session, and return the session keys. The slot list is read from the
 * panel's own route inside the page (the owner's cookie is bound to the address the
 * browser signed in from), only to address the drive.
 *
 * Joining at once matters inside an agent sandbox: there a stub seed turn ends in
 * an error about a second after it starts, and a slot that has not joined by then
 * is marked failed (SWARM-MODE-RUN.md 1, "A member whose seed turn ends in an
 * error before it joins"). From the owner's terminal the seed turn succeeds.
 */
export async function joinWhenDispatched(page: Page, rootKey: string, slots: string[], timeoutMs = 60_000): Promise<Record<string, string>> {
  const until = Date.now() + timeoutMs
  const joined: Record<string, string> = {}
  let last = ''
  while (Date.now() < until) {
    const b = await page.evaluate(async root => {
      const r = await fetch(`/api/chat/slots/${encodeURIComponent(root)}/swarm`)
      return r.ok ? await r.json() as { slots?: Row[] } : null
    }, rootKey)
    if (b) {
      last = JSON.stringify((b.slots ?? []).map(r => [r.slot, r.state]))
      for (const r of b.slots ?? []) {
        if (!slots.includes(r.slot) || joined[r.slot] || !r.session || !BOUND.has(r.state)) continue
        await memberRead(r.session)
        joined[r.slot] = r.session
      }
      if (Object.keys(joined).length === slots.length) return joined
    }
    await new Promise(r => setTimeout(r, 100))
  }
  throw new Error(`could not join ${slots.join(',')} on ${rootKey} within ${timeoutMs} ms: ${last}`)
}

/**
 * Post *post* as the checker of the open check (research mode) as soon as that
 * checker has a session, and return its slot (`c1`, or `c2` when the first checker
 * failed). A checker never joins: its work is its seed turn, so inside an agent
 * sandbox, where a stub seed turn errors about a second in, it fails then and the
 * next checker opens. A post refused because its checker failed meanwhile waits for
 * the next one.
 */
export async function postAsOpenChecker(page: Page, rootKey: string, post: Record<string, unknown>, timeoutMs = 60_000): Promise<string> {
  const until = Date.now() + timeoutMs
  let last = ''
  while (Date.now() < until) {
    const b = await page.evaluate(async root => {
      const r = await fetch(`/api/chat/slots/${encodeURIComponent(root)}/swarm`)
      return r.ok ? await r.json() as { check?: { slot: string } | null; slots?: Row[] } : null
    }, rootKey)
    const open = b?.check?.slot
    const row = open ? (b?.slots ?? []).find(r => r.slot === open) : undefined
    last = JSON.stringify({ check: b?.check ?? null, row })
    if (row?.session && BOUND.has(row.state)) {
      const r = await internalPost('/api/swarm/member', row.session, { op: 'post', ...post })
      if (r.status < 300) return row.slot
      last = JSON.stringify(r.json)
    }
    await new Promise(r => setTimeout(r, 100))
  }
  throw new Error(`no open checker took the post on ${rootKey} within ${timeoutMs} ms: ${last}`)
}

/**
 * A stand-in for the orchestrator's `work_dispatch`: the four routes that tool
 * calls, in its order and as the Swarm mode chat (open the ledger once, create the
 * item marked as a dispatch, open the worker session, bind it, seed it). A STUB
 * gateway's facilitator cannot call the tool itself. Returns the item id and the
 * worker's session key.
 */
export async function dispatchStandInWorker(rootKey: string, title: string): Promise<{ itemId: string; worker: string }> {
  await ok('/api/work-ledger/record', rootKey, { action: 'goal', goal: 'Swarm mode e2e: workers beside swarms' })
  const created = await ok('/api/work-ledger/record', rootKey, {
    action: 'create', title, acceptance: { kind: 'human_approval' }, dispatch: true,
  })
  const itemId = String((created.item as { item_id?: string } | undefined)?.item_id || '')
  if (!itemId) throw new Error(`no item id in ${JSON.stringify(created)}`)
  const opened = await ok('/api/session-control/create', rootKey, { title, agent: '' })
  const worker = String(opened.target || '')
  if (!worker) throw new Error(`no worker session in ${JSON.stringify(opened)}`)
  await ok('/api/work-ledger/record', rootKey, { action: 'bind', item_id: itemId, worker_session_key: worker })
  await ok('/api/session-control/send', rootKey, { target: worker, message: `Work item ${itemId}: ${title}`, steer: false })
  return { itemId, worker }
}
