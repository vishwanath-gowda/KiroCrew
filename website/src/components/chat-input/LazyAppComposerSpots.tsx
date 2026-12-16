/**
 * The docked composer's app boxes (`AppComposerSpots`), loaded once a startup
 * app holds a box instead of with the dashboard. Until one does, no app calls
 * `useComposerSpots`, so nothing reads the dock this would register.
 */
import { lazy, Suspense } from 'react'
import { composerSpotHolders, useComposerSpotsVersion } from '../../app-sdk/composerSpots'
import type { ComposerSpotDraftState } from './AppComposerSpots'

const AppComposerSpots = lazy(() => import('./AppComposerSpots'))

export default function LazyAppComposerSpots(props: { sessionKey: string } & ComposerSpotDraftState) {
  useComposerSpotsVersion()
  if (!composerSpotHolders().length) return null
  return <Suspense fallback={null}><AppComposerSpots {...props} /></Suspense>
}
