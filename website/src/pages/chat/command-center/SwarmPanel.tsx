/**
 * Swarm mode's side panel (rfc-swarm-mode.md 5.1, 5.11, 7), in tabs:
 *
 * - Status: the run's state, time left, spend against the best-effort budget and
 *   the member cap; Pause, Resume, Stop and a budget raise; the outcome with the
 *   proposal that ended the run; the brief and its Start; research mode's check
 *   and Add member. Below the run's figures it carries the board's formal record:
 *   a summary row (counts and the accepted or leading proposal), then collapsible
 *   lists of every proposal, the findings and the refused writes. The brief is a
 *   card: the objective as its heading, then labelled fields and the rules.
 * - Agents: the facilitator, each member and checker with its state, spend, last
 *   board write; open its chat (a closed one reopens from its transcript).
 * - Activity: the message queues between the agents: each board thread, and the
 *   notes queue the facilitator relays asks and answers in. A queue opens to its
 *   posts in order with a reply box; the person posts into it (or starts a new
 *   thread for the whole swarm) under the same refusals as a member's post.
 * - Files: the run's shared folder and each member's own, read-only (SwarmFilesTab).
 * - Runs: every run of this chat, live and ended; several may be live at once.
 *   Picking one makes Status and Activity show it and the actions target it.
 *
 * Agents also lists the orchestrator's workers (its own work ledger, as in
 * Conductor mode), which are outside every swarm's budget.
 *
 * Its own component: `ConductorModeCrewPanel` is not edited. It calls only the
 * swarm routes (`GET/POST /api/chat/slots/{slot}/swarm...`).
 */
import { useLayoutEffect, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../../../api/client'
import type { SwarmBoard, SwarmBrief, SwarmPost, SwarmProposal, SwarmRun, SwarmSlot, SwarmWorker } from '../../../types/swarm'
import { accentFor, authorId, capNames, groupByAuthor, roleOf } from './swarmAttribution'
import type { SwarmAuthorRole } from './swarmAttribution'
import { useAppDispatch, useAppStore } from '../../../store'
import { i18nT } from '../../../i18n/t'
import ErrorNotice from '../../../components/ErrorNotice'
import { useConfirm } from '../../../components/ConfirmDialog'
import type { ConfirmOptions } from '../../../components/ConfirmDialog'
import { errMessage } from '../../../utils/thunkError'
import { timeAgo } from '../../../utils/timeAgo'
import { compareText, fmtDateTime, fmtTime } from '../../../i18n/format'
import { openCrewSession, reopenCrewSession } from './CrewWorkerList'
import SwarmFilesTab from './SwarmFilesTab'

const POLL_MS = 2000

type Tab = 'status' | 'agents' | 'activity' | 'files' | 'runs'
const TABS: Tab[] = ['status', 'agents', 'activity', 'files', 'runs']
const TAB_LABEL_KEY = {
  status: 'components.swarmMode.tab_status',
  agents: 'components.swarmMode.tab_agents',
  activity: 'components.swarmMode.tab_activity',
  files: 'components.swarmMode.tab_files',
  runs: 'components.swarmMode.tab_runs',
} as const satisfies Record<Tab, string>
type Action = 'start' | 'stop' | 'pause' | 'resume' | 'budget' | 'recruit' | 'post' | 'purge' | 'answer'

function fmtSecs(s: number | null | undefined): string {
  if (s === null || s === undefined) return '-'
  const m = Math.floor(s / 60)
  const r = s % 60
  return `${m}:${String(r).padStart(2, '0')}`
}

function n(v: number | null | undefined, digits = 2): string {
  return v === null || v === undefined ? '-' : (Math.round(v * 10 ** digits) / 10 ** digits).toString()
}

const stateTone: Record<string, string> = {
  proposed: 'text-muted', running: 'text-accent', verifying: 'text-accent',
  budget_reached: 'text-warn-text', accepted: 'text-ok-text', stopped: 'text-muted', expired: 'text-muted', finishing: 'text-muted',
}

const LIVE = ['running', 'verifying', 'budget_reached']

function who(w: string): string {
  return w === 'person' ? i18nT('components.swarmMode.you') : w
}

/** A board id for the person's new thread: the title's words, else a numbered one. */
function threadId(title: string, taken: Set<string>): string {
  const base = title.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 30) || 'from-you'
  let id = base.match(/^[a-z0-9]/) ? base : `t-${base}`
  for (let i = 2; taken.has(id); i++) id = `${base.slice(0, 26)}-${i}`
  return id
}

function Section({ title, testId, children }: { title: string; testId: string; children: React.ReactNode }) {
  return (
    <section className="border-t border-border px-3 py-2" data-testid={testId}>
      <h3 className="text-[11px] font-semibold uppercase tracking-wide text-muted mb-1">{title}</h3>
      {children}
    </section>
  )
}

/** Where each brief line goes on the card, keyed by the label the gateway writes
 *  (swarm_board.Brief.text_lines). An unknown line goes to the rules list whole. */
const BRIEF_FIELDS = {
  'Name': { group: 'head', label: 'components.swarmMode.run_name', id: 'name' },
  'Objective': { group: 'head', label: 'components.swarmMode.brief_objective', id: 'objective' },
  'Done when': { group: 'head', label: 'components.swarmMode.brief_done_when', id: 'done-when' },
  'Style': { group: 'setup', label: 'components.swarmMode.style', id: 'style' },
  'Members': { group: 'setup', label: 'components.swarmMode.members', id: 'members' },
  'Model': { group: 'setup', label: 'components.swarmMode.model_label', id: 'model' },
  'Tools': { group: 'setup', label: 'components.swarmMode.tools', id: 'tools' },
  'Memory': { group: 'setup', label: 'components.swarmMode.brief_memory', id: 'memory' },
  'Time limit': { group: 'limits', label: 'components.swarmMode.brief_time_limit', id: 'time-limit' },
  'Budget': { group: 'limits', label: 'components.swarmMode.brief_budget', id: 'budget' },
  'Pre-approved raise': { group: 'limits', label: 'components.swarmMode.brief_pre_raise', id: 'pre-raise' },
  'AWS': { group: 'setup', label: 'components.swarmMode.brief_aws', id: 'aws' },
} as const satisfies Record<string, { group: 'head' | 'setup' | 'limits'; label: string; id: string }>

/** A done-when text as a list: one item per line, else per `;`-separated clause. */
function doneWhenItems(text: string): string[] {
  const lines = text.split(/\n+/).map(l => l.trim()).filter(Boolean)
  const parts = lines.length > 1 ? lines : text.split(/;\s+/).map(l => l.trim()).filter(Boolean)
  return parts.map(l => l.replace(/^(?:[-*\u2022]|\(?\d+[.)])\s*/, ''))
}

type BriefField = { label: string; value: string; id: string; group: string }

function BriefRow({ f }: { f: BriefField }) {
  // "free: an open question" reads as the style, then why it was picked.
  const cut = f.id === 'style' ? f.value.indexOf(': ') : -1
  const main = cut > 0 ? f.value.slice(0, cut) : f.value
  const why = cut > 0 ? f.value.slice(cut + 2) : ''
  return (
    <>
      <dt className="pt-px text-[11px] text-muted">{f.label}</dt>
      <dd className="min-w-0 break-words text-[12px] font-medium text-text" data-testid={`swarm-brief-field-${f.id}`}>
        {main}{why && <span className="block text-[11px] font-normal text-muted">{why}</span>}
      </dd>
    </>
  )
}

function BriefGroup({ title, rows, testId }: { title: string; rows: BriefField[]; testId: string }) {
  if (rows.length === 0) return null
  return (
    <div className="mt-2" data-testid={testId}>
      <h4 className="mb-0.5 text-[10px] font-semibold uppercase tracking-wide text-muted">{title}</h4>
      <dl className="grid grid-cols-[minmax(4.5rem,auto)_1fr] gap-x-2 gap-y-0.5">{rows.map(f => <BriefRow key={f.id} f={f} />)}</dl>
    </div>
  )
}

/** The brief as a card: the objective as its heading, labelled fields in groups, the
 *  done-when list and the rules. Built from the gateway's own lines, so every caveat
 *  it writes (best-effort budget, open tools) is still shown word for word. */
