/**
 * Swarm mode on the composer (SwarmModeChip): whether the switch is offered for
 * this chat, whether it is on, and the toggle (rfc-swarm-mode.md 5.1). A module of
 * its own beside `crewModeSwitch.ts`, which is not edited.
 *
 * Offered on a plain, local, Persistent chat on the default template before its
 * first message, while the gateway names a facilitator (`swarm_agent`, empty while
 * the `swarm_mode` preview is off). Turning it on is the ordinary agent switch onto
 * the facilitator; the side panel then opens on the Swarm panel.
 */
import { useCallback, useState } from 'react'
import type { ChatSlot } from '../../../types'
import type { ViewKind } from '../../../hooks/usePanelTabs'
import { useAppDispatch } from '../../../store'
import { openActivityPanel } from '../../../store/chatSlice'
import { isDefaultAgentName } from '../../../lib/crewMode'
import { isSwarmRoot, swarmAgent } from '../../../lib/swarmMode'

export function useSwarmModeSwitch({ currentSlot, defaultAgent, hasUserMessage, switchAgent, openView }: {
  currentSlot: ChatSlot | undefined
  defaultAgent: string
  hasUserMessage: boolean
  switchAgent: (agentName: string, kind?: 'member' | 'template') => Promise<boolean>
  openView?: (kind: ViewKind) => void
}) {
  const dispatch = useAppDispatch()
  const [busy, setBusy] = useState(false)
  const facilitator = swarmAgent()
  const plain = !!currentSlot && !currentSlot.mode && !currentSlot.instance_id && currentSlot.origin !== 'app'
    && (currentSlot.memory_mode ?? 'persistent') === 'persistent'
  const swarmOn = plain && isSwarmRoot(currentSlot)
  const swarmOffered = !!facilitator && plain && !hasUserMessage
    && (swarmOn || (currentSlot?.agent_kind !== 'member' && isDefaultAgentName(currentSlot?.agent ?? '', defaultAgent)))
  const openSwarmPanel = useCallback(() => {
    dispatch(openActivityPanel())
    openView?.('workers')
  }, [dispatch, openView])
  const turnOnSwarm = useCallback(async () => {
    if (!facilitator || busy) return
    setBusy(true)
    try {
      if (await switchAgent(facilitator, 'template')) openSwarmPanel()
    } finally { setBusy(false) }
  }, [facilitator, busy, switchAgent, openSwarmPanel])
  const turnOffSwarm = useCallback(async () => {
    if (busy || hasUserMessage) return
    setBusy(true)
    try { await switchAgent(defaultAgent, 'template') } finally { setBusy(false) }
  }, [busy, hasUserMessage, switchAgent, defaultAgent])
  return { swarmOffered, swarmOn, swarmBusy: busy, turnOnSwarm, turnOffSwarm, openSwarmPanel }
}
