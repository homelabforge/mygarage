import { Navigate, Outlet } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { useAuth } from '../contexts/AuthContext'
import { useStatusAnnouncement } from '../hooks/useStatusAnnouncement'
import { Loader } from 'lucide-react'
import PageErrorBoundary from './PageErrorBoundary'
import { markQuickEntryVisited } from '../utils/quickEntryFirst'

export default function ProtectedRoute() {
  const { t } = useTranslation('common')
  const { isAuthenticated, loading, authMode, user } = useAuth()
  // The spinner is up from the first render, so it says so through the app's
  // status region; one that mounts with its text often isn't read out.
  useStatusAnnouncement(loading ? t('protectedRoute.loadingAriaLabel') : null)

  // The message's way out when Quick Entry's code couldn't load: Quick Entry
  // never marked this session, so the gate would send "/" straight back.
  const goHome = (): void => markQuickEntryVisited(user?.id)

  // Show loading spinner while checking auth status
  if (loading) {
    return (
      <div className="min-h-screen bg-garage-bg flex items-center justify-center">
        <div className="text-center">
          <Loader className="w-8 h-8 text-(--accent-fg) animate-spin mx-auto mb-4" />
          <p className="text-garage-text-muted">{t('loading')}</p>
        </div>
      </div>
    )
  }

  // If auth mode is 'none', allow access without authentication
  if (authMode === 'none') {
    return (
      <PageErrorBoundary onHome={goHome}>
        <Outlet />
      </PageErrorBoundary>
    )
  }

  // If auth is required and user is not authenticated, redirect to login
  if (!isAuthenticated) {
    return <Navigate to="/login" replace />
  }

  // User is authenticated or auth is disabled
  return (
    <PageErrorBoundary onHome={goHome}>
      <Outlet />
    </PageErrorBoundary>
  )
}
