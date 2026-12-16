/**
 * What of Wrapped the dashboard's first load carries: the one-time banner, and
 * the host's loader. The story and the share sheet (`WrappedHost`) load on the
 * first `openWrapped()`, which only a click sends.
 */
import { lazy, Suspense, useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useQuery } from '@tanstack/react-query'
import { motion } from 'framer-motion'
import { X } from 'lucide-react'
import pose2 from '../../assets/ghost-poses/pose-2.svg'
import { OverlayPortal } from '../../components/overlayRoot'
import { KwBtn } from './kwBtn'
import { bannerSeen, markBannerSeen, OPEN_EVENT, openWrapped, wrappedQuery, type WrappedOpen } from './wrappedData'

const WrappedHost = lazy(() => import('./WrappedHost'))

/** Mounts `WrappedHost` on the first open, handing it that open; from then on
 *  the host hears every later one itself. */
export function LazyWrappedHost() {
  const [initial, setInitial] = useState<WrappedOpen | null>(null)
  const opened = initial !== null
  useEffect(() => {
    if (opened) return
    const onOpen = (e: Event) => {
      const detail = (e as CustomEvent<WrappedOpen>).detail
      if (detail.view === 'story') markBannerSeen()
      setInitial(detail)
    }
    window.addEventListener(OPEN_EVENT, onOpen)
    return () => window.removeEventListener(OPEN_EVENT, onOpen)
  }, [opened])
  if (!initial) return null
  return <Suspense fallback={null}><WrappedHost initial={initial} /></Suspense>
}

/** The one-time banner. It shows until the person opens or closes it. */
export function WrappedBanner() {
  const { t } = useTranslation()
  const { data } = useQuery(wrappedQuery)
  const [hidden, setHidden] = useState(bannerSeen())
  useEffect(() => {
    const hide = () => setHidden(true)
    window.addEventListener(OPEN_EVENT, hide)
    return () => window.removeEventListener(OPEN_EVENT, hide)
  }, [])
  if (hidden || !data || data.turns === 0) return null
  return (
    <OverlayPortal>
      <motion.div
        className="kw-banner" role="region" aria-label={t('pages.wrapped.wordmark')}
        initial={{ opacity: 0, x: '-50%', y: -10 }} animate={{ opacity: 1, x: '-50%', y: 0 }} transition={{ duration: 0.4, ease: 'easeOut' }}
      >
        <img className="kw-banner-ghost" src={pose2} alt="" />
        <div>
          <div className="kw-banner-title">{t('pages.wrapped.banner_title', { year: data.year })}</div>
          <div className="kw-banner-body">{t('pages.wrapped.banner_body')}</div>
        </div>
        <KwBtn className="kw-banner-open" data-testid="wrapped-open" onClick={() => openWrapped({ view: 'story' })}>{t('pages.wrapped.banner_open')}</KwBtn>
        <KwBtn className="kw-banner-x" aria-label={t('pages.wrapped.banner_dismiss')} onClick={() => { markBannerSeen(); setHidden(true) }}><X size={18} /></KwBtn>
      </motion.div>
    </OverlayPortal>
  )
}
