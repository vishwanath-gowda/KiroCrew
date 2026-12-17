import { Glass } from './Glass'
import { Network } from 'lucide-react'

import { i18nT } from '../i18n/t'

/** The composer's Swarm mode switch (rfc-swarm-mode.md 5.1), beside the Conductor
 *  mode chip, which is not edited. On a new chat it toggles in place; the first
 *  message locks it. */
export function SwarmModeChip({ onTurnOn, onTurnOff, pressed = false, disabled = false }: {
  onTurnOn: () => void
  onTurnOff?: () => void
  pressed?: boolean
  disabled?: boolean
}) {
  return (
    <Glass
      as="button"
      variant="chip"
      radius={8}
      type="button"
      data-testid="swarm-mode-chip"
      aria-pressed={pressed}
      aria-label={i18nT('components.swarmMode.chip')}
      title={pressed ? i18nT('components.swarmMode.chip_hint_pressed') : i18nT('components.swarmMode.chip_hint_off')}
      disabled={disabled || (pressed && !onTurnOff)}
      onClick={() => (pressed ? onTurnOff?.() : onTurnOn())}
      className="inline-flex items-center gap-1.5 rounded-lg border border-transparent px-3 py-1 text-[12px] font-semibold transition-colors cursor-pointer text-muted hover:text-text disabled:cursor-default disabled:opacity-60"
    >
      <Network size={13} aria-hidden="true" className={`inline-block shrink-0 ${pressed ? 'conductor-mode-accent' : ''}`} />
      <span>{i18nT('components.swarmMode.chip')}</span>
    </Glass>
  )
}
