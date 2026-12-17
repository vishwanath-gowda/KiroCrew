/**
 * Swarm mode's side panel (rfc-swarm-mode.md 5.1, 5.11, 7): the brief and its Start
 * button, the run's state, spend against the best-effort budget, time left and the
 * member cap; members with their dispatch state (open a member to read or steer it
 * in its own chat); the board's threads, versioned findings and proposals; asks,
 * notes and refusals; Pause, Resume, Stop and a budget raise; and in research mode
 * the check and the Add member button.
 *
 * Its own component: `ConductorModeCrewPanel` is not edited. It calls only the
 * swarm routes (`GET/POST /api/chat/slots/{slot}/swarm...`).
 */
import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../../../api/client'
import type { SwarmBoard, SwarmBrief, SwarmSlot } from '../../../types/swarm'
import { useAppDispatch } from '../../../store'
import { i18nT } from '../../../i18n/t'
import ErrorNotice from '../../../components/ErrorNotice'
import { errMessage } from '../../../utils/thunkError'
import { openCrewSession } from './CrewWorkerList'

const POLL_MS = 2000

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
  budget_reached: 'text-warning', accepted: 'text-success', stopped: 'text-muted', expired: 'text-muted',
}

function Section({ title, testId, children }: { title: string; testId: string; children: React.ReactNode }) {
  return (
    <section className="border-t border-border px-3 py-2" data-testid={testId}>
      <h3 className="text-[11px] font-semibold uppercase tracking-wide text-muted mb-1">{title}</h3>
      {children}
    </section>
  )
}

function BriefEditor({ brief, onStart, starting, enabled }: {
  brief: SwarmBrief; onStart: (edits: Partial<SwarmBrief>) => void; starting: boolean; enabled: boolean
}) {
  const [style, setStyle] = useState(brief.style)
  const [atStart, setAtStart] = useState(brief.members_at_start)
  const [cap, setCap] = useState(brief.member_cap)
  const [minutes, setMinutes] = useState(brief.time_limit_min)
  const [budget, setBudget] = useState(brief.budget_credits === null ? '' : String(brief.budget_credits))
  const [tools, setTools] = useState(brief.tools)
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
        <input className={field} type="number" min={2} max={12} value={atStart} onChange={e => setAtStart(Number(e.target.value))} data-testid="swarm-brief-at-start" />
      </label>
      <label>{i18nT('components.swarmMode.member_cap')}
        <input className={field} type="number" min={2} max={12} value={cap} onChange={e => setCap(Number(e.target.value))} data-testid="swarm-brief-cap" />
      </label>
      <label>{i18nT('components.swarmMode.time_limit')}
        <input className={field} type="number" min={1} max={1440} value={minutes} onChange={e => setMinutes(Number(e.target.value))} data-testid="swarm-brief-minutes" />
      </label>
      <label>{i18nT('components.swarmMode.budget')}
        <input className={field} type="number" min={0} value={budget} placeholder={i18nT('components.swarmMode.no_budget')} onChange={e => setBudget(e.target.value)} data-testid="swarm-brief-budget" />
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
        })}
      >{starting ? i18nT('components.swarmMode.starting') : i18nT('components.swarmMode.start')}</button>
    </div>
  )
}

function MemberRow({ row, onOpen }: { row: SwarmSlot; onOpen: (key: string) => void }) {
  return (
    <li className="flex items-center gap-2 py-0.5 text-[12px]" data-testid={`swarm-member-${row.slot}`}>
      <span className="font-mono font-semibold w-7">{row.slot}</span>
      <span className="text-muted">{row.state}{row.replaced ? ` (${i18nT('components.swarmMode.replacement')})` : ''}</span>
      {(row.dispatch_note || row.reason) && <span className="truncate text-[11px] text-warning" title={row.dispatch_note || row.reason}>{row.dispatch_note || row.reason}</span>}
      {row.session && row.state !== 'closed' && (
        <button type="button" className="ml-auto rounded border border-border px-1.5 text-[11px] cursor-pointer hover:bg-bg-hover" onClick={() => onOpen(row.session)} data-testid={`swarm-open-${row.slot}`}>
          {i18nT('components.swarmMode.open_member')}
        </button>
      )}
    </li>
  )
}