function BriefCard({ lines }: { lines: string[] }) {
  const fields: Record<string, BriefField> = {}
  const rules: string[] = []
  for (const line of lines) {
    const at = line.indexOf(': ')
    const key = at > 0 ? line.slice(0, at) : ''
    const spec = Object.hasOwn(BRIEF_FIELDS, key) ? BRIEF_FIELDS[key as keyof typeof BRIEF_FIELDS] : undefined
    if (spec && !fields[spec.id]) fields[spec.id] = { label: i18nT(spec.label), value: line.slice(at + 2), id: spec.id, group: spec.group }
    else rules.push(line)
  }
  if (lines.length === 0) return null
  const group = (g: string) => Object.values(fields).filter(f => f.group === g)
  const done = fields['done-when'] ? doneWhenItems(fields['done-when'].value) : []
  return (
    <article className="rounded-lg border border-border bg-card px-2.5 py-2 text-text" data-testid="swarm-brief-card">
      {fields.name && <p className="font-mono text-[11px] text-muted" data-testid="swarm-brief-field-name">{fields.name.value}</p>}
      {fields.objective && (
        <h4 className="text-[14px] font-semibold leading-snug break-words" title={fields.objective.label} data-testid="swarm-brief-field-objective">{fields.objective.value}</h4>
      )}
      {done.length > 0 && (
        <div className="mt-2" data-testid="swarm-brief-field-done-when">
          <h4 className="mb-0.5 text-[10px] font-semibold uppercase tracking-wide text-muted">{fields['done-when'].label}</h4>
          <ul className="list-disc space-y-0.5 pl-4 text-[12px]">{done.map((d, i) => <li key={i} className="break-words">{d}</li>)}</ul>
        </div>
      )}
      <BriefGroup title={i18nT('components.swarmMode.brief_setup')} rows={group('setup')} testId="swarm-brief-setup" />
      <BriefGroup title={i18nT('components.swarmMode.brief_limits')} rows={group('limits')} testId="swarm-brief-limits" />
      {rules.length > 0 && (
        <div className="mt-2" data-testid="swarm-brief-rules">
          <h4 className="mb-0.5 text-[10px] font-semibold uppercase tracking-wide text-muted">{i18nT('components.swarmMode.brief_rules')}</h4>
          <ul className="space-y-1 text-[11px] text-muted">{rules.map((r, i) => {
            const at = r.indexOf(': ')
            return <li key={i} className="break-words">{at > 0 && at < 40 ? <><span className="font-semibold text-text">{r.slice(0, at)}</span>: {r.slice(at + 2)}</> : r}</li>
          })}</ul>
        </div>
      )}
    </article>
  )
}

function BriefEditor({ brief, onStart, starting, enabled, maxCap = 60, onBlockAws }: {
  brief: SwarmBrief; onStart: (edits: Partial<SwarmBrief>) => void; starting: boolean; enabled: boolean; maxCap?: number
  /** Told each time the Block AWS box changes, so the card above shows it before Start. */
  onBlockAws?: (blocked: boolean) => void
}) {
  const [style, setStyle] = useState(brief.style)
  const [atStart, setAtStart] = useState(brief.members_at_start)
  const [cap, setCap] = useState(brief.member_cap)
  const [minutes, setMinutes] = useState(brief.time_limit_min)
  const [budget, setBudget] = useState(brief.budget_credits === null ? '' : String(brief.budget_credits))
  const [tools, setTools] = useState(brief.tools)
  const [preRaise, setPreRaise] = useState(brief.pre_approved_raise ? String(brief.pre_approved_raise) : '')
  const [blockAws, setBlockAws] = useState(Boolean(brief.block_aws))
  const field = 'w-full rounded border border-border bg-bg px-1.5 py-0.5 text-[12px]'
  return (
    <div className="grid grid-cols-2 gap-x-2 gap-y-1 text-[12px]" data-testid="swarm-brief-editor">
      <label>{i18nT('components.swarmMode.style')}
        <select className={field} value={style} onChange={e => setStyle(e.target.value as SwarmBrief['style'])} data-testid="swarm-brief-style">
          <option value="free">{i18nT('components.swarmMode.style_free')}</option>
          <option value="research">{i18nT('components.swarmMode.style_research')}</option>
        </select>
      </label>
      <label>{i18nT('components.swarmMode.tools')}
        <select className={field} value={tools} onChange={e => setTools(e.target.value)} data-testid="swarm-brief-tools">
          <option value="read-only">{i18nT('components.swarmMode.tools_read_only')}</option>
          <option value="open">{i18nT('components.swarmMode.tools_open')}</option>
        </select>
      </label>
      <label>{i18nT('components.swarmMode.members_at_start')}
        <input className={field} type="number" min={2} max={maxCap} value={atStart} onChange={e => setAtStart(Number(e.target.value))} data-testid="swarm-brief-at-start" />
      </label>
      <label>{i18nT('components.swarmMode.member_cap')}
        <input className={field} type="number" min={2} max={maxCap} value={cap} onChange={e => setCap(Number(e.target.value))} data-testid="swarm-brief-cap" />
      </label>
      <label>{i18nT('components.swarmMode.time_limit')}
        <input className={field} type="number" min={1} max={1440} value={minutes} onChange={e => setMinutes(Number(e.target.value))} data-testid="swarm-brief-minutes" />
      </label>
      <label>{i18nT('components.swarmMode.budget')}
        <input className={field} type="number" min={0} value={budget} placeholder={i18nT('components.swarmMode.no_budget')} onChange={e => setBudget(e.target.value)} data-testid="swarm-brief-budget" />
      </label>
      <label className="col-span-2">{i18nT('components.swarmMode.pre_approved_raise')}
        <input className={field} type="number" min={0} value={preRaise} placeholder="0" onChange={e => setPreRaise(e.target.value)} data-testid="swarm-brief-pre-raise" />
      </label>
      <label className="col-span-2 flex items-center gap-1.5">
        <input type="checkbox" checked={blockAws} onChange={e => { setBlockAws(e.target.checked); onBlockAws?.(e.target.checked) }} data-testid="swarm-brief-block-aws" />
        {i18nT('components.swarmMode.block_aws')}
      </label>
      <button
        type="button"
        className="col-span-2 mt-1 rounded-lg bg-accent px-3 py-1.5 text-[13px] font-semibold text-white disabled:opacity-50 cursor-pointer"
        disabled={starting || !enabled}
        data-testid="swarm-start"
        title={enabled ? undefined : i18nT('components.swarmMode.start_not_enabled')}
        onClick={() => onStart({
          style, members_at_start: atStart, member_cap: cap, time_limit_min: minutes, tools,
          budget_credits: budget === '' ? null : Number(budget),
          pre_approved_raise: preRaise === '' ? 0 : Number(preRaise),
          block_aws: blockAws,
        })}
      >{starting ? i18nT('components.swarmMode.starting') : i18nT('components.swarmMode.start')}</button>
    </div>
  )
}

function ProposalCard({ p, testId }: { p: SwarmProposal; testId: string }) {
  return (
    <div data-testid={testId} className={p.ended_run ? 'rounded border border-ok px-2 py-1' : ''}>
      <div>
        <span className="font-mono font-semibold">{p.proposal}</span> <span className="text-muted">{i18nT('components.swarmMode.by')} {p.by}</span>{' '}
        <span className="font-semibold">{p.status}</span>
        {p.ended_run && <span className="ml-1 text-ok-text">({i18nT('components.swarmMode.ended_run')})</span>}
        {p.status === 'passed' && <span className="ml-1 text-muted">({i18nT('components.swarmMode.also_passed')})</span>}
      </div>
      <div>{p.text}</div>
      <div className="text-[11px] text-muted">
        {i18nT('components.swarmMode.cites')}: {Object.entries(p.cites).map(([f, v]) => `${f} v${v}${(p.follows?.[f] ?? v) > v ? ` \u2192 v${p.follows![f]}` : ''}`).join(', ')}
        {' | '}{i18nT('components.swarmMode.endorsed')}: {p.endorsed_by.join(', ') || '-'} ({p.endorsed_by.length}/{p.live_voters.length})
        {p.open_challenges.length > 0 && <> | {i18nT('components.swarmMode.challenged')}: {p.open_challenges.map(c => c.by).join(', ')}</>}
      </div>
    </div>
  )
}

function hhmm(epochSecs: number): string {
  const d = new Date(epochSecs * 1000)
  return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
}

type Confirm = (opts: ConfirmOptions) => Promise<boolean>

