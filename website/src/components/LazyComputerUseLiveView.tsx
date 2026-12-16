/**
 * The computer-use live view, loaded on the first frame or toggle that needs
 * it instead of with the dashboard: most dashboards never see a computer-use
 * session. The event that loads it is handed to the view as its seed, so that
 * first frame shows instead of waiting for the next one.
 */
import { lazy, Suspense, useEffect, useState } from 'react'
import { COMPUTER_USE_FRAME_EVENT, type ComputerUseFrameDetail } from '../hooks/useComputerUseFrame'

const ComputerUseLiveView = lazy(() => import('./ComputerUseLiveView'))

/** The view's own toggle event (`ComputerUseLiveView`). */
const TOGGLE_EVENT = 'kirocrew-toggle-computer-use-live'

export default function LazyComputerUseLiveView() {
  // undefined: nothing has asked for the view yet. null: the toggle did.
  const [seed, setSeed] = useState<ComputerUseFrameDetail | null | undefined>(undefined)
  const needed = seed !== undefined
  useEffect(() => {
    if (needed) return
    const onFrame = (event: Event) => {
      const detail = (event as CustomEvent<ComputerUseFrameDetail>).detail
      if (detail?.data) setSeed(detail)
    }
    const onToggle = () => setSeed(null)
    window.addEventListener(COMPUTER_USE_FRAME_EVENT, onFrame)
    window.addEventListener(TOGGLE_EVENT, onToggle)
    return () => {
      window.removeEventListener(COMPUTER_USE_FRAME_EVENT, onFrame)
      window.removeEventListener(TOGGLE_EVENT, onToggle)
    }
  }, [needed])
  if (!needed) return null
  return <Suspense fallback={null}><ComputerUseLiveView seed={seed} /></Suspense>
}