export default function SwarmPanel({ root }: { root: string }) {
  const dispatch = useAppDispatch()
  const queryClient = useQueryClient()
  const [raiseTo, setRaiseTo] = useState('')
  const board = useQuery({
    queryKey: ['swarm-board', root], queryFn: () => api.swarmBoard(root), refetchInterval: POLL_MS, retry: false,
  })
  const act = useMutation({
    mutationFn: ({ action, body }: { action: 'start' | 'stop' | 'pause' | 'resume' | 'budget' | 'recruit'; body?: object }) =>
      api.swarmAction(root, action, body),
    onSettled: () => { void queryClient.invalidateQueries({ queryKey: ['swarm-board', root] }) },
  })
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
  const live = ['running', 'verifying', 'budget_reached'].includes(b.state)
  const held = (b.hold?.reasons ?? []).includes('person')
  const research = b.brief?.style === 'research'
  const openMember = (key: string) => openCrewSession(dispatch, key, true)
  return (
    <div className="h-full overflow-y-auto text-[13px]" data-testid="swarm-panel">
      <div className="px-3 py-2">
        <div className="flex items-center gap-2">
          <h2 className="font-semibold">{i18nT('components.swarmMode.title')}</h2>
          <span className={`text-[12px] font-semibold ${stateTone[b.state] ?? ''}`} data-testid="swarm-state">{b.state}</span>
          <span className="text-[11px] text-muted">{research ? i18nT('components.swarmMode.style_research') : i18nT('components.swarmMode.style_free')}</span>
        </div>
        {b.state !== 'proposed' && (
          <dl className="mt-1 grid grid-cols-2 gap-x-2 text-[12px]" data-testid="swarm-status">
            <dt className="text-muted">{i18nT('components.swarmMode.time_left')}</dt><dd data-testid="swarm-time-left">{fmtSecs(b.seconds_left)}</dd>
            <dt className="text-muted">{i18nT('components.swarmMode.members')}</dt><dd data-testid="swarm-member-count">{b.members_planned ?? 0} / {b.member_cap ?? '-'}</dd>
            <dt className="text-muted">{i18nT('components.swarmMode.spend')}</dt>
            <dd data-testid="swarm-spend">{n((b.spend?.settled ?? 0) + (b.spend?.in_flight ?? 0))} / {b.budget === null || b.budget === undefined ? i18nT('components.swarmMode.no_budget') : n(b.budget)}</dd>
            <dt className="text-muted">{i18nT('components.swarmMode.reserve')}</dt><dd>{n(b.spend?.reserve)} ({n(b.spend?.margin)} + {n(b.spend?.rate)}/s)</dd>
            {!!b.spend?.over && <><dt className="text-warning">{i18nT('components.swarmMode.over')}</dt><dd className="text-warning">{n(b.spend.over)}</dd></>}
            {(b.hold?.reasons?.length ?? 0) > 0 && <><dt className="text-muted">{i18nT('components.swarmMode.held')}</dt><dd>{b.hold!.reasons.join(', ')}</dd></>}
          </dl>
        )}
        {act.isError && <ErrorNotice variant="inline" message={errMessage(act.error)} />}
        {live && (
          <div className="mt-2 flex flex-wrap gap-1.5">
            <button type="button" className="rounded border border-border px-2 py-0.5 text-[12px] cursor-pointer hover:bg-bg-hover" data-testid={held ? 'swarm-resume' : 'swarm-pause'}
              onClick={() => act.mutate({ action: held ? 'resume' : 'pause' })}>{held ? i18nT('components.swarmMode.resume') : i18nT('components.swarmMode.pause')}</button>
            <button type="button" className="rounded border border-border px-2 py-0.5 text-[12px] text-danger cursor-pointer hover:bg-bg-hover" data-testid="swarm-stop"
              onClick={() => act.mutate({ action: 'stop' })}>{i18nT('components.swarmMode.stop')}</button>
            {b.budget !== null && b.budget !== undefined && (
              <span className="flex items-center gap-1">
                <input type="number" className="w-16 rounded border border-border bg-bg px-1 text-[12px]" value={raiseTo} onChange={e => setRaiseTo(e.target.value)} placeholder={n(b.budget)} data-testid="swarm-raise-input" />
                <button type="button" className="rounded border border-border px-2 py-0.5 text-[12px] cursor-pointer hover:bg-bg-hover" data-testid="swarm-raise"
                  onClick={() => { if (raiseTo) act.mutate({ action: 'budget', body: { to: Number(raiseTo) } }) }}>{i18nT('components.swarmMode.raise')}</button>
              </span>
            )}
          </div>
        )}
        {b.outcome?.kind && (
          <p className="mt-2 text-[12px]" data-testid="swarm-outcome">{b.outcome.kind}: {b.outcome.reason}{b.outcome.proposal ? ` (${b.outcome.proposal})` : ''}</p>
        )}
      </div>
      <Section title={i18nT('components.swarmMode.brief')} testId="swarm-brief">
        <ul className="text-[12px] space-y-0.5">{(b.brief_lines ?? []).map((line, i) => <li key={i}>{line}</li>)}</ul>
        {b.state === 'proposed' && b.brief && (
          <div className="mt-2">
            <BriefEditor brief={b.brief} enabled={b.start_enabled !== false} starting={act.isPending}
              onStart={edits => act.mutate({ action: 'start', body: { brief: edits } })} />
          </div>
        )}
      </Section>
      {(b.members?.length ?? 0) > 0 && (
        <Section title={i18nT('components.swarmMode.members')} testId="swarm-members">
          <ul>{b.members!.map(row => <MemberRow key={row.slot} row={row} onOpen={openMember} />)}</ul>
          {(b.slots ?? []).some(s => s.interrupted.length) && (
            <p className="text-[11px] text-muted mt-1">{i18nT('components.swarmMode.interrupted')}: {(b.slots ?? []).flatMap(s => s.interrupted.map(x => x.title)).join(', ')}</p>
          )}
        </Section>
      )}
      {research && (b.checkers?.length || b.check || (b.checks?.length ?? 0) > 0) ? (
        <Section title={i18nT('components.swarmMode.checks')} testId="swarm-checks">
          {b.check && <p className="text-[12px]">{i18nT('components.swarmMode.checking')} {b.check.proposal} ({b.check.slot})</p>}
          <ul>{(b.checkers ?? []).map(row => <MemberRow key={row.slot} row={row} onOpen={openMember} />)}</ul>
          <ul className="text-[12px]">{(b.checks ?? []).map(c => <li key={c.seq}>{c.proposal}: {c.result} {c.evidence}</li>)}</ul>
          {b.checks_left === 0 && live && <p className="text-[12px] text-warning">{i18nT('components.swarmMode.no_checks_left')}</p>}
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
      {((b.asks?.length ?? 0) > 0 || (b.notes?.length ?? 0) > 0) && (
        <Section title={i18nT('components.swarmMode.asks_notes')} testId="swarm-asks">
          <ul className="text-[12px] space-y-0.5">
            {(b.asks ?? []).map(a => <li key={`a${a.seq}`}><span className="font-mono">{a.who}</span> {i18nT('components.swarmMode.asks')}: {a.text}</li>)}
            {(b.notes ?? []).map(x => <li key={`n${x.seq}`} className="text-muted">{i18nT('components.swarmMode.note')}: {x.text}</li>)}
          </ul>
        </Section>
      )}
      {(b.proposals?.length ?? 0) > 0 && (
        <Section title={i18nT('components.swarmMode.proposals')} testId="swarm-proposals">
          <ul className="space-y-1.5 text-[12px]">{b.proposals!.map(p => (
            <li key={p.proposal} data-testid={`swarm-proposal-${p.proposal}`}>
              <div><span className="font-mono font-semibold">{p.proposal}</span> <span className="text-muted">{i18nT('components.swarmMode.by')} {p.by}</span> <span className="font-semibold">{p.status}</span></div>
              <div>{p.text}</div>
              <div className="text-[11px] text-muted">
                {i18nT('components.swarmMode.cites')}: {Object.entries(p.cites).map(([f, v]) => `${f} v${v}`).join(', ')}
                {' | '}{i18nT('components.swarmMode.endorsed')}: {p.endorsed_by.join(', ') || '-'} ({p.endorsed_by.length}/{p.live_voters.length})
                {p.open_challenges.length > 0 && <> | {i18nT('components.swarmMode.challenged')}: {p.open_challenges.map(c => c.by).join(', ')}</>}
              </div>
            </li>
          ))}</ul>
        </Section>
      )}
      {(b.findings?.length ?? 0) > 0 && (
        <Section title={i18nT('components.swarmMode.findings')} testId="swarm-findings">
          <ul className="space-y-1.5 text-[12px]">{b.findings!.map(f => (
            <li key={f.finding}>
              <span className="font-mono font-semibold">{f.finding}</span> <span className="text-muted">v{f.latest?.version} {i18nT('components.swarmMode.by')} {f.latest?.who}</span>
              <div>{f.latest?.text}</div>
              {(f.latest?.sources?.length ?? 0) > 0 && <div className="text-[11px] text-muted truncate">{f.latest!.sources.join(', ')}</div>}
            </li>
          ))}</ul>
        </Section>
      )}
      {(b.threads?.length ?? 0) > 0 && (
        <Section title={i18nT('components.swarmMode.threads')} testId="swarm-threads">
          <ul className="space-y-1.5 text-[12px]">{b.threads!.map(t => (
            <li key={t.thread}>
              <div className="font-semibold">{t.title}</div>
              <ul className="pl-2 border-l border-border">{t.posts.map(p => <li key={p.seq}><span className="font-mono">{p.who}</span>: {p.text}</li>)}</ul>
            </li>
          ))}</ul>
        </Section>
      )}
      {(b.refusals?.length ?? 0) > 0 && (
        <Section title={i18nT('components.swarmMode.refusals')} testId="swarm-refusals">
          <ul className="text-[11px] text-muted">{b.refusals!.map(r => <li key={r.seq}>{r.what}: {r.reason}</li>)}</ul>
        </Section>
      )}
    </div>
  )
}