function StatusTab({ b, act, raiseTo, setRaiseTo, viewingOld, onOpen, confirm }: {
  b: SwarmBoard; act: ReturnType<typeof useAct>; raiseTo: string; setRaiseTo: (v: string) => void; viewingOld: boolean
  onOpen: (key: string) => void; confirm: Confirm
}) {
  const live = LIVE.includes(b.state) && !viewingOld
  const held = (b.hold?.reasons ?? []).includes('person')
  const research = b.brief?.style === 'research'
  const ended = ['accepted', 'stopped', 'expired'].includes(b.state)
  const sessionOf = (slot: string) => (b.slots ?? []).find(s => s.slot === slot)?.session ?? ''
  // The Block AWS box as ticked in the editor, shown on the card before Start (F5): the
  // card is the brief as recorded, and this is the one pending edit it reflects.
  const [pendingAws, setPendingAws] = useState<{ run: number; blocked: boolean } | null>(null)
  const awsLines = b.brief_aws_lines
  const pending = pendingAws && pendingAws.run === (b.run ?? 1) && b.state === 'proposed' ? pendingAws : null
  const briefLines = (b.brief_lines ?? []).map(line =>
    pending && awsLines && line.startsWith('AWS: ') ? (pending.blocked ? awsLines.blocked : awsLines.open) : line)
  const confirmStop = async () => {
    const spent = n((b.spend?.settled ?? 0) + (b.spend?.in_flight ?? 0))
    const ok = await confirm({
      title: i18nT('components.swarmMode.stop_confirm', { name: b.brief?.name || `run ${b.run ?? 1}`, number: spent }),
      confirmLabel: i18nT('components.swarmMode.stop'),
    })
    if (ok) act.mutate({ action: 'stop' })
  }
  return (
    <div>
      <div className="px-3 py-2">
        {live && b.posture_lost && (
          <p className="mb-2 rounded border border-warn-text px-2 py-1 text-[12px] text-warn-text" role="alert" data-testid="swarm-posture-lost">
            {i18nT('components.swarmMode.posture_lost', { mode: b.posture_lost === 'yolo' ? 'YOLO' : 'Trust' })}
          </p>
        )}
        {live && (b.approval_waits?.length ?? 0) > 0 && (
          <ul className="mb-2 rounded border border-warn-text px-2 py-1 text-[12px] text-warn-text" data-testid="swarm-approval-waits">
            {b.approval_waits!.map(w => (
              <li key={w.slot} data-testid={`swarm-approval-wait-${w.slot}`}>
                {i18nT('components.swarmMode.approval_wait', { name: w.name, at: hhmm(w.since) })}{' '}
                {(w.tool || w.input) && <span className="font-mono text-[11px]" data-testid={`swarm-approval-what-${w.slot}`}>({[w.tool, w.input].filter(Boolean).join(': ')}){' '}</span>}
                {sessionOf(w.slot) && <button type="button" className="underline cursor-pointer" onClick={() => onOpen(sessionOf(w.slot))} data-testid={`swarm-approval-open-${w.slot}`}>{i18nT('components.swarmMode.approval_open')}</button>}
              </li>
            ))}
          </ul>
        )}
        {b.state !== 'proposed' && b.state !== '' && (
          <dl className="grid grid-cols-2 gap-x-2 text-[12px]" data-testid="swarm-status">
            <dt className="text-muted">{i18nT('components.swarmMode.time_left')}</dt><dd data-testid="swarm-time-left">{fmtSecs(b.seconds_left)}</dd>
            {b.brief?.name && <><dt className="text-muted">{i18nT('components.swarmMode.run_name')}</dt><dd className="font-mono text-[11px]" data-testid="swarm-run-name">{b.brief.name}</dd></>}
            <dt className="text-muted">{i18nT('components.swarmMode.model_label')}</dt>
            <dd className="font-mono text-[11px]" data-testid="swarm-model">{b.brief?.model || i18nT('components.swarmMode.default_model')}{(b.brief?.member_models?.length ?? 0) > 0 ? ` (${b.brief!.member_models!.join(', ')})` : ''}</dd>
            <dt className="text-muted">{i18nT('components.swarmMode.orchestrator_model')}</dt>
            <dd className="font-mono text-[11px]" data-testid="swarm-orchestrator-model">{b.orchestrator_model || i18nT('components.swarmMode.default_model')}</dd>
            <dt className="text-muted">{i18nT('components.swarmMode.members')}</dt><dd data-testid="swarm-member-count">{b.members_planned ?? 0} / {b.member_cap ?? '-'}</dd>
            <dt className="text-muted">{i18nT('components.swarmMode.spend')}</dt>
            <dd data-testid="swarm-spend">
              {n((b.spend?.settled ?? 0) + (b.spend?.in_flight ?? 0))} / {b.budget === null || b.budget === undefined ? i18nT('components.swarmMode.no_budget') : n(b.budget)}
              {b.spend?.final && <span className="ml-1 text-muted" data-testid="swarm-spend-final">({i18nT('components.swarmMode.spend_final')})</span>}
              {!!b.spend?.estimated && <span className="ml-1 text-muted" data-testid="swarm-spend-estimated">({i18nT('components.swarmMode.spend_estimated', { n: n(b.spend.estimated) })})</span>}
            </dd>
            {live && <><dt className="text-muted">{i18nT('components.swarmMode.reserve')}</dt><dd>{n(b.spend?.reserve)} <span className="text-[11px] text-muted">({i18nT('components.swarmMode.reserve_detail', { margin: n(b.spend?.margin), rate: n(b.spend?.rate) })})</span></dd></>}
            {live && !!b.spend?.in_flight && <><dt className="text-muted">{i18nT('components.swarmMode.in_flight')}</dt><dd data-testid="swarm-in-flight">{n(b.spend.in_flight)} <span className="text-[11px] text-muted">{i18nT('components.swarmMode.in_flight_note', { rate: n(b.spend.spend_rate, 3) })}</span></dd></>}
            {live && b.state === 'budget_reached' && b.spend?.needed != null && <><dt className="text-warn-text">{i18nT('components.swarmMode.raise_figures')}</dt><dd className="text-warn-text"><span data-testid="swarm-needed">{i18nT('components.swarmMode.hold_release_detail', { n: n(b.spend.needed) })}</span>{b.spend.finish_turn != null && <>; <span data-testid="swarm-finish-turn">{i18nT('components.swarmMode.finish_turn_detail', { n: n(b.spend.finish_turn) })}</span></>}</dd></>}
            {live && b.state === 'budget_reached' && b.spend?.self_release && <><dt className="text-warn-text">{i18nT('components.swarmMode.raise_figures')}</dt><dd className="text-warn-text" data-testid="swarm-self-release">{i18nT('components.swarmMode.self_release_detail', { n: n(b.spend.self_release.needed), budget: n(b.spend.self_release.budget) })}</dd></>}
            {b.goal?.state && <><dt className="text-muted">{i18nT('components.swarmMode.goal_state')}</dt><dd data-testid="swarm-goal-state">{b.goal.state === 'closed' ? i18nT('components.swarmMode.goal_closed', { reason: String(b.goal.reason ?? '') }) : i18nT('components.swarmMode.goal_open')}</dd></>}
            {b.plan && <><dt className="text-muted">{i18nT('components.swarmMode.plan')}</dt><dd className="whitespace-pre-wrap text-[11px]" data-testid="swarm-plan">{b.plan}</dd></>}
            {(b.budget_changes?.length ?? 0) > 0 && <><dt className="text-muted">{i18nT('components.swarmMode.budget_changes')}</dt><dd data-testid="swarm-budget-changes">{b.budget_changes!.map(c => i18nT('components.swarmMode.budget_change_item', { from: c.from == null ? '-' : n(c.from), to: n(c.to), who: c.who, when: c.at ? new Date(c.at * 1000).toLocaleTimeString() : '-' })).join('; ')}</dd></>}
            {!!b.spend?.over && <><dt className="text-warn-text">{i18nT('components.swarmMode.over')}</dt><dd className="text-warn-text">{n(b.spend.over)}</dd></>}
            {b.daily && b.daily.ceiling > 0 && <><dt className="text-muted">{i18nT('components.swarmMode.spent_today')}</dt><dd data-testid="swarm-daily">{n(b.daily.spent)} / {n(b.daily.ceiling)}{b.daily.reserved ? ` (${i18nT('components.swarmMode.daily_reserved', { n: n(b.daily.reserved) })})` : ''} <span className="text-[11px] text-muted">{i18nT('components.swarmMode.best_effort')}</span></dd></>}
            {!!b.downtime_secs && <><dt className="text-muted">{i18nT('components.swarmMode.downtime')}</dt><dd data-testid="swarm-downtime">{fmtSecs(Math.round(b.downtime_secs))}</dd></>}
            {(b.servers?.length ?? 0) > 0 && <><dt className="text-muted">{i18nT('components.swarmMode.servers')}</dt><dd className="font-mono text-[11px] break-words" data-testid="swarm-servers">{b.servers_scope ? `${b.servers_scope}: ` : ''}{b.servers!.join(', ')}</dd></>}
            {live && b.host_memory && <><dt className="text-muted">{i18nT('components.swarmMode.host_memory')}</dt><dd data-testid="swarm-host-memory">{i18nT('components.swarmMode.host_memory_detail', { free: b.host_memory.free_gb, floor: b.host_memory.floor_gb, cost: b.host_memory.cost_gb, held: b.host_memory.held_runs })}</dd></>}
            {b.operator_notes && <><dt className="text-muted">{i18nT('components.swarmMode.operator_notes')}</dt><dd className="font-mono text-[11px] break-all" data-testid="swarm-operator-notes">{b.operator_notes}</dd></>}
            {live && b.memory_hold && <><dt className="text-warn-text">{i18nT('components.swarmMode.memory_wait')}</dt><dd className="text-warn-text" data-testid="swarm-memory-hold">{i18nT('components.swarmMode.memory_wait_detail', { free: b.memory_hold.free_gb, floor: b.memory_hold.floor_gb })}</dd></>}
            {(b.hold?.reasons?.length ?? 0) > 0 && <><dt className="text-muted">{i18nT('components.swarmMode.held')}</dt><dd>{b.hold!.reasons.join(', ')}</dd></>}
          </dl>
        )}
        {(b.plan_steps?.length ?? 0) > 0 && (
          <div className="mt-1 text-[12px]" data-testid="swarm-plan-steps">
            <span className="text-muted">{i18nT('components.swarmMode.plan_steps')}</span>
            <ol className="list-none text-[11px]">{b.plan_steps!.map(st => (
              <li key={st.id} data-testid={`swarm-plan-step-${st.id}`} className={st.state === 'held' ? 'text-warn-text' : ''}>
                <span className="font-mono">{st.id}</span> {st.title}: <span className="font-semibold">{st.state}</span>
                {st.state === 'held' && st.held_by ? <> ({i18nT('components.swarmMode.plan_step_held', { why: st.held_by })})</> : null}
                {st.waits_on.length > 0 ? <> ({i18nT('components.swarmMode.plan_step_waits', { ids: st.waits_on.join(', ') })})</> : null}
              </li>
            ))}</ol>
          </div>
        )}
        {b.chat_spend && (b.chat_spend.total > 0 || (b.runs?.length ?? 0) > 1 || (b.workers?.length ?? 0) > 0) && (
          <p className="mt-1 text-[12px]" data-testid="swarm-chat-spend">
            {i18nT('components.swarmMode.chat_total')}: {n(b.chat_spend.total)}
            <span className="text-muted"> ({i18nT('components.swarmMode.chat_total_parts', { members: n(b.chat_spend.members), facilitator: n(b.chat_spend.facilitator), workers: n(b.chat_spend.workers) })})</span>
          </p>
        )}
        {act.isError && <ErrorNotice variant="inline" message={errMessage(act.error)} />}
        {live && (
          <div className="mt-2 flex flex-wrap gap-1.5">
            <button type="button" className="rounded border border-border px-2 py-0.5 text-[12px] cursor-pointer hover:bg-bg-hover" data-testid={held ? 'swarm-resume' : 'swarm-pause'}
              onClick={() => act.mutate({ action: held ? 'resume' : 'pause' })}>{held ? i18nT('components.swarmMode.resume') : i18nT('components.swarmMode.pause')}</button>
            <button type="button" className="rounded border border-border px-2 py-0.5 text-[12px] text-danger cursor-pointer hover:bg-bg-hover" data-testid="swarm-stop"
              onClick={() => { void confirmStop() }}>{i18nT('components.swarmMode.stop')}</button>
            {b.budget !== null && b.budget !== undefined && (
              <span className="flex items-center gap-1">
                <input type="number" className="w-16 rounded border border-border bg-bg px-1 text-[12px]" value={raiseTo} onChange={e => setRaiseTo(e.target.value)} placeholder={n(b.budget)} data-testid="swarm-raise-input" />
                <button type="button" className="rounded border border-border px-2 py-0.5 text-[12px] cursor-pointer hover:bg-bg-hover" data-testid="swarm-raise"
                  onClick={() => { if (raiseTo) act.mutate({ action: 'budget', body: { to: Number(raiseTo) } }) }}>{i18nT('components.swarmMode.raise')}</button>
              </span>
            )}
          </div>
        )}
        <RequestsBlock b={b} act={act} />
        {ended && !viewingOld && <p className="mt-2 text-[12px] text-muted" data-testid="swarm-next-run-hint">{i18nT('components.swarmMode.next_run_hint')}</p>}
      </div>
      {b.state !== 'proposed' && <BoardRecord b={b} />}
      <Section title={i18nT('components.swarmMode.brief')} testId="swarm-brief">
        <BriefCard lines={briefLines} />
        {b.state === 'proposed' && b.brief && !viewingOld && (
          <div className="mt-2">
            <BriefEditor key={b.run ?? 1} brief={b.brief} maxCap={b.max_member_cap} enabled={b.start_enabled !== false} starting={act.isPending}
              onBlockAws={blocked => setPendingAws({ run: b.run ?? 1, blocked })}
              onStart={edits => act.mutate({ action: 'start', body: { brief: edits } })} />
          </div>
        )}
      </Section>
      {research && (b.checkers?.length || b.check || (b.checks?.length ?? 0) > 0) ? (
        <Section title={i18nT('components.swarmMode.checks')} testId="swarm-checks">
          {b.check && <p className="text-[12px]">{i18nT('components.swarmMode.checking')} {b.check.proposal} ({b.check.slot})</p>}
          <ul className="text-[12px]">{(b.checks ?? []).map(c => <li key={c.seq}>{c.proposal}: {c.result} {c.evidence}</li>)}</ul>
          {b.checks_left === 0 && live && <p className="text-[12px] text-warn-text">{i18nT('components.swarmMode.no_checks_left')}</p>}
        </Section>
      ) : null}
      {(b.recruits?.length ?? 0) > 0 && (
        <Section title={i18nT('components.swarmMode.recruits')} testId="swarm-recruits">
          <ul className="text-[12px] space-y-1">{b.recruits!.map(r => (
            <li key={r.seq}>
              <span className="font-mono">{r.who}</span>: {r.reason} <span className="text-muted">{r.outcome}</span>
              {research && !r.outcome && live && (
                <button type="button" className="ml-2 rounded border border-border px-1.5 text-[11px] cursor-pointer hover:bg-bg-hover" data-testid={`swarm-add-member-${r.seq}`}
                  onClick={() => act.mutate({ action: 'recruit', body: { recruit: r.seq } })}>{i18nT('components.swarmMode.add_member')}</button>
              )}
            </li>
          ))}</ul>
        </Section>
      )}
    </div>
  )
}

