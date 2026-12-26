/**
 * Settings > System gives one way into Family Management at a time. The card's
 * button is there for a signed-in admin with local or SSO saved, and the Local
 * panel's button only shows while that card is hidden.
 */
import { useEffect } from 'react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { SettingsProvider, useSettings } from '@/contexts/SettingsContext'

const h = vi.hoisted(() => ({
  isAdmin: true,
  isAuthenticated: true,
  authMode: 'local',
}))

// What the tab last told the window, so a test can see a button open it.
const familyModal = vi.hoisted(() => ({ isOpen: false }))

vi.mock('@/services/api', () => ({
  default: {
    get: vi.fn(),
    post: vi.fn(),
    put: vi.fn(),
  },
}))

vi.mock('react-i18next', () => {
  const stableT = (key: string) => key
  return {
    useTranslation: () => ({
      t: stableT,
      i18n: { language: 'en', changeLanguage: () => Promise.resolve() },
    }),
    Trans: ({ children }: { children: React.ReactNode }) => children,
    initReactI18next: { type: '3rdParty', init: () => {} },
  }
})

vi.mock('@/contexts/AuthContext', () => ({
  useAuth: () => ({
    isAuthenticated: h.isAuthenticated,
    isAdmin: h.isAdmin,
    authMode: h.authMode,
    publicSettingsLoaded: true,
    user: h.isAuthenticated ? { unit_preference: 'imperial', language: 'en', currency_code: 'USD' } : null,
    refreshUser: vi.fn(),
    refreshPublicSettings: vi.fn(),
    householdTimeZone: null,
  }),
}))

vi.mock('sonner', () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn(), loading: vi.fn() },
}))

// Children with their own data fetching; not under test here.
vi.mock('@/components/ArchivedVehiclesList', () => ({ default: () => null }))
vi.mock('@/components/modals/OIDCModal', () => ({ default: () => null }))
vi.mock('@/components/modals/FamilyManagementModal', () => ({
  default: ({ isOpen }: { isOpen: boolean }) => {
    familyModal.isOpen = isOpen
    return null
  },
}))

import api from '@/services/api'
import SettingsSystemTab from '../SettingsSystemTab'
import { withConfirm } from '../../../__tests__/confirmHelpers'

const mockedApi = vi.mocked(api)

type Mode = 'none' | 'local' | 'oidc'

// Not the tab's starting zone, so the box showing it means /settings has landed.
const STORED_ZONE = 'America/Chicago'

function ActiveSystemTab(): React.ReactElement {
  const { setCurrentTabId } = useSettings()
  useEffect(() => {
    setCurrentTabId('system')
  }, [setCurrentTabId])
  return <SettingsSystemTab />
}

function renderTab(): void {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={queryClient}>
      <SettingsProvider>
        <ActiveSystemTab />
      </SettingsProvider>
    </QueryClientProvider>,
    { wrapper: withConfirm },
  )
}

/** Serves the saved sign-in mode, and signs this browser in the way the app would see it. */
function savedMode(mode: Mode): void {
  // With sign-in off there's one user, nobody's signed in, and nobody's an admin.
  h.authMode = mode
  h.isAdmin = mode !== 'none'
  h.isAuthenticated = mode !== 'none'
  mockedApi.get.mockImplementation((url: string) => {
    if (url === '/settings') {
      return Promise.resolve({
        data: { settings: [{ key: 'timezone', value: STORED_ZONE }, { key: 'auth_mode', value: mode }] },
      })
    }
    if (url === '/auth/users/count') return Promise.resolve({ data: { has_users: true } })
    if (url === '/dashboard') return Promise.resolve({ data: { total_vehicles: 0 } })
    if (url === '/health') return Promise.resolve({ data: { authenticator_detected: false } })
    return Promise.resolve({ data: {} })
  })
}

/** Waits for the saved mode to land on its tab, then opens the tab for `viewed`. */
async function view(saved: Mode, viewed: Mode): Promise<void> {
  // None is the tab's starting mode too, so wait for the read itself before trusting the tab.
  await screen.findByDisplayValue(STORED_ZONE)
  await screen.findByRole('button', { name: new RegExp(`^auth\\.${saved} ?auth\\.current$`) })
  fireEvent.click(screen.getByRole('button', { name: new RegExp(`^auth\\.${viewed}( ?auth\\.current)?$`) }))
}

/** Every button on the tab that opens Family Management, by name. */
function familyButtons(): string[] {
  return [
    ...screen.queryAllByRole('button', { name: 'family.manage' }),
    ...screen.queryAllByRole('button', { name: 'auth.manageAuth' }),
  ].map((button) => button.textContent ?? '')
}

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  familyModal.isOpen = false
  mockedApi.post.mockResolvedValue({ data: {} })
  mockedApi.put.mockResolvedValue({ data: {} })
})

describe('SettingsSystemTab: one way into Family Management at a time', () => {
  // Local or SSO saved with the Local tab up is where both buttons showed; those two rows are the fix.
  // The other seven are regression guards that read the same on main.
  it.each([
    ['none', 'none', []],
    ['none', 'local', ['auth.manageAuth']],
    ['none', 'oidc', []],
    ['local', 'none', ['family.manage']],
    ['local', 'local', ['family.manage']],
    ['local', 'oidc', ['family.manage']],
    ['oidc', 'none', ['family.manage']],
    ['oidc', 'local', ['family.manage']],
    ['oidc', 'oidc', ['family.manage']],
  ] as [Mode, Mode, string[]][])('saved %s, viewing %s: %j', async (saved, viewed, names) => {
    savedMode(saved)
    renderTab()
    await view(saved, viewed)

    expect(familyButtons()).toEqual(names)
  })

  it('with sign-in off, the Local panel button opens Family Management', async () => {
    // Regression guard: with sign-in off this button is the only way into the window.
    // It proves the way in, not what the window can do on a given install.
    savedMode('none')
    renderTab()
    await view('none', 'local')
    expect(familyModal.isOpen).toBe(false)

    fireEvent.click(screen.getByRole('button', { name: 'auth.manageAuth' }))

    await waitFor(() => expect(familyModal.isOpen).toBe(true))
  })

  it('an admin with local saved, viewing Local: the card button opens Family Management and the panel has none', async () => {
    savedMode('local')
    renderTab()
    await view('local', 'local')
    expect(familyModal.isOpen).toBe(false)

    fireEvent.click(screen.getByRole('button', { name: 'family.manage' }))

    await waitFor(() => expect(familyModal.isOpen).toBe(true))
    expect(screen.queryByRole('button', { name: 'auth.manageAuth' })).toBeNull()
  })

  it('local saved while this browser still runs with sign-in off: the Local panel button is the way in', async () => {
    // Regression guard: the card wants a signed-in admin, so with none yet the panel keeps its button.
    savedMode('local')
    h.authMode = 'none'
    h.isAdmin = false
    h.isAuthenticated = false
    renderTab()
    await view('local', 'local')

    expect(familyButtons()).toEqual(['auth.manageAuth'])
  })

  it('none saved while this browser is still signed in as an admin: the Local panel button is the way in', async () => {
    // Regression guard: the panel's button goes by the card, not by who's signed in.
    savedMode('none')
    h.authMode = 'local'
    h.isAdmin = true
    h.isAuthenticated = true
    renderTab()
    await view('none', 'local')

    expect(familyButtons()).toEqual(['auth.manageAuth'])
  })
})
