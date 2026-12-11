/**
 * Quick Entry sits under ProtectedRoute without the Layout, so its page code
 * failing to download offline is caught here instead.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { silenceConsoleError } from '@/__tests__/actWarningGuard'
import { ErrorBoundary } from '../ErrorBoundary'

const auth = vi.hoisted(() => ({
  value: { isAuthenticated: true, loading: false, authMode: 'local', user: null } as Record<string, unknown>,
}))
vi.mock('../../contexts/AuthContext', () => ({ useAuth: () => auth.value }))
vi.mock('../../utils/mobile', () => ({ isMobileBrowser: () => true }))

import ProtectedRoute from '../ProtectedRoute'
import MobileQuickEntryGate from '../MobileQuickEntryGate'

function UnloadableQuickEntry(): never {
  throw new TypeError('Importing a module script failed.')
}

describe('ProtectedRoute with a page that cannot load offline', () => {
  const originalOnLine = navigator.onLine

  beforeEach(() => {
    silenceConsoleError()
    Object.defineProperty(navigator, 'onLine', { value: false, configurable: true })
  })

  afterEach(() => {
    Object.defineProperty(navigator, 'onLine', { value: originalOnLine, configurable: true })
    sessionStorage.clear()
  })

  it.each(['local', 'none'])('says it needs a connection with sign-in %s', (authMode) => {
    auth.value = { isAuthenticated: authMode === 'local', loading: false, authMode }
    render(
      <ErrorBoundary>
        <MemoryRouter initialEntries={['/quick-entry']}>
          <Routes>
            <Route element={<ProtectedRoute />}>
              <Route path="/quick-entry" element={<UnloadableQuickEntry />} />
            </Route>
          </Routes>
        </MemoryRouter>
      </ErrorBoundary>
    )

    expect(screen.getByText('pageOffline.title')).toBeInTheDocument()
    expect(screen.queryByText('Something went wrong')).not.toBeInTheDocument()
    // No nav around it here, so it offers the way back.
    expect(screen.getByRole('link', { name: 'pageOffline.home' })).toHaveAttribute('href', '/')
  })

  // Quick Entry never loaded, so it never marked this session as having been
  // there, and the gate would send the dashboard link straight back to it.
  it('gets the user past the Quick Entry first redirect to the dashboard', () => {
    auth.value = {
      isAuthenticated: true,
      loading: false,
      authMode: 'local',
      user: { id: 7, mobile_quick_entry_enabled: true },
    }
    render(
      <ErrorBoundary>
        <MemoryRouter initialEntries={['/quick-entry']}>
          <Routes>
            <Route element={<ProtectedRoute />}>
              <Route path="/quick-entry" element={<UnloadableQuickEntry />} />
              <Route element={<MobileQuickEntryGate />}>
                <Route index element={<div>Dashboard page</div>} />
              </Route>
            </Route>
          </Routes>
        </MemoryRouter>
      </ErrorBoundary>
    )

    fireEvent.click(screen.getByRole('link', { name: 'pageOffline.home' }))

    expect(screen.getByText('Dashboard page')).toBeInTheDocument()
    expect(screen.queryByText('pageOffline.title')).not.toBeInTheDocument()
  })
})
