/**
 * Swarm mode's UI pieces (rfc-swarm-mode.md 5.1, 5.11): the catalog facts, the
 * picker filter, the composer chip and the Swarm panel's brief, Start and board.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, screen, cleanup, fireEvent, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { configureStore } from '@reduxjs/toolkit'

import { api } from '../api/client'
import { isSwarmAgent, isSwarmRoot, resetSwarmCatalog, setSwarmCatalog, swarmAgent } from '../lib/swarmMode'
import { setCrewModeCatalog, resetCrewModeCatalog, withoutConductors } from '../lib/crewMode'
import { SwarmModeChip } from '../components/SwarmModeChip'
import SwarmPanel from '../pages/chat/command-center/SwarmPanel'
import type { SwarmBoard } from '../types/swarm'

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
      slots: [], threads: [{ thread: 'plan', title: 'Plan', posts: [{ seq: 1, who: 'm1', text: 'split' }] }],
      findings: [], proposals: [], hold: { reasons: [], owed: 0 },
    })
    expect(await screen.findByTestId('swarm-state')).toHaveTextContent('running')
    expect(screen.getByTestId('swarm-time-left')).toHaveTextContent('1:30')
    expect(screen.getByTestId('swarm-spend')).toHaveTextContent('1.5 / 40')
    expect(screen.getByTestId('swarm-member-m1')).toBeTruthy()
    expect(screen.getByTestId('swarm-pause')).toBeTruthy()
    expect(screen.getByTestId('swarm-stop')).toBeTruthy()
    expect(screen.getByTestId('swarm-threads')).toHaveTextContent('split')
  })

  it('offers Add member only in research mode', async () => {
    renderPanel({
      exists: true, state: 'running', brief: { ...BRIEF, style: 'research' }, brief_lines: [], members: [], slots: [],
      recruits: [{ seq: 7, who: 'm2', reason: 'need a statistician', outcome: '', slot: '' }], hold: { reasons: [], owed: 0 },
    })
    expect(await screen.findByTestId('swarm-add-member-7')).toBeTruthy()
  })
})
