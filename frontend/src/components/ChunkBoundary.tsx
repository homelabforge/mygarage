import { Component, startTransition, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { WifiOff } from 'lucide-react'
import { Button } from './ui'
import { useServerReachable } from '../hooks/useServerReachable'
import { isOfflineChunkError } from '../utils/chunkLoadError'

interface CatchProps {
  children: ReactNode
  /** Shown in place of the children when their code couldn't download offline. */
  fallback: ReactNode
  /** A new value clears a caught error, so the next page renders without remounting this. */
  resetKey?: unknown
}

interface CatchState {
  caught: boolean
  offline: boolean
  error: unknown
}

/**
 * Catches code that couldn't download because the device is offline and shows
 * the fallback. Anything else, including the same failure while online, goes on
 * to the app's ErrorBoundary as before.
 */
export class OfflineChunkCatch extends Component<CatchProps, CatchState> {
  state: CatchState = { caught: false, offline: false, error: null }

  static getDerivedStateFromError(error: unknown): CatchState {
    return { caught: true, offline: isOfflineChunkError(error), error }
  }

  componentDidUpdate(prevProps: CatchProps, prevState: CatchState): void {
    // Only an error that was already up. A router navigation runs in a
    // transition, so the new page's error can commit with its new key: clearing
    // that would catch it again and show the message twice.
    if (prevState.caught && this.state.caught && prevProps.resetKey !== this.props.resetKey) {
      // As a transition, like the navigation that changed the key: while the
      // next page's code loads, this stays on screen instead of the whole app
      // dropping to the loading screen.
      startTransition(() => this.setState({ caught: false, offline: false, error: null }))
    }
  }

  render(): ReactNode {
    if (!this.state.caught) return this.props.children
    if (!this.state.offline) throw this.state.error
    return this.props.fallback
  }
}

type Part = 'map' | 'preferences'

/**
 * For a lazy part of a page, a map or a drawer section: offline, before its code
 * was ever downloaded, it says that part needs a connection and the page stays.
 * Every lazy part goes in one (src/__tests__/lazy-parts-offline.test.ts).
 */
export default function ChunkBoundary({ children, part }: { children: ReactNode; part: Part }): ReactNode {
  return <OfflineChunkCatch fallback={<PartOffline part={part} />}>{children}</OfflineChunkCatch>
}

function PartOffline({ part }: { part: Part }): ReactNode {
  const { t } = useTranslation('common')
  const reachable = useServerReachable()

  // React.lazy keeps the failed load failed, so only a reload brings it back.
  // Never by itself: the rest of the page may hold unsaved input. And only once
  // the server answers, or the reload lands on the offline page.
  if (reachable) {
    return (
      <div className="flex flex-wrap items-center justify-center gap-3 rounded-panel border border-border bg-surface-2 px-4 py-6 text-sm text-text-mute">
        <span>{t('pageOffline.backOnline')}</span>
        <Button size="sm" variant="secondary" onClick={() => window.location.reload()}>
          {t('pageOffline.reload')}
        </Button>
      </div>
    )
  }

  return (
    <div className="flex flex-wrap items-center justify-center gap-3 rounded-panel border border-border bg-surface-2 px-4 py-6 text-sm text-text-mute">
      <WifiOff aria-hidden="true" className="h-4 w-4 shrink-0" />
      <span>{part === 'map' ? t('pageOffline.map') : t('pageOffline.preferences')}</span>
    </div>
  )
}
