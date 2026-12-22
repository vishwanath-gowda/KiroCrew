/**
 * A Swarm mode member's breadcrumb: the Swarm mode chat's title as a link back,
 * the member as plain text. Back opens the chat with its side panel on Workers,
 * which a Swarm mode chat shows as the Swarm panel.
 */
import { describe, it, expect, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { createTestStore } from '../test/helpers'

vi.mock('../hooks/useIsMobile', () => ({ useIsMobile: () => false }))

import { SwarmMemberBreadcrumb } from './SwarmMemberBreadcrumb'

describe('SwarmMemberBreadcrumb', () => {
  it('goes back to the Swarm mode chat from the root crumb', () => {
    const store = createTestStore({ dashboard: { slots: [{ key: 'root', title: 'Caching swarm' }, { key: 'm3', title: 'swarm m3', swarm_root: 'root' }] } } as never)
    render(<MemoryRouter><Provider store={store}><SwarmMemberBreadcrumb root="root" member={{ key: 'm3', title: 'swarm m3' }} /></Provider></MemoryRouter>)
    expect(screen.getByRole('navigation', { name: 'Breadcrumb' })).toBe(screen.getByTestId('swarm-member-breadcrumb'))
    expect(screen.getByTestId('swarm-breadcrumb-member')).toHaveTextContent('swarm m3')
    expect(screen.getByTestId('swarm-breadcrumb-member').getAttribute('aria-current')).toBe('page')
    const back = screen.getByRole('button', { name: 'Back to Caching swarm' })
    expect(back).toBe(screen.getByTestId('swarm-breadcrumb-root'))
    fireEvent.click(back)
    expect(store.getState().chat.activeSlot).toBe('root')
  })
})