function AgentRow({ row, spend, running, onOpen, onReopen }: {
  row: SwarmSlot; spend: number | undefined; running: boolean; onOpen: (key: string) => void; onReopen: (row: SwarmSlot) => void
}) {
  return (
    <li className="grid grid-cols-[minmax(2.2rem,auto)_1fr_auto] items-center gap-x-2 py-1 text-[12px] border-b border-border last:border-0" data-testid={`swarm-member-${row.slot}`}>
      <span className="min-w-0">
        <span className="block font-mono font-semibold truncate" data-testid={`swarm-member-name-${row.slot}`} title={row.slot}>{row.name || row.slot}</span>
        {row.name && <span className="block text-[10px] text-muted font-mono">{row.slot}</span>}
      </span>
      <span className="min-w-0">
        <span className="text-muted">{row.state}{running ? `, ${i18nT('components.swarmMode.running_now')}` : ''}{row.replaced ? ` (${i18nT('components.swarmMode.replacement')})` : ''}</span>
        <span className="ml-2 font-mono text-[10px] text-muted" data-testid={`swarm-agent-model-${row.slot}`}>{row.model || i18nT('components.swarmMode.default_model')}</span>
        <span className="ml-2" data-testid={`swarm-agent-spend-${row.slot}`}>{i18nT('components.swarmMode.spend')} {n(spend)}</span>
        <span className="block text-[11px] text-muted truncate" data-testid={`swarm-agent-last-${row.slot}`}>
          {row.last_at ? `${i18nT('components.swarmMode.last_activity')}: ${row.last_kind} ${timeAgo(row.last_at)} (${row.writes ?? 0} ${i18nT('components.swarmMode.writes')})` : i18nT('components.swarmMode.no_activity')}
        </span>
        {row.approval_wait && (
          <span className="block text-[11px] text-warn-text" data-testid={`swarm-agent-approval-${row.slot}`}>
            {i18nT('components.swarmMode.approval_wait_row', { at: hhmm(row.approval_wait.since) })}{' '}
            <button type="button" className="underline cursor-pointer" onClick={() => onOpen(row.session)}>{i18nT('components.swarmMode.approval_open')}</button>
          </span>
        )}
        {(row.dispatch_note || row.reason) && <span className="block truncate text-[11px] text-warn-text" title={row.dispatch_note || row.reason}>{row.dispatch_note || row.reason}</span>}
        {row.folder && <span className="block truncate font-mono text-[10px] text-muted" title={row.folder} data-testid={`swarm-member-folder-${row.slot}`}>{i18nT('components.swarmMode.own_folder')}: {row.folder}</span>}
      </span>
      {row.session && row.state !== 'closed' && (
        <button type="button" className="rounded border border-border px-1.5 text-[11px] cursor-pointer hover:bg-bg-hover" onClick={() => onOpen(row.session)} data-testid={`swarm-open-${row.slot}`}>
          {i18nT('components.swarmMode.open_member')}
        </button>
      )}
      {row.session && row.state === 'closed' && (
        <button type="button" className="rounded border border-border px-1.5 text-[11px] cursor-pointer hover:bg-bg-hover" onClick={() => onReopen(row)} data-testid={`swarm-reopen-${row.slot}`}>
          {i18nT('components.swarmMode.read_member')}
        </button>
      )}
    </li>
  )
}

