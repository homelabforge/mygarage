import { Navigate, Outlet } from 'react-router-dom'
import { useAuth } from '../contexts/AuthContext'
import { isMobileBrowser } from '../utils/mobile'
import { deviceQuickEntryFirst, quickEntryRedirectKey } from '../utils/quickEntryFirst'

/**
 * Layout-route gate that redirects mobile users to Quick Entry on each new
 * browser session, when the preference is explicitly enabled.
 *
 * Uses a sessionStorage flag (`qe_redirected:<id>`) so that clicking
 * "Dashboard" from Quick Entry works normally for the rest of the session.
 * The flag is cleared on logout, so the redirect fires again on the next
 * login/session. With sign-in off there's no user, so the setting and the
 * flag are this browser's own.
 */
export default function MobileQuickEntryGate() {
  const { user } = useAuth()
  const enabled = user ? user.mobile_quick_entry_enabled === true : deviceQuickEntryFirst()

  if (enabled && isMobileBrowser() && !sessionStorage.getItem(quickEntryRedirectKey(user?.id))) {
    return <Navigate to="/quick-entry" replace />
  }

  return <Outlet />
}
