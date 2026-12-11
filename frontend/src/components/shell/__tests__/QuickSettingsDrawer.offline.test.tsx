/**
 * The drawer's preferences load on first open. Offline, before they were ever
 * downloaded, the drawer says they need a connection and keeps the rest of
 * itself; the gear sits in the nav, above the page boundary, so without its
 * own boundary this took down the whole app.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { silenceConsoleError } from '@/__tests__/actWarningGuard'
import { ErrorBoundary } from '../../ErrorBoundary'

const h = vi.hoisted(() => ({
  chunk: new TypeError('Importing a module script failed.'),
}))

vi.mock('../../../contexts/AccentContext', () => ({
  useAccent: () => ({ accent: 'blue', setAccent: vi.fn() }),
}))
vi.mock('../../../contexts/AuthContext', () => ({
  useAuth: () => ({
    isAuthenticated: true,
    refreshUser: vi.fn(),
    applySaved: vi.fn(),
    logout: vi.fn(),
    authMode: 'local',
  }),
}))
vi.mock('../../../services/api', () => ({ default: { put: vi.fn() } }))
// What its lazy import throws when the code can't be downloaded.
vi.mock('../../settings/QuickSettingsPreferences', () => ({
  default: () => {
    throw h.chunk
  },
}))

import QuickSettingsDrawer from '../QuickSettingsDrawer'

describe('QuickSettingsDrawer offline', () => {
  const originalOnLine = navigator.onLine

  beforeEach(() => {
    silenceConsoleError()
    Object.defineProperty(navigator, 'onLine', { value: false, configurable: true })
  })

  afterEach(() => {
    Object.defineProperty(navigator, 'onLine', { value: originalOnLine, configurable: true })
  })

  it('keeps the drawer and says the preferences need a connection', async () => {
    render(
      <ErrorBoundary>
        <MemoryRouter>
          <QuickSettingsDrawer />
        </MemoryRouter>
      </ErrorBoundary>
    )
    fireEvent.click(screen.getByRole('button', { name: 'quickSettings' }))

    expect(await screen.findByText('pageOffline.preferences')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'allSettings' })).toBeInTheDocument()
    expect(screen.queryByText('Something went wrong')).not.toBeInTheDocument()
  })
})