function OtherRunRows({ r, onOpen }: { r: SwarmRun; onOpen: (key: string) => void }) {
  return (
    <ul data-testid={`swarm-agents-run-${r.run}`}>
      {(r.members ?? []).map(m => (
        <li key={m.slot} className="grid grid-cols-[2.2rem_1fr_auto] items-center gap-x-2 py-1 text-[12px] border-b border-border last:border-0" data-testid={`swarm-run-${r.run}-member-${m.slot}`}>
          <span className="font-mono font-semibold truncate" title={m.slot}>{m.name || m.slot}</span>
          <span className="text-muted">{m.state}</span>
          {m.session && m.state !== 'closed' && (
            <button type="button" className="rounded border border-border px-1.5 text-[11px] cursor-pointer hover:bg-bg-hover" onClick={() => onOpen(m.session)}>
              {i18nT('components.swarmMode.open_member')}
            </button>
          )}
        </li>
      ))}
    </ul>
  )
}

function WorkerRow({ w, onOpen }: { w: SwarmWorker; onOpen: (key: string) => void }) {
  return (
    <li className="grid grid-cols-[1fr_auto] items-center gap-x-2 py-1 text-[12px] border-b border-border last:border-0" data-testid={`swarm-worker-${w.item_id}`}>
      <span className="min-w-0">
        <span className="rounded bg-bg-hover px-1 text-[10px] uppercase tracking-wide text-muted">{i18nT('components.swarmMode.worker')}</span>{' '}
        <span className="font-semibold">{w.title}</span>
        <span className="ml-2 text-muted" data-testid={`swarm-worker-state-${w.item_id}`}>{w.state}{w.status ? `, ${w.status}` : ''}</span>
        <span className="ml-2">{i18nT('components.swarmMode.spend')} {n(w.spend)}</span>
        {w.summary && <span className="block truncate text-[11px] text-muted" title={w.summary}>{w.summary}</span>}
      </span>
      {w.session && (
        <button type="button" className="rounded border border-border px-1.5 text-[11px] cursor-pointer hover:bg-bg-hover" onClick={() => onOpen(w.session)} data-testid={`swarm-worker-open-${w.item_id}`}>
          {i18nT('components.swarmMode.open_member')}
        </button>
      )}
    </li>
  )
}

function AgentsTab({ b, root, onOpen, onReopen }: { b: SwarmBoard; root: string; onOpen: (key: string) => void; onReopen: (row: SwarmSlot) => void }) {
  const by = b.spend?.by ?? {}
  const running = new Set(b.spend?.running ?? [])
  const rows = b.slots ?? []
  const multi = (b.runs?.length ?? 0) > 1
  const others = (b.runs ?? []).filter(r => r.run !== b.run && (r.members?.length ?? 0) > 0 && !['accepted', 'stopped', 'expired'].includes(r.state))
  const workers = b.workers ?? []
  const heading = (text: string, testId?: string) => <h3 className="mt-2 text-[11px] font-semibold uppercase tracking-wide text-muted" data-testid={testId}>{text}</h3>
  return (
    <div className="px-3 py-2" data-testid="swarm-members">
      <ul>
        <li className="grid grid-cols-[2.2rem_1fr] gap-x-2 py-1 text-[12px] border-b border-border" data-testid="swarm-member-facilitator">
          <span className="font-mono font-semibold">{i18nT('components.swarmMode.facilitator_short')}</span>
          <span><span className="text-muted">{i18nT('components.swarmMode.facilitator')}{running.has(root) ? `, ${i18nT('components.swarmMode.running_now')}` : ''}</span>
            <span className="ml-2" data-testid="swarm-agent-spend-facilitator">{i18nT('components.swarmMode.spend')} {n(b.chat_spend?.facilitator ?? by.facilitator)}</span></span>
        </li>
      </ul>
      {multi && heading(i18nT('components.swarmMode.run_n', { n: b.run ?? 1 }), `swarm-agents-heading-run-${b.run ?? 1}`)}
      {b.shared_folder && (
        <p className="truncate font-mono text-[10px] text-muted" title={b.shared_folder} data-testid="swarm-shared-folder">{i18nT('components.swarmMode.shared_folder')}: {b.shared_folder}</p>
      )}
      <ul>
        {rows.map(row => <AgentRow key={row.slot} row={row} spend={by[row.slot]} running={!!row.session && running.has(row.session)} onOpen={onOpen} onReopen={onReopen} />)}
      </ul>
      {rows.length === 0 && <p className="text-[12px] text-muted">{i18nT('components.swarmMode.no_agents')}</p>}
      {rows.some(s => s.interrupted.length) && (
        <p className="text-[11px] text-muted mt-1">{i18nT('components.swarmMode.interrupted')}: {rows.flatMap(s => s.interrupted.map(x => x.title)).join(', ')}</p>
      )}
      {others.map(r => (
        <div key={r.run}>
          {heading(i18nT('components.swarmMode.run_n', { n: r.run }), `swarm-agents-heading-run-${r.run}`)}
          <OtherRunRows r={r} onOpen={onOpen} />
        </div>
      ))}
      {workers.length > 0 && (
        <div data-testid="swarm-workers">
          {heading(i18nT('components.swarmMode.workers'))}
          <p className="text-[11px] text-muted">{i18nT('components.swarmMode.workers_outside_budget')}</p>
          <ul>{workers.map(w => <WorkerRow key={w.item_id} w={w} onOpen={onOpen} />)}</ul>
        </div>
      )}
    </div>
  )
}

interface Queue { id: string; title: string; posts: SwarmPost[]; note?: boolean }
type Post = SwarmPost & { tag?: string }
type Roles = Pick<SwarmBoard, 'slots' | 'runs'>

const roleLabel: Record<SwarmAuthorRole, () => string> = {
  facilitator: () => i18nT('components.swarmMode.role_facilitator'),
  member: () => i18nT('components.swarmMode.role_member'),
  checker: () => i18nT('components.swarmMode.role_checker'),
  worker: () => i18nT('components.swarmMode.role_worker'),
  person: () => i18nT('components.swarmMode.role_person'),
}

function RoleChip({ id, roles }: { id: string; roles: Roles }) {
  return <span className="rounded border border-border px-1 text-[10px] leading-4 text-muted shrink-0" data-testid="swarm-msg-role">{roleLabel[roleOf(id, roles)]()}</span>
}

/** A message's own post time: the clock time (with the date when not today), the full ISO time in the tooltip. */
function MsgTime({ at }: { at: number }) {
  const d = new Date(at * 1000)
  const iso = d.toISOString()
  const today = d.toDateString() === new Date().toDateString()
  const text = today
    ? fmtTime(d)
    : fmtDateTime(d)
  return <time className="text-[10px] tabular-nums text-muted" dateTime={iso} title={`${iso} (${timeAgo(at)})`} data-testid="swarm-msg-time">{text}</time>
}

/** One author's run of consecutive messages: one header, then a row per message. */
function MessageGroup({ id, posts, roles }: { id: string; posts: Post[]; roles: Roles }) {
  const person = id === 'person'
  const accent = accentFor(id)
  return (
    <li className={`rounded border-l-[3px] px-2 py-1 ${person ? 'bg-accent-subtle ml-4' : 'bg-bg'}`} style={{ borderLeftColor: accent }}
      data-testid={`swarm-msg-group-${id}`} data-author-role={roleOf(id, roles)}>
      <div className="flex flex-wrap items-center gap-1.5">
        <span aria-hidden="true" className="inline-block h-2 w-2 rounded-full shrink-0" style={{ background: accent }} />
        <span className="font-semibold text-text-strong break-all" data-testid="swarm-msg-author">{who(posts[0].who)}</span>
        <RoleChip id={id} roles={roles} />
      </div>
      <ol className="mt-0.5 space-y-1">
        {posts.map(p => (
          <li key={p.seq} className="whitespace-pre-wrap break-words [overflow-wrap:anywhere]" data-testid={`swarm-msg-${p.seq}`}>
            {(p.tag || p.at) && (
              <span className="mr-1.5 inline-flex items-center gap-1 align-middle">
                {p.at ? <MsgTime at={p.at} /> : null}
                {p.tag && <span className="rounded bg-bg-hover px-1 text-[10px] leading-4 text-muted" data-testid="swarm-msg-tag">{p.tag}</span>}
              </span>
            )}
            {p.text}
          </li>
        ))}
      </ol>
    </li>
  )
}

