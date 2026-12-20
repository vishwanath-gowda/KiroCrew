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
import { readFileSync, existsSync, mkdirSync, writeFileSync } from 'node:fs'
import { request as httpRequest } from 'node:http'
import { spawnSync } from 'node:child_process'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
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

/** The facilitator's swarm_status, refusals included (status and body). */
export function facilitatorStatusRaw(rootKey: string, body: Record<string, unknown>) {
  return internalPost('/api/swarm/facilitator', rootKey, { op: 'status', ...body })
}

/** swarm_start answered as is, refusals included (status and body). */
export function facilitatorStartRaw(rootKey: string, brief: Record<string, unknown>) {
  return internalPost('/api/swarm/facilitator', rootKey, { op: 'start', ...brief })
}

/** A member's (or checker's) swarm_read. */
export function memberRead(memberKey: string, name?: string) {
  return ok('/api/swarm/member', memberKey, name ? { op: 'read', name } : { op: 'read' })
}

/** The name the drive picks for a slot when a member joins (members choose their own). */
export const MEMBER_NAMES: Record<string, string> = { m1: 'ada', m2: 'grace', m3: 'lin', m4: 'kay', m5: 'rosa' }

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
        await memberRead(r.session, MEMBER_NAMES[r.slot] ?? `member-${r.slot}`)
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
 * A stand-in for the orchestrator's `work_dispatch`, which a STUB gateway's
 * facilitator cannot call. Inside an agent sandbox no agent process starts, so the
 * facilitator chat has no execution record and no crew log unit, and the dispatch
 * routes refuse it (`member_identity_unavailable`, `crew_log_unit_unknown`); from
 * the owner's terminal the real `work_dispatch` runs. So the stand-in opens the
 * worker as a plain chat from the page (*page*'s own sign-in) and writes the item,
 * bound to it, with the work ledger's own store functions in the gateway's data
 * home. The route-level dispatch is covered by `test/test_swarm_workers.py`, and
 * hiding a worker the chat created from the session list by
 * `test/test_swarm_mode_contract.py`. Returns the item id and the worker's key.
 */
export async function dispatchStandInWorker(page: Page, rootKey: string, title: string): Promise<{ itemId: string; worker: string }> {
  const made = await page.evaluate(async () => {
    const r = await fetch('/api/chat/slots', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ memory_mode: 'persistent', start_mode_default: true }) })
    return { ok: r.ok, body: await r.text() }
  })
  if (!made.ok) throw new Error(`worker chat not made: ${made.body}`)
  const worker = String((JSON.parse(made.body) as { key?: string }).key || '')
  if (!worker) throw new Error(`no worker key in ${made.body}`)
  const repo = join(dirname(fileURLToPath(import.meta.url)), '..', '..', '..')
  const script = [
    'import json, sys',
    'from kiro_crew import work_ledger as wl',
    'from kiro_crew.work_ledger_writes import create_bound_item, ensure_conductor',
    'root, worker, title = sys.argv[1:4]',
    'ensure_conductor(root, goal="Swarm mode e2e: workers beside swarms")',
    'item_id = wl.mint_item_id()',
    'create_bound_item(root, item_id, title=title, acceptance={"kind": "human_approval"}, decision="", worker_session_key=worker)',
    'print(json.dumps({"item_id": item_id}))',
  ].join('\n')
  const run = spawnSync(process.env.SWARM_E2E_PYTHON || join(repo, '.venv', 'bin', 'python'), ['-B', '-c', script, rootKey, worker, title], {
    env: { ...process.env, KIROCREW_HOME: home(), PYTHONPATH: join(repo, 'src') },
    encoding: 'utf8',
  })
  if (run.status !== 0) throw new Error(`ledger stand-in failed: ${run.stderr}`)
  const itemId = String(JSON.parse(run.stdout.trim().split('\n').pop() || '{}').item_id || '')
  if (!itemId) throw new Error(`no item id from ${run.stdout}`)
  return { itemId, worker }
}

/**
 * A stand-in for a member writing files (its own folder and the run's shared one):
 * STUB members run no tools, so the drive writes them where a member's fs_write
 * would, under the run root the panel's own route reports. Returns that root.
 */
export async function writeRunFiles(page: Page, rootKey: string, files: Record<string, string>): Promise<string> {
  const listing = await page.evaluate(async root => {
    const r = await fetch(`/api/chat/slots/${encodeURIComponent(root)}/swarm/files`)
    return r.ok ? await r.json() as { root: string } : null
  }, rootKey)
  if (!listing?.root) throw new Error(`no run folders for ${rootKey}`)
  for (const [rel, text] of Object.entries(files)) {
    const target = join(listing.root, rel)
    // A key ending in '/' is an empty folder.
    if (rel.endsWith('/')) { mkdirSync(target, { recursive: true }); continue }
    mkdirSync(dirname(target), { recursive: true })
    writeFileSync(target, text)
  }
  return listing.root
}
