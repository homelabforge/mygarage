import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen } from '@testing-library/react'
import { MemoryRouter, Routes, Route } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { silenceConsoleError } from '@/__tests__/actWarningGuard'
import * as AuthContext from '../../contexts/AuthContext'
import * as ThemeContext from '../../contexts/ThemeContext'
import { ErrorBoundary } from '../ErrorBoundary'
import Layout from '../Layout'

vi.mock('../../contexts/AuthContext')
vi.mock('../../contexts/ThemeContext')
vi.mock('../../contexts/AccentContext', () => ({
  useAccent: () => ({ accent: 'blue', setAccent: vi.fn() }),
}))

function UnloadablePage(): never {
  throw new TypeError('Failed to fetch dynamically imported module: http://x/assets/Supplies-a1b2.js')
}

// A page opened offline whose code was never downloaded: the nav and the
// offline banner stay, so the pages that do work offline are a tap away.
describe('Layout with a page that cannot load offline', () => {
  const originalOnLine = navigator.onLine

  beforeEach(() => {
    silenceConsoleError()
    Object.defineProperty(navigator, 'onLine', { value: false, configurable: true })
    vi.spyOn(AuthContext, 'useAuth').mockReturnValue({
      user: null,
      isAuthenticated: false,
      isAdmin: false,
      logout: vi.fn(),
      authMode: 'none',
    } as unknown as ReturnType<typeof AuthContext.useAuth>)
    vi.spyOn(ThemeContext, 'useTheme').mockReturnValue({
      theme: 'dark',
      preference: 'dark',
      toggleTheme: vi.fn(),
      setTheme: vi.fn(),
      readStored: vi.fn(),
    })
  })

  afterEach(() => {
    Object.defineProperty(navigator, 'onLine', { value: originalOnLine, configurable: true })
  })

  it('keeps the nav and the offline banner around the message', () => {
    render(
      <ErrorBoundary>
        <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
          <MemoryRouter initialEntries={['/supplies']}>
            <Routes>
              <Route path="/" element={<Layout />}>
                <Route path="supplies" element={<UnloadablePage />} />
              </Route>
            </Routes>
          </MemoryRouter>
        </QueryClientProvider>
      </ErrorBoundary>
    )

    expect(screen.getByText('pageOffline.title')).toBeInTheDocument()
    expect(screen.getByText('offlineBanner.message')).toBeInTheDocument()
    expect(screen.getAllByRole('link').some((l) => l.getAttribute('href') === '/')).toBe(true)
    expect(screen.queryByText('Something went wrong')).not.toBeInTheDocument()
  })
})