function QueueView({ q, total, open, onToggle, canPost, onPost, posting, roles }: {
  q: Queue; total: number; open: boolean; onToggle: () => void; canPost: boolean; onPost: (text: string) => Promise<void>; posting: boolean; roles: Roles
}) {
  const [text, setText] = useState('')
  const [sent, setSent] = useState(false)
  const last = q.posts[q.posts.length - 1]
  const people = capNames([...new Set(q.posts.map(p => who(p.who)))])
  const lastAt = q.posts.reduce((m, p) => Math.max(m, p.at ?? 0), 0)
  // The open card's own scroller starts at the newest message and follows new
  // ones while the person is at the bottom; scrolled up, it stays where they are.
  const scroller = useRef<HTMLDivElement | null>(null)
  const atBottom = useRef(true)
  useLayoutEffect(() => {
    if (!open) { atBottom.current = true; return }
    const el = scroller.current
    if (el && atBottom.current) el.scrollTop = el.scrollHeight
  }, [open, q.posts.length])
  return (
    <li className="rounded-md border border-border bg-card text-card-fg shadow-sm" data-testid={`swarm-queue-${q.id}`}>
      <button type="button" className="w-full rounded-md text-left px-2.5 py-2 cursor-pointer hover:bg-bg-hover" onClick={onToggle} aria-expanded={open} data-testid={`swarm-queue-toggle-${q.id}`}>
        <div className="flex items-start gap-2">
          <svg aria-hidden="true" viewBox="0 0 10 10" className={`mt-1 h-2.5 w-2.5 shrink-0 fill-current text-muted ${open ? 'rotate-90' : ''}`}><path d="M3 1l5 4-5 4z" /></svg>
          <span className="font-semibold break-words [overflow-wrap:anywhere] min-w-0" data-testid={`swarm-queue-title-${q.id}`}>{q.title}</span>
          <span className="ml-auto text-[11px] text-muted shrink-0" data-testid={`swarm-queue-count-${q.id}`}>
            {total === q.posts.length ? `${q.posts.length} ${i18nT('components.swarmMode.messages')}` : i18nT('components.swarmMode.messages_filtered', { n: q.posts.length, total })}
          </span>
        </div>
        <div className="mt-0.5 flex flex-wrap gap-x-2 text-[11px] text-muted">
          {people.shown.length > 0 && (
            <span className="break-words min-w-0" data-testid={`swarm-queue-people-${q.id}`}>
              {people.shown.join(', ')}{people.more > 0 ? ` ${i18nT('components.swarmMode.and_more', { n: people.more })}` : ''}
            </span>
          )}
          {lastAt > 0 && <span className="shrink-0">{i18nT('components.swarmMode.last_activity')}: {timeAgo(lastAt)}</span>}
        </div>
        {!open && last && (
          <div className="mt-0.5 text-[11px] truncate" data-testid={`swarm-queue-preview-${q.id}`}>
            <span className="font-semibold">{who(last.who)}</span>: <span className="text-muted">{last.text}</span>
          </div>
        )}
      </button>
      {open && (
        <div className="border-t border-border px-2.5 pt-2 pb-2" data-testid={`swarm-queue-posts-${q.id}`}>
          {/* Bounded: a long thread scrolls inside its card, so the other cards and the reply box stay on screen. */}
          <div ref={scroller} tabIndex={0} role="region" aria-label={i18nT('components.swarmMode.thread_messages', { t: q.title })}
            className="max-h-[60cqh] min-h-[6rem] overflow-y-auto overscroll-contain pr-1 rounded focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent"
            onScroll={e => { const el = e.currentTarget; atBottom.current = el.scrollHeight - el.scrollTop - el.clientHeight < 24 }}
            data-testid={`swarm-queue-scroll-${q.id}`}>
            <ol className="space-y-1.5">
              {groupByAuthor(q.posts as Post[]).map(g => <MessageGroup key={g.posts[0].seq} id={g.id} posts={g.posts} roles={roles} />)}
            </ol>
          </div>
          {canPost && (
            <form className="mt-2 flex gap-1" onSubmit={e => { e.preventDefault(); if (!text.trim()) return; void onPost(text.trim()).then(() => { setText(''); setSent(true) }) }}>
              <input className="min-w-0 flex-1 rounded border border-border bg-bg px-1.5 py-0.5 text-[12px]" value={text} onChange={e => { setText(e.target.value); setSent(false) }}
                placeholder={q.note ? i18nT('components.swarmMode.note_placeholder') : i18nT('components.swarmMode.reply_placeholder')} data-testid={`swarm-queue-input-${q.id}`} />
              <button type="submit" disabled={posting} className="rounded border border-border px-2 text-[12px] cursor-pointer hover:bg-bg-hover disabled:opacity-50" data-testid={`swarm-queue-send-${q.id}`}>{i18nT('components.swarmMode.send')}</button>
            </form>
          )}
          {sent && <p className="text-[11px] text-muted" data-testid={`swarm-queue-sent-${q.id}`}>{i18nT('components.swarmMode.posted_wakes')}</p>}
        </div>
      )}
    </li>
  )
}

interface Author { id: string; name: string }

/** Everyone who wrote in *queues*: the person, then the facilitator, then the rest by slot. */
function activityAuthors(queues: Queue[]): Author[] {
  const names = new Map<string, string>()
  for (const q of queues) for (const p of q.posts) names.set(authorId(p), who(p.who))
  const rank = (id: string) => (id === 'person' ? 0 : roleOf(id, {}) === 'facilitator' ? 1 : 2)
  return [...names].map(([id, name]) => ({ id, name }))
    .sort((x, y) => rank(x.id) - rank(y.id) || compareText(x.id, y.id))
}

/**
 * Activity's filter by author: a button opens a checkbox per author (the person
 * and the facilitator included); picking any narrows every queue to those
 * authors' messages and hides queues with none. Clear drops the filter. Escape
 * closes the list and returns focus to its button.
 */
function AuthorFilter({ authors, picked, onChange, roles }: {
  authors: Author[]; picked: ReadonlySet<string>; onChange: (next: ReadonlySet<string>) => void; roles: Roles
}) {
  const [open, setOpen] = useState(false)
  const toggleRef = useRef<HTMLButtonElement | null>(null)
  const flip = (id: string) => {
    const next = new Set(picked)
    if (next.has(id)) next.delete(id); else next.add(id)
    onChange(next)
  }
  const names = authors.filter(a => picked.has(a.id)).map(a => a.name)
  const btn = 'rounded border border-border px-2 py-0.5 text-[12px] cursor-pointer hover:bg-bg-hover focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent'
  return (
    <div className="mb-2" data-testid="swarm-filter">
      <div className="flex flex-wrap items-center gap-1.5">
        <button ref={toggleRef} type="button" className={btn} aria-expanded={open} aria-controls="swarm-filter-list" onClick={() => setOpen(!open)} data-testid="swarm-filter-toggle">
          {i18nT('components.swarmMode.filter_by_agent')}{picked.size > 0 ? ` (${picked.size})` : ''}
        </button>
        {picked.size > 0 && (
          <>
            <span className="min-w-0 truncate text-[11px] text-muted" data-testid="swarm-filter-summary" title={names.join(', ')}>
              {i18nT('components.swarmMode.filter_showing', { names: capNames(names, 3).shown.join(', ') + (names.length > 3 ? ` ${i18nT('components.swarmMode.and_more', { n: names.length - 3 })}` : '') })}
            </span>
            <button type="button" className={btn} onClick={() => onChange(new Set())} data-testid="swarm-filter-clear">{i18nT('components.swarmMode.filter_clear')}</button>
          </>
        )}
      </div>
      {open && (
        <fieldset id="swarm-filter-list" className="mt-1 flex max-h-48 flex-wrap gap-x-3 gap-y-1 overflow-y-auto rounded border border-border bg-card px-2 py-1.5" data-testid="swarm-filter-list"
          onKeyDown={e => { if (e.key === 'Escape') { e.stopPropagation(); setOpen(false); toggleRef.current?.focus() } }}>
          <legend className="sr-only">{i18nT('components.swarmMode.filter_by_agent')}</legend>
          {authors.map(a => (
            <label key={a.id} className="inline-flex items-center gap-1 cursor-pointer" data-testid={`swarm-filter-option-${a.id}`}>
              <input type="checkbox" checked={picked.has(a.id)} onChange={() => flip(a.id)} data-testid={`swarm-filter-${a.id}`} />
              <span aria-hidden="true" className="inline-block h-2 w-2 rounded-full shrink-0" style={{ background: accentFor(a.id) }} />
              <span className="font-semibold">{a.name}</span>
              <span className="text-[10px] text-muted">{roleLabel[roleOf(a.id, roles)]()}</span>
            </label>
          ))}
        </fieldset>
      )}
    </div>
  )
}

