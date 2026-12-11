import { useEffect, useState, type ReactNode } from 'react'
import { Link, useLocation } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { WifiOff } from 'lucide-react'
import EmptyState from './ui/EmptyState'
import { OfflineChunkCatch } from './ChunkBoundary'
import { useServerReachable } from '../hooks/useServerReachable'

interface Props {
  children: ReactNode
  /** Adds a Dashboard link, for where there's no nav around the message
   *  (ProtectedRoute: Quick Entry). Runs before it navigates. */
  onHome?: () => void
}

/**
 * Catches a page whose code can't download because the device is offline: a
 * page never opened on this device (or not since the last update) has nothing
 * cached to load. It says so inside the app's chrome, so the nav and the
 * offline banner stay and the pages that do work offline are a tap away.
 *
 * Anything else, including the same failure while online, is thrown on to the
 * app's ErrorBoundary as before.
 */
export default function PageErrorBoundary({ children, onHome }: Props): ReactNode {
  // A page change clears the message without remounting what's inside: this
  // wraps the whole Layout in ProtectedRoute.
  const { pathname } = useLocation()
  return (
    <OfflineChunkCatch resetKey={pathname} fallback={<PageOffline onHome={onHome} />}>
      {children}
    </OfflineChunkCatch>
  )
}

function PageOffline({ onHome }: { onHome?: () => void }): ReactNode {
  const { t } = useTranslation('common')
  // React.lazy keeps the failed load failed, so only a reload brings the page.
  // Router navigations run in a transition, so the URL can move on to another
  // page while this is still up: that page loads on its own and isn't
  // reloaded. A query or hash change is still this page.
  const [failedAt] = useState(() => window.location.pathname)
  const reachable = useServerReachable()
  useEffect(() => {
    if (reachable && window.location.pathname === failedAt) window.location.reload()
  }, [reachable, failedAt])

  return (
    <EmptyState
      icon={WifiOff}
      title={t('pageOffline.title')}
      description={t('pageOffline.description')}
      action={
        onHome ? (
          <Link
            to="/"
            onClick={onHome}
            className="ui-focus-ring ui-motion inline-flex h-btn-md items-center rounded-control border border-border bg-surface-2 px-4 text-sm text-text ui-hover-line"
          >
            {t('pageOffline.home')}
          </Link>
        ) : undefined
      }
    />
  )
}
