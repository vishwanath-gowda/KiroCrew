/**
 * Swarm mode's UI pieces (rfc-swarm-mode.md 5.1, 5.11): the catalog facts, the
 * picker filter, the composer chip and the Swarm panel's brief, Start and board.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, screen, cleanup, fireEvent, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { configureStore } from '@reduxjs/toolkit'

import { api } from '../api/client'
import { isSwarmAgent, isSwarmRoot, resetSwarmCatalog, setSwarmCatalog, swarmAgent, swarmRootOf } from '../lib/swarmMode'
import { setCrewModeCatalog, resetCrewModeCatalog, withoutConductors, crewModeView } from '../lib/crewMode'
import { SwarmModeChip } from '../components/SwarmModeChip'
import SwarmPanel from '../pages/chat/command-center/SwarmPanel'
import type { SwarmBoard } from '../types/swarm'
import { accentFor, capNames, groupByAuthor, hueFor, roleOf } from '../pages/chat/command-center/swarmAttribution'

const AGENTS = ['kirocrew-swarm', 'kirocrew-swarm-member-open', 'kirocrew-swarm-member-read']

beforeEach(() => { resetSwarmCatalog(); resetCrewModeCatalog() })
afterEach(() => { cleanup(); vi.restoreAllMocks() })

describe('swarm catalog facts', () => {
  it('offers the chip only while the gateway names a facilitator', () => {
    setSwarmCatalog(AGENTS, '')
    expect(swarmAgent()).toBe('')
    setSwarmCatalog(AGENTS, 'kirocrew-swarm')
    expect(swarmAgent()).toBe('kirocrew-swarm')
  })

  it('classifies a root only, never a created session or a crewmate', () => {
    setSwarmCatalog(AGENTS, 'kirocrew-swarm')
    expect(isSwarmRoot({ agent: 'kirocrew-swarm', agent_kind: 'template' })).toBe(true)
    expect(isSwarmRoot({ agent: 'kirocrew-swarm', created_by: 'x' })).toBe(false)
    expect(isSwarmRoot({ agent: 'kirocrew-swarm', agent_kind: 'member' })).toBe(false)
    expect(isSwarmRoot({ agent: 'kirocrew' })).toBe(false)
  })

  it('leaves swarm agents out of a chat picker and keeps every other row', () => {
    setCrewModeCatalog('kirocrew-conductor', ['kirocrew-conductor'], 'kirocrew')
    setSwarmCatalog(AGENTS, 'kirocrew-swarm')
    const rows = ['kirocrew', 'kirocrew-conductor', ...AGENTS, 'my-agent'].map(name => ({ name, selection_kind: 'template' as const }))
    expect(withoutConductors(rows).map(r => r.name)).toEqual(['kirocrew', 'my-agent'])
    expect(isSwarmAgent('kirocrew-swarm-member-read')).toBe(true)
  })
})

describe('SwarmModeChip', () => {
  it('turns on when off and off when pressed', () => {
    const on = vi.fn(); const off = vi.fn()
    const { rerender } = render(<SwarmModeChip onTurnOn={on} onTurnOff={off} />)
    fireEvent.click(screen.getByTestId('swarm-mode-chip'))
    expect(on).toHaveBeenCalledOnce()
    rerender(<SwarmModeChip onTurnOn={on} onTurnOff={off} pressed />)
    fireEvent.click(screen.getByTestId('swarm-mode-chip'))
    expect(off).toHaveBeenCalledOnce()
  })
})

const BRIEF = { objective: 'o', done_when: 'd', style: 'free' as const, style_reason: 'r', members_at_start: 3, member_cap: 5, time_limit_min: 30, budget_credits: 40, memory: 'none', tools: 'read-only', quiet_secs: 300, max_checks: 2, check_limit_min: 10 }

function renderPanel(board: SwarmBoard) {
  vi.spyOn(api, 'swarmBoard').mockResolvedValue(board)
  const action = vi.spyOn(api, 'swarmAction').mockResolvedValue({ ok: true })
  const store = configureStore({ reducer: { chat: (s: Record<string, unknown> = {}) => s } })
  render(
    <Provider store={store}>
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <SwarmPanel root="root-1" />
      </QueryClientProvider>
    </Provider>,
  )
  return action
}

describe('SwarmPanel', () => {
  it('asks for a brief when there is none', async () => {
    renderPanel({ exists: false, state: '' })
    expect(await screen.findByTestId('swarm-panel-empty')).toBeTruthy()
  })

  it('sends the edited style with Start', async () => {
    const action = renderPanel({ exists: true, state: 'proposed', brief: BRIEF, brief_lines: ['Objective: o'], start_enabled: true })
    fireEvent.change(await screen.findByTestId('swarm-brief-style'), { target: { value: 'research' } })
    fireEvent.click(screen.getByTestId('swarm-start'))
    await waitFor(() => expect(action).toHaveBeenCalled())
    expect(action.mock.calls[0][1]).toBe('start')
    expect((action.mock.calls[0][2] as { brief: { style: string } }).brief.style).toBe('research')
  })

  it('shows the running board with its controls', async () => {
    renderPanel({
      exists: true, state: 'running', brief: BRIEF, brief_lines: [], seconds_left: 90, members_planned: 2, member_cap: 5, budget: 40,
      spend: { settled: 1, in_flight: 0.5, reserve: 1.3, margin: 0.5, rate: 0.05 },
      members: [{ slot: 'm1', role: 'member', state: 'joined', session: 's1', attempts: 1, replaced: false, reason: '', interrupted: [] }],
      slots: [{ slot: 'm1', role: 'member', state: 'joined', session: 's1', attempts: 1, replaced: false, reason: '', interrupted: [] }], threads: [{ thread: 'plan', title: 'Plan', posts: [{ seq: 1, who: 'm1', text: 'split' }] }],
      findings: [], proposals: [], hold: { reasons: [], owed: 0 },
    })
    expect(await screen.findByTestId('swarm-state')).toHaveTextContent('running')
    expect(screen.getByTestId('swarm-time-left')).toHaveTextContent('1:30')
    expect(screen.getByTestId('swarm-spend')).toHaveTextContent('1.5 / 40')
    expect(screen.getByTestId('swarm-pause')).toBeTruthy()
    expect(screen.getByTestId('swarm-stop')).toBeTruthy()
    fireEvent.click(screen.getByTestId('swarm-tab-agents'))
    expect(screen.getByTestId('swarm-member-m1')).toBeTruthy()
    fireEvent.click(screen.getByTestId('swarm-tab-activity'))
    expect(screen.getByTestId('swarm-threads')).toHaveTextContent('split')
  })

  it('lists agents with state, spend and last activity, and opens a closed one read-only', async () => {
    renderPanel({
      exists: true, state: 'accepted', brief: BRIEF, brief_lines: [], hold: { reasons: [], owed: 0 }, budget: 40,
      spend: { settled: 3, in_flight: 0, by: { facilitator: 0.5, m1: 2.5 }, final: true },
      slots: [{ slot: 'm1', role: 'member', state: 'closed', session: 's1', attempts: 1, replaced: false, reason: 'run ended', interrupted: [], writes: 4, last_at: Date.now() / 1000 - 30, last_kind: 'endorse' }],
      members: [], threads: [], findings: [], proposals: [],
    })
    expect(await screen.findByTestId('swarm-spend')).toHaveTextContent('3 / 40')
    expect(screen.getByTestId('swarm-spend-final')).toBeTruthy()
    expect(screen.queryByTestId('swarm-spend-estimated')).toBeNull()
    fireEvent.click(screen.getByTestId('swarm-tab-agents'))
    expect(screen.getByTestId('swarm-agent-spend-m1')).toHaveTextContent('2.5')
    expect(screen.getByTestId('swarm-agent-spend-facilitator')).toHaveTextContent('0.5')
    expect(screen.getByTestId('swarm-agent-last-m1')).toHaveTextContent('endorse')
    expect(screen.queryByTestId('swarm-open-m1')).toBeNull()
    expect(screen.getByTestId('swarm-reopen-m1')).toBeTruthy()
  })

  it('marks the part of a final spend booked at the live estimate (F1)', async () => {
    renderPanel({
      exists: true, state: 'expired', brief: BRIEF, brief_lines: [], hold: { reasons: [], owed: 0 }, budget: 40,
      spend: { settled: 0.0588, in_flight: 0, by: { m1: 0.0294, m2: 0.0294 }, final: true, estimated: 0.0588 },
      slots: [], members: [], threads: [], findings: [], proposals: [],
    })
    expect(await screen.findByTestId('swarm-spend-estimated')).toHaveTextContent('estimated')
  })

  it('shows the proposal that ended the run on Status, then every proposal folded below', async () => {
    const prop = (id: string, status: string, ended: boolean) => ({
      proposal: id, by: 'm1', text: `text ${id}`, cites: { f1: 1 }, status, endorsed_by: ['m2'], open_challenges: [], live_voters: ['m2', 'm3'],
      need_majority: 2, need_quiet: 1, quiet_deadline: 0, stale_cites: [], verdict: '', ended_run: ended,
    })
    renderPanel({
      exists: true, state: 'accepted', brief: BRIEF, brief_lines: [], hold: { reasons: [], owed: 0 }, slots: [],
      outcome: { kind: 'accepted', reason: 'proposal p5 passed the completion rule', proposal: 'p5' },
      proposals: [prop('p5', 'accepted', true), prop('p6', 'passed', false)],
    })
    expect(await screen.findByTestId('swarm-accepted-proposal')).toHaveTextContent('text p5')
    expect(screen.getByTestId('swarm-next-run-hint')).toBeTruthy()
    expect(screen.queryByTestId('swarm-tab-board')).toBeNull()
    expect(screen.getByTestId('swarm-count-proposals')).toHaveTextContent('2')
    expect(screen.getByTestId('swarm-proposals').tagName).toBe('DETAILS')
    expect(screen.getByTestId('swarm-proposal-p5')).toHaveTextContent('ended the run')
    expect(screen.getByTestId('swarm-proposal-p6')).toHaveTextContent('also passed')
  })

  it('leads Status with the best standing proposal and folds findings and refusals', async () => {
    const prop = (id: string, status: string, endorsed: string[]) => ({
      proposal: id, by: 'm1', text: `text ${id}`, cites: { f1: 1 }, status, endorsed_by: endorsed, open_challenges: [], live_voters: ['m2', 'm3'],
      need_majority: 2, need_quiet: 1, quiet_deadline: 0, stale_cites: [], verdict: '',
    })
    renderPanel({
      exists: true, state: 'running', brief: BRIEF, brief_lines: [], hold: { reasons: [], owed: 0 }, slots: [],
      proposals: [prop('p1', 'challenged', ['m2', 'm3']), prop('p2', 'open', ['m2']), prop('p3', 'withdrawn', [])],
      findings: [{ finding: 'f1', versions: [], latest: { version: 2, who: 'm2', text: 'hit rate 89%', sources: ['trace: 20 tabs'], seq: 4 } }],
      refusals: [{ seq: 9, what: 'post', reason: 'not a member' }],
    })
    expect(await screen.findByTestId('swarm-leading-proposal')).toHaveTextContent('text p2')
    expect(screen.queryByTestId('swarm-accepted-proposal')).toBeNull()
    expect(screen.getByTestId('swarm-count-findings')).toHaveTextContent('1')
    expect(screen.getByTestId('swarm-count-refusals')).toHaveTextContent('1')
    expect(screen.getByTestId('swarm-findings')).toHaveTextContent(/f1\s*v2 by m2/)
    expect(screen.getByTestId('swarm-findings')).toHaveTextContent('trace: 20 tabs')
    expect(screen.getByTestId('swarm-refusals')).toHaveTextContent('post: not a member')
  })

  it('shows the brief as a card with the objective as its heading and labelled fields', async () => {
    renderPanel({
      exists: true, state: 'proposed', brief: BRIEF, start_enabled: true,
      brief_lines: [
        'Name: cache-1', 'Objective: Which cache?', 'Done when: one proposal passes; findings cite traces',
        'Style: free: an open question', 'Members: 3 at start, cap 5 (at most 5 live, 10 sessions over the run)',
        'Time limit: 30 minutes from Start', 'Budget: 40 credits (best-effort: a running turn can go over it)',
        'Tools: read-only', 'Memory: none', "Model: the gateway's default",
        'Research mode: an accepted proposal is re-checked by up to 2 independent checkers (10 min each); only you add members.',
      ],
    })
    const card = await screen.findByTestId('swarm-brief-card')
    expect(screen.getByTestId('swarm-brief-field-objective').tagName).toBe('H4')
    expect(screen.getByTestId('swarm-brief-field-objective')).toHaveTextContent('Which cache?')
    expect(screen.getByTestId('swarm-brief-field-name')).toHaveTextContent('cache-1')
    expect(screen.getByTestId('swarm-brief-field-done-when').querySelectorAll('li')).toHaveLength(2)
    expect(screen.getByTestId('swarm-brief-field-style')).toHaveTextContent('freean open question')
    expect(screen.getByTestId('swarm-brief-setup')).toHaveTextContent('Members')
    expect(screen.getByTestId('swarm-brief-limits')).toHaveTextContent(/Budget\s*40 credits \(best-effort/)
    expect(screen.getByTestId('swarm-brief-rules')).toHaveTextContent(/Research mode: an accepted proposal/)
    expect(card).toHaveTextContent('Which cache?')
  })

  it('shows AWS blocked on the card as soon as Block AWS is ticked, before Start (F5)', async () => {
    const open = 'AWS: open: members get credentials through creds-agent'
    const blocked = 'AWS: blocked for members (Block AWS access): no creds-agent, no AWS profiles'
    const action = renderPanel({
      exists: true, state: 'proposed', brief: BRIEF, start_enabled: true, run: 1,
      brief_lines: ['Objective: o', open], brief_aws_lines: { open, blocked },
    })
    const aws = () => screen.getByTestId('swarm-brief-field-aws')
    expect(await screen.findByTestId('swarm-brief-card')).toBeTruthy()
    expect(aws()).toHaveTextContent(/^open: members get credentials through creds-agent/)
    fireEvent.click(screen.getByTestId('swarm-brief-block-aws'))
    expect(aws()).toHaveTextContent(/^blocked for members \(Block AWS access\)/)
    fireEvent.click(screen.getByTestId('swarm-brief-block-aws'))
    expect(aws()).toHaveTextContent(/^open:/)
    expect(action).not.toHaveBeenCalled()
  })

  it('posts into a queue and starts a new thread from Activity', async () => {
    const action = renderPanel({
      exists: true, state: 'running', brief: BRIEF, brief_lines: [], hold: { reasons: [], owed: 0 }, slots: [],
      threads: [{ thread: 'plan', title: 'Plan', posts: [{ seq: 1, who: 'm1', text: 'split' }] }],
      asks: [{ seq: 2, who: 'm2', text: 'mobile too?' }], notes: [],
    })
    fireEvent.click(await screen.findByTestId('swarm-tab-activity'))
    fireEvent.click(screen.getByTestId('swarm-queue-toggle-t-plan'))
    fireEvent.change(screen.getByTestId('swarm-queue-input-t-plan'), { target: { value: 'try both' } })
    fireEvent.click(screen.getByTestId('swarm-queue-send-t-plan'))
    await waitFor(() => expect(action).toHaveBeenCalledWith('root-1', 'post', { thread: 'plan', text: 'try both' }))
    fireEvent.click(screen.getByTestId('swarm-queue-toggle-notes'))
    expect(screen.getByTestId('swarm-queue-posts-notes')).toHaveTextContent('mobile too?')
    fireEvent.change(screen.getByTestId('swarm-queue-input-notes'), { target: { value: 'no, web only' } })
    fireEvent.click(screen.getByTestId('swarm-queue-send-notes'))
    await waitFor(() => expect(action).toHaveBeenCalledWith('root-1', 'post', { note: 'no, web only' }))
    fireEvent.change(screen.getByTestId('swarm-new-thread-input'), { target: { value: 'Everyone: cost first' } })
    fireEvent.click(screen.getByTestId('swarm-new-thread-send'))
    await waitFor(() => expect(action).toHaveBeenCalledWith('root-1', 'post', { thread: 'everyone-cost-first', title: 'Everyone: cost first', text: 'Everyone: cost first' }))
  })

  it('renders each queue as a collapsed card and attributes every message', async () => {
    renderPanel({
      exists: true, state: 'running', brief: BRIEF, brief_lines: [], hold: { reasons: [], owed: 0 },
      slots: [{ slot: 'm1', name: 'ada', role: 'member', state: 'bound', session: 's1', attempts: 1, replaced: false, reason: '', interrupted: [] },
        { slot: 'c1', role: 'checker', state: 'bound', session: 's2', attempts: 1, replaced: false, reason: '', interrupted: [] }],
      threads: [{ thread: 'plan', title: 'Plan', posts: [
        { seq: 1, who: 'ada', slot: 'm1', text: 'first', at: 1000 }, { seq: 2, who: 'ada', slot: 'm1', text: 'second' },
        { seq: 3, who: 'c1', slot: 'c1', text: 'checked' }, { seq: 4, who: 'person', slot: 'person', text: 'thanks' },
        { seq: 5, who: 'facilitator', slot: 'facilitator', text: 'noted' }] }],
      asks: [{ seq: 6, who: 'ada', slot: 'm1', text: 'mobile too?' }], notes: [],
    })
    fireEvent.click(await screen.findByTestId('swarm-tab-activity'))
    const card = screen.getByTestId('swarm-queue-t-plan')
    expect(screen.queryByTestId('swarm-queue-posts-t-plan')).toBeNull()
    expect(within(card).getByTestId('swarm-queue-count-t-plan')).toHaveTextContent('5')
    expect(within(card).getByTestId('swarm-queue-people-t-plan')).toHaveTextContent('ada, c1, you, facilitator')
    expect(within(card).getByTestId('swarm-queue-preview-t-plan')).toHaveTextContent('noted')
    fireEvent.click(screen.getByTestId('swarm-queue-toggle-t-plan'))
    const posts = screen.getByTestId('swarm-queue-posts-t-plan')
    expect(within(posts).getAllByTestId('swarm-msg-author').map(e => e.textContent)).toEqual(['ada', 'c1', 'you', 'facilitator'])
    expect(within(posts).getAllByTestId('swarm-msg-role').map(e => e.textContent)).toEqual(['member', 'checker', 'person', 'facilitator'])
    expect(within(screen.getByTestId('swarm-msg-group-m1')).getByTestId('swarm-msg-1')).toHaveTextContent('first')
    expect(within(screen.getByTestId('swarm-msg-group-m1')).getByTestId('swarm-msg-2')).toHaveTextContent('second')
    expect(screen.getByTestId('swarm-msg-group-person').className).toContain('bg-accent-subtle')
    fireEvent.click(screen.getByTestId('swarm-queue-toggle-notes'))
    expect(within(screen.getByTestId('swarm-queue-posts-notes')).getByTestId('swarm-msg-tag')).toHaveTextContent('ask')
  })

  it('lists runs and opens an earlier one read-only', async () => {
    const board = vi.spyOn(api, 'swarmBoard').mockImplementation(async (_root, run) => ({
      exists: true, state: run === 1 ? 'stopped' : 'proposed', brief: BRIEF, brief_lines: [], hold: { reasons: [], owed: 0 }, start_enabled: true,
      runs: [{ run: 1, state: 'stopped', objective: 'first' }, { run: 2, state: 'proposed', objective: 'second' }], current_run: 2, run: run ?? 2,
    }))
    vi.spyOn(api, 'swarmAction').mockResolvedValue({ ok: true })
    const store = configureStore({ reducer: { chat: (s: Record<string, unknown> = {}) => s } })
    render(
      <Provider store={store}>
        <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
          <SwarmPanel root="root-1" />
        </QueryClientProvider>
      </Provider>,
    )
    expect(await screen.findByTestId('swarm-start')).toBeTruthy()
    expect(screen.getByTestId('swarm-run-label')).toHaveTextContent('Run 2')
    fireEvent.click(screen.getByTestId('swarm-tab-runs'))
    expect(screen.getByTestId('swarm-run-1')).toHaveTextContent('first')
    fireEvent.click(screen.getByTestId('swarm-run-view-1'))
    expect(await screen.findByTestId('swarm-viewing-old')).toBeTruthy()
    expect(board).toHaveBeenCalledWith('root-1', 1)
    expect(screen.getByTestId('swarm-state')).toHaveTextContent('stopped')
    expect(screen.queryByTestId('swarm-start')).toBeNull()
  })

  it('offers Add member only in research mode', async () => {
    renderPanel({
      exists: true, state: 'running', brief: { ...BRIEF, style: 'research' }, brief_lines: [], members: [], slots: [],
      recruits: [{ seq: 7, who: 'm2', reason: 'need a statistician', outcome: '', slot: '' }], hold: { reasons: [], owed: 0 },
    })
    expect(await screen.findByTestId('swarm-add-member-7')).toBeTruthy()
  })
})

describe('session list', () => {
  it('leaves a member out while its Swarm mode chat is listed, as a Crew Mode worker is', () => {
    const rows = [
      { key: 'root' }, { key: 'm1', swarm_root: 'root' }, { key: 'orphan', swarm_root: 'gone' }, { key: 'plain' },
    ]
    expect(crewModeView(rows).map(r => r.key)).toEqual(['root', 'orphan', 'plain'])
    expect(crewModeView([{ key: 'm1', swarm_root: 'root' }]).map(r => r.key)).toEqual(['m1'])
    // A member or worker waiting on the person stays listed, so its card is in sight.
    expect(crewModeView([{ key: 'root' }, { key: 'w1', swarm_root: 'root', pending_approval: true }, { key: 'm2', swarm_root: 'root', needs_input: true }, { key: 'm3', swarm_root: 'root' }]).map(r => r.key)).toEqual(['root', 'w1', 'm2'])
  })
})

describe('SwarmPanel hybrid', () => {
  it('lists two live runs and workers in Agents and acts on the picked run', async () => {
    const run2Members = [{ slot: 'm1', state: 'joined', session: 'r2s1', role: 'member' }]
    const board = vi.spyOn(api, 'swarmBoard').mockImplementation(async (_root, run) => ({
      exists: true, state: 'running', brief: BRIEF, brief_lines: [], hold: { reasons: [], owed: 0 },
      slots: [{ slot: 'm1', role: 'member', state: 'joined', session: run === 1 ? 's1' : 'r2s1', attempts: 1, replaced: false, reason: '', interrupted: [] }],
      runs: [{ run: 1, state: 'running', objective: 'first', members: [{ slot: 'm1', state: 'joined', session: 's1', role: 'member' }] },
        { run: 2, state: 'running', objective: 'second', members: run2Members }],
      current_run: 2, run: run ?? 2, max_live_runs: 3,
      workers: [{ item_id: 'it_1', title: 'write the summary', state: 'open', status: 'progress', summary: 'halfway', session: 'w1', spend: 0.5 }],
      chat_spend: { members: 2, facilitator: 1, workers: 0.5, total: 3.5 },
    }))
    const action = vi.spyOn(api, 'swarmAction').mockResolvedValue({ ok: true })
    const store = configureStore({ reducer: { chat: (s: Record<string, unknown> = {}) => s } })
    render(
      <Provider store={store}>
        <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
          <SwarmPanel root="root-1" />
        </QueryClientProvider>
      </Provider>,
    )
    expect(await screen.findByTestId('swarm-chat-spend')).toHaveTextContent('3.5')
    fireEvent.click(screen.getByTestId('swarm-tab-agents'))
    expect(screen.getByTestId('swarm-agents-heading-run-2')).toBeTruthy()
    expect(screen.getByTestId('swarm-run-1-member-m1')).toBeTruthy()
    expect(screen.getByTestId('swarm-worker-it_1')).toHaveTextContent('write the summary')
    expect(screen.getByTestId('swarm-worker-open-it_1')).toBeTruthy()
    fireEvent.click(screen.getByTestId('swarm-tab-runs'))
    fireEvent.click(screen.getByTestId('swarm-run-view-1'))
    await waitFor(() => expect(board).toHaveBeenCalledWith('root-1', 1))
    expect(screen.queryByTestId('swarm-viewing-old')).toBeNull()
    fireEvent.click(await screen.findByTestId('swarm-stop'))
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Stop' }))
    await waitFor(() => expect(action).toHaveBeenCalledWith('root-1', 'stop', { run: 1 }))
  })
})

describe('SwarmPanel names and folders', () => {
  it('shows each member by its chosen name with its folder, and the shared folder', async () => {
    renderPanel({
      exists: true, state: 'running', brief: BRIEF, brief_lines: [], hold: { reasons: [], owed: 0 }, auto_started: 'yolo',
      shared_folder: '/w/run-1/shared',
      slots: [{ slot: 'm1', role: 'member', state: 'joined', session: 's1', attempts: 1, replaced: false, reason: '', interrupted: [], name: 'ada', folder: '/w/run-1/members/m1' }],
      threads: [{ thread: 'plan', title: 'Plan', posts: [{ seq: 1, who: 'ada', text: 'split' }] }],
    })
    expect(await screen.findByTestId('swarm-auto-started')).toHaveTextContent('YOLO')
    fireEvent.click(screen.getByTestId('swarm-tab-agents'))
    expect(screen.getByTestId('swarm-member-name-m1')).toHaveTextContent('ada')
    expect(screen.getByTestId('swarm-member-folder-m1')).toHaveTextContent('/w/run-1/members/m1')
    expect(screen.getByTestId('swarm-shared-folder')).toHaveTextContent('/w/run-1/shared')
    fireEvent.click(screen.getByTestId('swarm-tab-activity'))
    expect(screen.getByTestId('swarm-threads')).toHaveTextContent('ada')
  })
})

describe('SwarmPanel Files tab', () => {
  it('lists shared then members by name, opens text, markdown and cut previews', async () => {
    vi.spyOn(api, 'swarmFiles').mockResolvedValue({
      root: '/w/run-1', truncated: false,
      shared: { path: 'shared', abs: '/w/run-1/shared', exists: true, children: [
        { name: 'notes.md', path: 'shared/notes.md', dir: false, size: 10, mtime: 2 },
        { name: 'big.txt', path: 'shared/big.txt', dir: false, size: 2_000_000, mtime: 1 },
      ] },
      members: { m1: { path: 'members/m1', abs: '/w/run-1/members/m1', exists: true, children: [] } },
    })
    vi.spyOn(api, 'swarmFile').mockImplementation(async (_r, _run, path) => path.endsWith('.md')
      ? { path, abs: `/w/run-1/${path}`, size: 10, truncated: false, cap: 1048576, mime: 'text/markdown', kind: 'text', text: '# Heading' }
      : { path, abs: `/w/run-1/${path}`, size: 2_000_000, truncated: true, cap: 1048576, mime: 'text/plain', kind: 'text', text: 'xxx' })
    renderPanel({
      exists: true, state: 'running', brief: BRIEF, brief_lines: [], hold: { reasons: [], owed: 0 },
      slots: [{ slot: 'm1', role: 'member', state: 'joined', session: 's1', attempts: 1, replaced: false, reason: '', interrupted: [], name: 'ada' }],
    })
    fireEvent.click(await screen.findByTestId('swarm-tab-files'))
    expect(await screen.findByTestId('swarm-files-shared')).toHaveTextContent('notes.md')
    const member = screen.getByTestId('swarm-files-member-m1')
    expect(member).toHaveTextContent('ada')
    fireEvent.click(screen.getByTestId('swarm-files-member-m1-toggle'))
    expect(screen.getByTestId('swarm-files-member-m1-empty')).toBeTruthy()
    fireEvent.click(screen.getByTestId('swarm-file-shared/notes.md'))
    expect(await screen.findByTestId('swarm-file-markdown')).toHaveTextContent('Heading')
    fireEvent.click(screen.getByTestId('swarm-file-shared/big.txt'))
    expect(await screen.findByTestId('swarm-file-truncated')).toBeTruthy()
    expect(screen.getByTestId('swarm-file-download').getAttribute('href')).toContain('download=1')
  })
})


describe('SwarmPanel model', () => {
  it('shows the run model on Status and each member model on Agents', async () => {
    renderPanel({
      exists: true, state: 'running', brief: { ...BRIEF, model: 'model-a', member_models: ['model-b'] }, brief_lines: [], hold: { reasons: [], owed: 0 },
      slots: [
        { slot: 'm1', role: 'member', state: 'joined', session: 's1', attempts: 1, replaced: false, reason: '', interrupted: [], model: 'model-b' },
        { slot: 'm2', role: 'member', state: 'joined', session: 's2', attempts: 1, replaced: false, reason: '', interrupted: [], model: '' },
      ],
    })
    expect(await screen.findByTestId('swarm-model')).toHaveTextContent('model-a (model-b)')
    fireEvent.click(screen.getByTestId('swarm-tab-agents'))
    expect(screen.getByTestId('swarm-agent-model-m1')).toHaveTextContent('model-b')
    expect(screen.getByTestId('swarm-agent-model-m2')).toHaveTextContent('default model')
  })
})

describe('SwarmPanel run name', () => {
  it('shows the run name on Status and in Runs', async () => {
    renderPanel({
      exists: true, state: 'running', brief: { ...BRIEF, name: 'loss-51' }, brief_lines: [], hold: { reasons: [], owed: 0 }, slots: [],
      run: 1, current_run: 1, runs: [{ run: 1, name: 'loss-51', state: 'running', objective: 'o' }],
    })
    expect(await screen.findByTestId('swarm-run-name')).toHaveTextContent('loss-51')
    fireEvent.click(screen.getByTestId('swarm-tab-runs'))
    expect(screen.getByTestId('swarm-run-name-1')).toHaveTextContent('loss-51')
  })
})

describe('SwarmPanel member cap and memory floor', () => {
  it('lets the brief inputs reach the host cap and says why members wait', async () => {
    renderPanel({ exists: true, state: 'proposed', brief: BRIEF, brief_lines: [], start_enabled: true, max_member_cap: 60 })
    expect(await screen.findByTestId('swarm-brief-cap')).toHaveAttribute('max', '60')
    expect(screen.getByTestId('swarm-brief-at-start')).toHaveAttribute('max', '60')
    cleanup()
    renderPanel({
      exists: true, state: 'running', brief: BRIEF, brief_lines: [], hold: { reasons: [], owed: 0 }, slots: [],
      memory_hold: { free_gb: 2.1, floor_gb: 3.5 },
    })
    expect(await screen.findByTestId('swarm-memory-hold')).toHaveTextContent('2.1 GB free, below the 3.5 GB floor')
  })
})

describe('SwarmPanel v1 review fixes', () => {
  it('shows spend today against the ceiling, downtime and servers on Status', async () => {
    renderPanel({
      exists: true, state: 'running', brief: BRIEF, brief_lines: [], hold: { reasons: [], owed: 0 }, slots: [],
      daily: { spent: 1200, ceiling: 200000, reserved: 300 }, downtime_secs: 125, servers: ['cc_a', 'cc_b'],
    })
    expect(await screen.findByTestId('swarm-daily')).toHaveTextContent('1200 / 200000')
    expect(screen.getByTestId('swarm-daily')).toHaveTextContent('best-effort')
    expect(screen.getByTestId('swarm-daily')).toHaveTextContent('300 held by live runs')
    expect(screen.getByTestId('swarm-downtime')).toHaveTextContent('2:05')
    expect(screen.getByTestId('swarm-servers')).toHaveTextContent('cc_a, cc_b')
  })

  it('stops a run only after a confirm that names it and its spend', async () => {
    const action = renderPanel({
      exists: true, state: 'running', brief: { ...BRIEF, name: 'fl-next' }, brief_lines: [], budget: 40,
      spend: { settled: 2, in_flight: 1.5, reserve: 1.3, margin: 0.5, rate: 0.05 }, hold: { reasons: [], owed: 0 }, slots: [],
    })
    fireEvent.click(await screen.findByTestId('swarm-stop'))
    const dialog = await screen.findByRole('dialog')
    expect(dialog).toHaveTextContent('fl-next')
    expect(dialog).toHaveTextContent('3.5')
    expect(action).not.toHaveBeenCalled()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    expect(action).not.toHaveBeenCalled()
    fireEvent.click(screen.getByTestId('swarm-stop'))
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Stop' }))
    await waitFor(() => expect(action).toHaveBeenCalled())
    expect(action.mock.calls[0][1]).toBe('stop')
  })

  it('shows members waiting on approval, a lost posture, host memory and the notes folder', async () => {
    renderPanel({
      exists: true, state: 'running', brief: BRIEF, brief_lines: [], budget: 40, hold: { reasons: [], owed: 0 },
      spend: { settled: 1, in_flight: 2, reserve: 1.3, margin: 0.5, rate: 0.05, spend_rate: 0.03 },
      slots: [{ slot: 'm1', name: 'ash', role: 'member', state: 'joined', session: 's1', attempts: 1, replaced: false, reason: '', interrupted: [],
        approval_wait: { since: 1797710000, approval_id: 'r1' } }],
      approval_waits: [{ slot: 'm1', name: 'ash', since: 1797710000, approval_id: 'r1' }],
      posture_lost: 'trust',
      host_memory: { free_gb: 12.5, floor_gb: 4, cost_gb: 1.1, held_runs: 0 },
      operator_notes: '/w/swarm-runs/root-1/notes',
    })
    expect(await screen.findByTestId('swarm-approval-wait-m1')).toHaveTextContent('ash')
    expect(screen.getByTestId('swarm-approval-open-m1')).toBeTruthy()
    expect(screen.getByTestId('swarm-posture-lost')).toHaveTextContent('Trust')
    expect(screen.getByTestId('swarm-host-memory')).toHaveTextContent('12.5')
    expect(screen.getByTestId('swarm-in-flight')).toHaveTextContent('2')
    expect(screen.getByTestId('swarm-operator-notes')).toHaveTextContent('/w/swarm-runs/root-1/notes')
    fireEvent.click(screen.getByTestId('swarm-tab-agents'))
    expect(screen.getByTestId('swarm-agent-approval-m1')).toBeTruthy()
  })

  it('shows each plan step, a held step and what holds it, and a card waits tool and input (e2e v7)', async () => {
    renderPanel({
      exists: true, state: 'running', brief: BRIEF, brief_lines: [], budget: 40, hold: { reasons: [], owed: 0 },
      spend: { settled: 1, in_flight: 0 },
      slots: [{ slot: 'm1', name: 'ash', role: 'member', state: 'joined', session: 's1', attempts: 1, replaced: false, reason: '', interrupted: [] }],
      approval_waits: [{ slot: 'm1', name: 'ash', since: 1797710000, approval_id: 'r1', tool: 'Shell', input: 'cp a b' }],
      plan_steps: [
        { id: 'S1', title: 'mail intake', state: 'held', held_by: "its worker's question: no exact count", waits_on: [] },
        { id: 'S2', title: 'post', state: 'waiting', held_by: '', waits_on: ['S1'] },
        { id: 'S3', title: 'probes', state: 'running', held_by: '', waits_on: [] },
      ],
    })
    expect(await screen.findByTestId('swarm-plan-step-S1')).toHaveTextContent("held: its worker's question")
    expect(screen.getByTestId('swarm-plan-step-S2')).toHaveTextContent('waits on S1')
    expect(screen.getByTestId('swarm-plan-step-S3')).toHaveTextContent('running')
    expect(screen.getByTestId('swarm-approval-what-m1')).toHaveTextContent('Shell: cp a b')
  })

  it('purges ended runs only after a confirm', async () => {
    const action = renderPanel({
      exists: true, state: 'stopped', brief: BRIEF, brief_lines: [], hold: { reasons: [], owed: 0 }, slots: [],
      run: 1, current_run: 1, runs: [{ run: 1, state: 'stopped', objective: 'o' }],
    })
    fireEvent.click(await screen.findByTestId('swarm-tab-runs'))
    fireEvent.click(screen.getByTestId('swarm-purge'))
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Cancel' }))
    expect(action).not.toHaveBeenCalled()
    fireEvent.click(screen.getByTestId('swarm-purge'))
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Delete their folders' }))
    await waitFor(() => expect(action).toHaveBeenCalled())
    expect(action.mock.calls[0][1]).toBe('purge')
  })
})

describe('swarm message attribution', () => {
  const b = {
    slots: [{ slot: 'm1', name: 'ada', role: 'member' as const, state: 'bound', session: '', attempts: 1, replaced: false, reason: '', interrupted: [] },
      { slot: 'c1', role: 'checker' as const, state: 'bound', session: '', attempts: 1, replaced: false, reason: '', interrupted: [] }],
    runs: [{ run: 1, state: 'stopped', members: [{ slot: 'm9', state: 'closed', session: '', role: 'member' }] }],
  }
  it('labels each writer by its role', () => {
    expect(roleOf('m1', b)).toBe('member')
    expect(roleOf('ada', b)).toBe('member')
    expect(roleOf('c1', b)).toBe('checker')
    expect(roleOf('m9', b)).toBe('member')
    expect(roleOf('facilitator', b)).toBe('facilitator')
    expect(roleOf('orchestrator', b)).toBe('facilitator')
    expect(roleOf('person', b)).toBe('person')
    expect(roleOf('w-acme', b)).toBe('worker')
  })
  it('gives one slot the same color every time and spreads nearby slots apart', () => {
    expect(accentFor('m1')).toBe(accentFor('m1'))
    expect(accentFor('w-acme')).toBe(accentFor('w-acme'))
    const ids = Array.from({ length: 26 }, (_, i) => `m${i + 1}`)
    expect(new Set(ids.map(accentFor)).size).toBe(26)
    const gap = (a: string, b: string) => { const d = Math.abs(hueFor(a) - hueFor(b)); return Math.min(d, 360 - d) }
    // The repeats seen live on a 26-member run: m3/m4/m13/m14 now sit well apart.
    for (const [a, b] of [['m3', 'm4'], ['m4', 'm13'], ['m4', 'm14'], ['m3', 'm13'], ['m13', 'm14']]) expect(gap(a, b)).toBeGreaterThan(30)
    for (let i = 1; i < 26; i++) expect(gap(`m${i}`, `m${i + 1}`)).toBeGreaterThan(90)
    expect(hueFor('c1')).not.toBe(hueFor('m1'))
    expect(accentFor('person')).toBe('var(--accent)')
    expect(accentFor('facilitator')).toBe('var(--muted-strong)')
    expect(accentFor('m1')).toContain('var(--text)')
  })
  it('caps a name list and counts the rest', () => {
    expect(capNames(['a', 'b'])).toEqual({ shown: ['a', 'b'], more: 0 })
    expect(capNames(Array.from({ length: 26 }, (_, i) => `m${i}`))).toEqual({ shown: ['m0', 'm1', 'm2', 'm3', 'm4', 'm5'], more: 20 })
  })
  it('groups consecutive messages from one author', () => {
    const g = groupByAuthor([{ who: 'ada', slot: 'm1' }, { who: 'ada', slot: 'm1' }, { who: 'c1' }, { who: 'ada', slot: 'm1' }])
    expect(g.map(x => [x.id, x.posts.length])).toEqual([['m1', 2], ['c1', 1], ['m1', 1]])
  })
})

describe('Swarm member breadcrumb facts', () => {
  it('names the Swarm mode chat a member row belongs to', () => {
    expect(swarmRootOf({ swarm_root: 'root-1' })).toBe('root-1')
    expect(swarmRootOf({ crew_root: 'c' } as never)).toBe('')
    expect(swarmRootOf(undefined)).toBe('')
  })
})

describe('SwarmPanel Activity: times, bounded cards, author filter', () => {
  const posts = Array.from({ length: 40 }, (_, i) => ({ seq: i + 1, who: `name${(i % 8) + 1}`, slot: `m${(i % 8) + 1}`, text: `msg ${i + 1}`, at: 1_800_000_000 + i * 60 }))
  const board = (): SwarmBoard => ({
    exists: true, state: 'running', brief: BRIEF, brief_lines: [], hold: { reasons: [], owed: 0 },
    slots: Array.from({ length: 8 }, (_, i) => ({ slot: `m${i + 1}`, name: `name${i + 1}`, role: 'member' as const, state: 'bound', session: `s${i}`, attempts: 1, replaced: false, reason: '', interrupted: [] })),
    threads: [
      { thread: 'big', title: 'Big', posts: [...posts, { seq: 41, who: 'person', slot: 'person', text: 'from me', at: 1_800_003_000 }] },
      { thread: 'small', title: 'Small', posts: [{ seq: 50, who: 'name2', slot: 'm2', text: 'only m2', at: 1_800_004_000 }] },
    ],
    asks: [{ seq: 60, who: 'facilitator', slot: 'facilitator', text: 'relay', at: 1_800_005_000 }], notes: [],
  })

  it('stamps every message with its own time and caps the participant line', async () => {
    renderPanel(board())
    fireEvent.click(await screen.findByTestId('swarm-tab-activity'))
    expect(screen.getByTestId('swarm-queue-people-t-big')).toHaveTextContent(/^name1, name2, name3, name4, name5, name6 and 3 more$/)
    fireEvent.click(screen.getByTestId('swarm-queue-toggle-t-big'))
    const times = within(screen.getByTestId('swarm-queue-posts-t-big')).getAllByTestId('swarm-msg-time')
    expect(times).toHaveLength(41)
    expect(times[1].getAttribute('dateTime')).toBe(new Date((1_800_000_000 + 60) * 1000).toISOString())
    expect(times[1].getAttribute('title')).toContain(new Date((1_800_000_000 + 60) * 1000).toISOString())
    expect(times[1].textContent).not.toBe('')
    // The open card scrolls inside itself; the reply box sits outside the scroller.
    const scroller = screen.getByTestId('swarm-queue-scroll-t-big')
    expect(scroller.className).toContain('overflow-y-auto')
    expect(scroller.className).toContain('max-h-[60cqh]')
    expect(scroller.tabIndex).toBe(0)
    expect(within(scroller).queryByTestId('swarm-queue-input-t-big')).toBeNull()
    expect(screen.getByTestId('swarm-queue-input-t-big')).toBeTruthy()
  })

  it('narrows threads and messages to the picked authors and clears', async () => {
    renderPanel(board())
    fireEvent.click(await screen.findByTestId('swarm-tab-activity'))
    const toggle = screen.getByTestId('swarm-filter-toggle')
    expect(toggle.getAttribute('aria-expanded')).toBe('false')
    fireEvent.click(toggle)
    const options = within(screen.getByTestId('swarm-filter-list')).getAllByRole('checkbox')
    // The person first, the facilitator next, then members by slot number.
    expect(screen.getAllByTestId(/^swarm-filter-option-/).map(e => e.getAttribute('data-testid'))).toEqual(
      ['person', 'facilitator', 'm1', 'm2', 'm3', 'm4', 'm5', 'm6', 'm7', 'm8'].map(id => `swarm-filter-option-${id}`))
    expect(options).toHaveLength(10)
    fireEvent.click(screen.getByTestId('swarm-filter-m2'))
    expect(screen.getByTestId('swarm-queue-count-t-big')).toHaveTextContent('5 of 41 messages')
    expect(screen.getByTestId('swarm-queue-t-small')).toBeTruthy()
    expect(screen.queryByTestId('swarm-queue-notes')).toBeNull()
    fireEvent.click(screen.getByTestId('swarm-filter-person'))
    fireEvent.click(screen.getByTestId('swarm-queue-toggle-t-big'))
    const open = within(screen.getByTestId('swarm-queue-posts-t-big'))
    // m2's five messages now run together under one header, each with its own time.
    expect(open.getAllByTestId('swarm-msg-author').map(e => e.textContent)).toEqual(['name2', 'you'])
    expect(open.getAllByTestId('swarm-msg-time')).toHaveLength(6)
    expect(screen.getByTestId('swarm-filter-summary')).toHaveTextContent('Showing you, name2')
    // Escape closes the list and gives focus back to its button.
    fireEvent.keyDown(screen.getByTestId('swarm-filter-m2'), { key: 'Escape' })
    expect(screen.queryByTestId('swarm-filter-list')).toBeNull()
    expect(document.activeElement).toBe(toggle)
    fireEvent.click(screen.getByTestId('swarm-filter-clear'))
    expect(screen.getByTestId('swarm-queue-count-t-big')).toHaveTextContent('41 messages')
    expect(screen.getByTestId('swarm-queue-notes')).toBeTruthy()
  })
})