function ActivityTab({ b, act, viewingOld }: { b: SwarmBoard; act: ReturnType<typeof useAct>; viewingOld: boolean }) {
  const [openId, setOpenId] = useState<string | null>(null)
  const [draft, setDraft] = useState('')
  const canPost = ['running', 'verifying'].includes(b.state) && !viewingOld
  const [picked, setPicked] = useState<ReadonlySet<string>>(new Set())
  const all: Queue[] = (b.threads ?? []).map(t => ({ id: `t-${t.thread}`, title: t.title, posts: t.posts }))
  const notes = [
    ...(b.asks ?? []).map(a => ({ ...a, tag: i18nT('components.swarmMode.tag_ask') })),
    ...(b.notes ?? []).map(x => ({ ...x, tag: i18nT('components.swarmMode.tag_note') })),
  ].sort((x, y) => x.seq - y.seq)
  all.push({ id: 'notes', title: i18nT('components.swarmMode.queue_notes'), posts: notes, note: true })
  const authors = activityAuthors(all)
  // A pick that no longer writes here (another run on screen) filters nothing.
  const active = new Set([...picked].filter(id => authors.some(a => a.id === id)))
  const queues = active.size === 0 ? all
    : all.map(q => ({ ...q, posts: q.posts.filter(p => active.has(authorId(p))) })).filter(q => q.posts.length > 0)
  const totals = new Map(all.map(q => [q.id, q.posts.length]))
  const post = async (q: Queue, text: string) => {
    if (q.note) await act.mutateAsync({ action: 'post', body: { note: text } })
    else await act.mutateAsync({ action: 'post', body: { thread: q.id.slice(2), text } })
  }
  const taken = new Set((b.threads ?? []).map(t => t.thread))
  return (
    <div className="px-3 py-2 text-[12px]" data-testid="swarm-threads">
      {act.isError && <ErrorNotice variant="inline" message={errMessage(act.error)} />}
      {authors.length > 1 && <AuthorFilter authors={authors} picked={active} onChange={setPicked} roles={b} />}
      {active.size > 0 && queues.length === 0 && <p className="text-muted" data-testid="swarm-filter-empty">{i18nT('components.swarmMode.filter_empty')}</p>}
      <ul className="space-y-2" data-testid="swarm-asks">
        {queues.map(q => <QueueView key={q.id} q={q} total={totals.get(q.id) ?? q.posts.length} open={openId === q.id} onToggle={() => setOpenId(openId === q.id ? null : q.id)}
          canPost={canPost} posting={act.isPending} onPost={text => post(q, text)} roles={b} />)}
      </ul>
      {canPost && (
        <form className="mt-2 flex gap-1" onSubmit={e => {
          e.preventDefault()
          const text = draft.trim()
          if (!text) return
          const id = threadId(text.split(/\s+/).slice(0, 5).join(' '), taken)
          void act.mutateAsync({ action: 'post', body: { thread: id, title: text.slice(0, 80), text } }).then(() => { setDraft(''); setOpenId(`t-${id}`) })
        }}>
          <input className="min-w-0 flex-1 rounded border border-border bg-bg px-1.5 py-0.5 text-[12px]" value={draft} onChange={e => setDraft(e.target.value)}
            placeholder={i18nT('components.swarmMode.new_thread_placeholder')} data-testid="swarm-new-thread-input" />
          <button type="submit" disabled={act.isPending} className="rounded border border-border px-2 text-[12px] cursor-pointer hover:bg-bg-hover disabled:opacity-50" data-testid="swarm-new-thread-send">{i18nT('components.swarmMode.send')}</button>
        </form>
      )}
    </div>
  )
}

/** How far a proposal stands from passing, for picking the leading one. */
const STANDING: Record<string, number> = { accepted: 5, evidence_missing: 4, unverified: 3, open: 2, challenged: 1 }

/** The proposal to show first: the one that ended the run, else the best standing one. */
function topProposal(proposals: SwarmProposal[]): SwarmProposal | undefined {
  const ended = proposals.find(p => p.ended_run)
  if (ended) return ended
  let best: SwarmProposal | undefined
  for (const p of proposals) {
    const rank = STANDING[p.status]
    if (rank === undefined) continue
    if (!best || rank > STANDING[best.status] || (rank === STANDING[best.status] && p.endorsed_by.length > best.endorsed_by.length)) best = p
  }
  return best
}

function Collapsible({ title, count, testId, children }: { title: string; count: number; testId: string; children: React.ReactNode }) {
  return (
    <details className="group border-t border-border px-3 py-1.5" data-testid={testId}>
      <summary className="flex cursor-pointer list-none items-center gap-1.5 py-0.5 text-[11px] font-semibold uppercase tracking-wide text-muted hover:text-text" data-testid={`${testId}-toggle`}>
        <span aria-hidden className="inline-block transition-transform group-open:rotate-90">{'\u25B8'}</span>
        <span>{title}</span>
        <span className="rounded bg-bg-hover px-1 font-mono text-[10px] normal-case tracking-normal">{count}</span>
      </summary>
      <div className="pt-1">{children}</div>
    </details>
  )
}

/** The board's formal record on Status: a summary row, then the full lists folded. */
function BoardRecord({ b }: { b: SwarmBoard }) {
  const proposals = b.proposals ?? []
  const findings = b.findings ?? []
  const refusals = b.refusals ?? []
  const top = topProposal(proposals)
  const counts: [string, number, string][] = [
    [i18nT('components.swarmMode.proposals'), proposals.length, 'proposals'],
    [i18nT('components.swarmMode.findings'), findings.length, 'findings'],
    [i18nT('components.swarmMode.refusals'), refusals.length, 'refusals'],
  ]
  return (
    <div data-testid="swarm-board-record">
      <div className="border-t border-border px-3 py-2 text-[12px]">
        <dl className="flex flex-wrap gap-x-3 gap-y-0.5" data-testid="swarm-board-summary">
          {counts.map(([label, count, key]) => (
            <div key={key} className="flex items-baseline gap-1">
              <dt className="text-muted">{label}</dt>
              <dd className="font-semibold tabular-nums" data-testid={`swarm-count-${key}`}>{count}</dd>
            </div>
          ))}
        </dl>
        {top && (
          <div className="mt-1.5">
            <h3 className="text-[11px] font-semibold uppercase tracking-wide text-muted mb-1">
              {i18nT(top.ended_run ? 'components.swarmMode.accepted_proposal' : 'components.swarmMode.leading_proposal')}
            </h3>
            <ProposalCard p={top} testId={top.ended_run ? 'swarm-accepted-proposal' : 'swarm-leading-proposal'} />
          </div>
        )}
      </div>
      <Collapsible title={i18nT('components.swarmMode.all_proposals')} count={proposals.length} testId="swarm-proposals">
        {proposals.length === 0 && <p className="text-[12px] text-muted">{i18nT('components.swarmMode.none_yet')}</p>}
        <ul className="space-y-1.5 text-[12px]">{proposals.map(p => (
          <li key={p.proposal}><ProposalCard p={p} testId={`swarm-proposal-${p.proposal}`} /></li>
        ))}</ul>
      </Collapsible>
      <Collapsible title={i18nT('components.swarmMode.findings')} count={findings.length} testId="swarm-findings">
        {findings.length === 0 && <p className="text-[12px] text-muted">{i18nT('components.swarmMode.none_yet')}</p>}
        <ul className="space-y-1.5 text-[12px]">{findings.map(f => (
          <li key={f.finding}>
            <span className="font-mono font-semibold">{f.finding}</span> <span className="text-muted">v{f.latest?.version} {i18nT('components.swarmMode.by')} {f.latest?.who}</span>
            <div>{f.latest?.text}</div>
            {(f.latest?.sources?.length ?? 0) > 0 && <div className="text-[11px] text-muted break-words">{f.latest!.sources.join(', ')}</div>}
          </li>
        ))}</ul>
      </Collapsible>
      {refusals.length > 0 && (
        <Collapsible title={i18nT('components.swarmMode.refusals')} count={refusals.length} testId="swarm-refusals">
          <ul className="text-[11px] text-muted">{refusals.map(r => <li key={r.seq}>{r.what}: {r.reason}</li>)}</ul>
        </Collapsible>
      )}
    </div>
  )
}

function RunsTab({ b, onView, act, confirm }: { b: SwarmBoard; onView: (run: number | null) => void; act: ReturnType<typeof useAct>; confirm: Confirm }) {
  const runs = b.runs ?? []
  const ended = runs.filter(r => ['accepted', 'stopped', 'expired'].includes(r.state))
  return (
    <div className="px-3 py-2 text-[12px]" data-testid="swarm-runs">
      {runs.length === 0 && <p className="text-muted">{i18nT('components.swarmMode.runs_empty')}</p>}
      {b.max_live_runs ? <p className="text-[11px] text-muted mb-1" data-testid="swarm-runs-cap">{i18nT('components.swarmMode.runs_cap', { n: b.max_live_runs })}</p> : null}
      {ended.length > 0 && (
        <p className="text-[11px] text-muted mb-1">
          {i18nT('components.swarmMode.purge_note')}{' '}
          <button type="button" className="rounded border border-border px-1.5 text-[11px] text-danger cursor-pointer hover:bg-bg-hover" data-testid="swarm-purge"
            onClick={() => {
              void confirm({ title: i18nT('components.swarmMode.purge_confirm', { number: ended.length }), confirmLabel: i18nT('components.swarmMode.purge') })
                .then(ok => { if (ok) act.mutate({ action: 'purge', body: { confirm: 'purge' } }) })
            }}>
            {i18nT('components.swarmMode.purge')}
          </button>
        </p>
      )}
      <ul>{[...runs].reverse().map(r => (
        <li key={r.run} className="flex items-start gap-2 py-1 border-b border-border last:border-0" data-testid={`swarm-run-${r.run}`}>
          <span className="font-semibold shrink-0">{i18nT('components.swarmMode.run_n', { n: r.run })}</span>
          {r.name && <span className="shrink-0 font-mono text-[11px]" data-testid={`swarm-run-name-${r.run}`}>{r.name}</span>}
          <span className="min-w-0 flex-1">
            <span className={stateTone[r.state] ?? ''} data-testid={`swarm-run-state-${r.run}`}>{r.state || i18nT('components.swarmMode.no_brief')}</span>
            {(r.members?.length ?? 0) > 0 && <span className="ml-2 text-muted">{r.members!.length} {i18nT('components.swarmMode.members').toLowerCase()}</span>}
            {r.spend !== null && r.spend !== undefined && <span className="ml-2 text-muted">{i18nT('components.swarmMode.spend')} {n(r.spend)}</span>}
            <span className="block truncate" title={r.objective}>{r.objective}</span>
            {r.outcome?.reason && <span className="block text-[11px] text-muted truncate">{r.outcome.reason}</span>}
          </span>
          {r.run === (b.run ?? b.current_run) ? (
            <span className="text-[11px] text-muted shrink-0">{i18nT('components.swarmMode.viewing')}</span>
          ) : (
            <button type="button" className="shrink-0 rounded border border-border px-1.5 text-[11px] cursor-pointer hover:bg-bg-hover" data-testid={`swarm-run-view-${r.run}`}
              onClick={() => onView(r.run)}>{i18nT('components.swarmMode.view_run')}</button>
          )}
        </li>
      ))}</ul>
    </div>
  )
}

