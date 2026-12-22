import { ChevronRight } from 'lucide-react'
import { i18nT } from '../i18n/t'
import { useAppDispatch, useAppSelector } from '../store'
import { useIsMobile } from '../hooks/useIsMobile'
import { openCrewSession } from '../pages/chat/command-center/CrewWorkerList'

/** A crumb that reads as plain text and shows it is a link only on hover or focus
 *  (the same look as `CrewWorkerBreadcrumb`'s root crumb). */
const crumbLink = 'truncate text-left cursor-pointer rounded-sm py-3 -my-3 md:py-0 md:my-0 hover:underline focus-visible:underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent'

/**
 * A Swarm mode member's view header: `<Swarm mode chat> > <member>`, in the spot
 * a Crew Mode worker's breadcrumb takes (`ChatTitleOverlay`). The root crumb opens
 * the Swarm mode chat with its side panel on the Swarm panel, the way the Agents
 * tab opened the member. Swarm-only: it reads only the row's `swarm_root` stamp,
 * which the server sets only while that chat is listed, so the root is always open.
 */
export function SwarmMemberBreadcrumb({ root, member }: { root: string; member: { key: string; title?: string } }) {
  const dispatch = useAppDispatch()
  const isMobile = useIsMobile()
  const rootTitle = useAppSelector(s => s.dashboard.slots.find(r => r.key === root)?.title) || i18nT('components.swarmMode.title')
  const name = member.title || i18nT('commandCenter.worker_untitled')
  return (
    <nav aria-label={i18nT('components.crewMode.breadcrumb_nav_label')} data-testid="swarm-member-breadcrumb" className="flex items-center gap-2 min-w-0 w-full pointer-events-auto">
      <button type="button" onClick={() => openCrewSession(dispatch, root, !isMobile)} aria-label={i18nT('components.crewMode.breadcrumb_back_to', { t: rootTitle })} title={rootTitle}
        className={`${crumbLink} min-w-0 max-w-[45%] shrink text-[13px] text-muted`} data-testid="swarm-breadcrumb-root">{rootTitle}</button>
      <ChevronRight size={14} aria-hidden="true" className="text-muted shrink-0" />
      <span className="font-semibold text-text truncate min-w-[3rem] shrink max-w-[65%]" aria-current="page" title={name} data-testid="swarm-breadcrumb-member">{name}</span>
    </nav>
  )
}