/** What the goal waits on from a person (swarm_request), and where posters may post. */
function RequestsBlock({ b, act }: { b: SwarmBoard; act: ReturnType<typeof useAct> }) {
  const [answers, setAnswers] = useState<Record<string, string>>({})
  const open = b.requests ?? []
  return (
    <div className="mt-2 text-[12px]" data-testid="swarm-requests">
      {open.length > 0 && <h3 className="text-[11px] font-semibold uppercase tracking-wide text-muted mb-1">{i18nT('components.swarmMode.requests')}</h3>}
      {open.map(r => (
        <div key={r.id} className="mb-1" data-testid={`swarm-request-${r.id}`}>
          <div>{i18nT('components.swarmMode.request_item', { id: r.id, what: r.what, owner: r.owner, due: r.due || '-' })}</div>
          <div className="text-muted">{i18nT('components.swarmMode.request_unblocks', { unblocks: r.unblocks })}</div>
          <form className="mt-0.5 flex gap-1" onSubmit={e => { e.preventDefault(); const text = (answers[r.id] ?? '').trim(); if (text) act.mutate({ action: 'answer', body: { id: r.id, answer: text } }) }}>
            <input className="flex-1 rounded border border-border bg-bg px-1 text-[12px]" value={answers[r.id] ?? ''} onChange={e => setAnswers({ ...answers, [r.id]: e.target.value })} placeholder={i18nT('components.swarmMode.request_answer_placeholder')} aria-label={i18nT('components.swarmMode.request_answer_placeholder')} data-testid={`swarm-request-answer-${r.id}`} />
            <button type="submit" className="rounded border border-border px-2 text-[12px] cursor-pointer hover:bg-bg-hover" data-testid={`swarm-request-send-${r.id}`}>{i18nT('components.swarmMode.request_answer')}</button>
          </form>
        </div>
      ))}
      {b.destinations && (
        <p className="text-muted" data-testid="swarm-destinations">
          {i18nT('components.swarmMode.destinations')}: {b.destinations.length ? b.destinations.map(d => `slack:${d}`).join(', ') : i18nT('components.swarmMode.destinations_none')}
          {b.poster_dry_run ? ` (${i18nT('components.swarmMode.poster_dry_run')})` : ''}
        </p>
      )}
    </div>
  )
}

function useAct(root: string, run: () => number | undefined) {
  const queryClient = useQueryClient()
  return useMutation({
    // Every action names the run on screen; a board with one run has none to name.
    mutationFn: ({ action, body }: { action: Action; body?: object }) => {
      const r = run()
      return api.swarmAction(root, action, r ? { ...(body ?? {}), run: r } : body)
    },
    onSettled: () => { void queryClient.invalidateQueries({ queryKey: ['swarm-board', root] }) },
  })
}

export default function SwarmPanel({ root }: { root: string }) {
  const dispatch = useAppDispatch()
  const store = useAppStore()
  const [raiseTo, setRaiseTo] = useState('')
  const [tab, setTab] = useState<Tab>('status')
  const [run, setRun] = useState<number | null>(null)
  const board = useQuery({
    queryKey: ['swarm-board', root, run], queryFn: () => api.swarmBoard(root, run), refetchInterval: POLL_MS, retry: false,
  })
  const act = useAct(root, () => ((board.data?.runs?.length ?? 0) > 1 ? board.data?.run : undefined))
  const { confirm, confirmDialog } = useConfirm()
  if (board.isError) return <ErrorNotice className="m-3" message={errMessage(board.error)} />
  const b: SwarmBoard | undefined = board.data
  if (!b) return <p className="p-3 text-sm text-muted">{i18nT('components.swarmMode.loading')}</p>
  if (!b.exists) {
    return (
      <div className="p-3 text-[13px]" data-testid="swarm-panel-empty">
        <h2 className="font-semibold mb-1">{i18nT('components.swarmMode.title')}</h2>
        <p className="text-muted">{i18nT('components.swarmMode.empty')}</p>
      </div>
    )
  }
  if (b.state === 'board_corrupt') return <ErrorNotice className="m-3" message={i18nT('components.swarmMode.corrupt')} />
  // Only an ended run that is not the newest reads as history; any live run acts.
  const viewingOld = run !== null && run !== b.current_run && ['accepted', 'stopped', 'expired'].includes(b.state)
  const research = b.brief?.style === 'research'
  const openMember = (key: string) => openCrewSession(dispatch, key, true)
  const reopenMember = (row: SwarmSlot) => { void reopenCrewSession(dispatch, store.getState, row.session, row.title || row.slot, true) }
  const runsCount = b.runs?.length ?? 1
  return (
    <div className="h-full flex flex-col text-[13px]" data-testid="swarm-panel">
      <div className="px-3 pt-2 shrink-0">
        <div className="flex items-center gap-2">
          <h2 className="font-semibold">{i18nT('components.swarmMode.title')}</h2>
          {runsCount > 1 && <span className="text-[11px] text-muted" data-testid="swarm-run-label">{i18nT('components.swarmMode.run_n', { n: b.run ?? b.current_run ?? 1 })}</span>}
          <span className={`text-[12px] font-semibold ${stateTone[b.state] ?? ''}`} data-testid="swarm-state">{b.state}</span>
          {b.auto_started && <span className="text-[11px] text-muted" data-testid="swarm-auto-started">{i18nT('components.swarmMode.auto_started', { mode: b.auto_started === 'yolo' ? 'YOLO' : 'Trust all' })}</span>}
          <span className="text-[11px] text-muted">{research ? i18nT('components.swarmMode.style_research') : i18nT('components.swarmMode.style_free')}</span>
        </div>
        {b.outcome?.kind && (
          <p className="mt-1 text-[12px]" data-testid="swarm-outcome">{b.outcome.kind}: {b.outcome.reason}{b.outcome.proposal ? ` (${b.outcome.proposal})` : ''}</p>
        )}
        {viewingOld && (
          <p className="mt-1 text-[12px] text-warn-text" data-testid="swarm-viewing-old">{i18nT('components.swarmMode.viewing_old')}{' '}
            <button type="button" className="underline cursor-pointer" data-testid="swarm-back-to-current" onClick={() => setRun(null)}>{i18nT('components.swarmMode.back_to_current')}</button></p>
        )}
        <div role="tablist" className="mt-2 flex gap-1 border-b border-border" aria-label={i18nT('components.swarmMode.title')}>
          {TABS.map(t => (
            <button key={t} type="button" role="tab" aria-selected={tab === t} data-testid={`swarm-tab-${t}`}
              className={`px-2 py-1 text-[12px] cursor-pointer -mb-px border-b-2 ${tab === t ? 'border-accent font-semibold' : 'border-transparent text-muted hover:text-text'}`}
              onClick={() => setTab(t)}>{i18nT(TAB_LABEL_KEY[t])}{t === 'runs' && runsCount > 1 ? ` (${runsCount})` : ''}</button>
          ))}
        </div>
      </div>
      {/* A size container, so an open Activity card can cap its height at a share of the panel (60cqh). */}
      <div className="flex-1 overflow-y-auto [container-type:size]" role="tabpanel" data-testid={`swarm-tabpanel-${tab}`}>
        {tab === 'status' && <StatusTab b={b} act={act} raiseTo={raiseTo} setRaiseTo={setRaiseTo} viewingOld={viewingOld} onOpen={openMember} confirm={confirm} />}
        {tab === 'agents' && <AgentsTab b={b} root={root} onOpen={openMember} onReopen={reopenMember} />}
        {tab === 'activity' && <ActivityTab b={b} act={act} viewingOld={viewingOld} />}
        {tab === 'files' && <SwarmFilesTab root={root} b={b} run={run} />}
        {tab === 'runs' && <RunsTab b={b} act={act} confirm={confirm} onView={r => { setRun(r); setTab('status') }} />}
      </div>
      {confirmDialog}
    </div>
  )
}
