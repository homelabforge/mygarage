import { createContext, useContext, useState, type ReactNode } from 'react'
import { act, renderHook, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { ThemePreference } from '../../constants/theme'
import { ThemeProvider } from '../../contexts/ThemeContext'
import { useThemePreference } from '../useThemePreference'
import { useThemeSync } from '../useThemeSync'

const { put, refreshUserSpy } = vi.hoisted(() => ({ put: vi.fn(), refreshUserSpy: vi.fn() }))
vi.mock('../../services/api', () => ({ default: { put } }))
vi.mock('../../contexts/AuthContext', () => ({ useAuth: () => useContext(TestAuthContext) }))

type Reply = { data: { id: number; theme: ThemePreference } }
function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (error: Error) => void
  const promise = new Promise<T>((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

type TestUser = Reply['data']
// One account unless a test switches it. Stable, like the real one.
let owner = '1'
const currentOwner = (): string => owner

const TestAuthContext = createContext<{
  user: TestUser
  currentOwner: () => string
  isAuthenticated: boolean
  authMode: string
  applySaved: (saved: TestUser, field: 'theme') => void
  refreshUser: () => Promise<void>
} | null>(null)

function useSyncAndSelect() {
  useThemeSync()
  return useThemePreference()
}

beforeEach(() => {
  vi.resetAllMocks()
  localStorage.clear()
  owner = '1'
  vi.stubGlobal('matchMedia', () => Object.assign(new EventTarget(), { matches: true }))
  document.documentElement.classList.remove('light', 'dark')
})

afterEach(() => vi.unstubAllGlobals())

describe('rapid theme selections with account synchronization', () => {
  it.each(['success', 'failure'] as const)('keeps the second selection when its save ends in %s', async (outcome) => {
    const first = deferred<Reply>()
    const second = deferred<Reply>()
    const staleReload = deferred<void>()
    const firstReply: Reply = { data: { id: 1, theme: 'light' } }
    put.mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise)

    function Wrapper({ children }: { children: ReactNode }) {
      const [user, setUser] = useState<TestUser>({ id: 1, theme: 'dark' })
      const applySaved = (saved: TestUser, field: 'theme') => setUser(current => ({ ...current, [field]: saved[field] }))
      const refreshUser = async () => {
        refreshUserSpy()
        await staleReload.promise
        setUser(firstReply.data)
      }
      return (
        <ThemeProvider>
          <TestAuthContext.Provider value={{ user, currentOwner, isAuthenticated: true, authMode: 'local', applySaved, refreshUser }}>
            {children}
          </TestAuthContext.Provider>
        </ThemeProvider>
      )
    }

    const { result } = renderHook(useSyncAndSelect, { wrapper: Wrapper })
    act(() => result.current.toggleTheme())
    expect(result.current.preference).toBe('light')
    await waitFor(() => expect(put).toHaveBeenCalledTimes(1))
    // The first PUT finishes, but the older implementation still awaits an
    // account reload. The next click must not be overwritten by that reply.
    await act(async () => first.resolve(firstReply))
    act(() => result.current.toggleTheme())
    expect(result.current.preference).toBe('system')
    await act(async () => staleReload.resolve())
    await waitFor(() => expect(put).toHaveBeenCalledTimes(2))
    expect(result.current.preference).toBe('system')
    expect(localStorage.getItem('theme')).toBe('system')
    expect(refreshUserSpy).not.toHaveBeenCalled()
    expect(put.mock.calls).toEqual([['/auth/me', { theme: 'light' }], ['/auth/me', { theme: 'system' }]])

    await act(async () => {
      if (outcome === 'success') second.resolve({ data: { id: 1, theme: 'system' } })
      else second.reject(new Error('save failed'))
    })
    expect(result.current.preference).toBe('system')
    expect(localStorage.getItem('theme')).toBe('system')
    put.mockResolvedValueOnce({ data: { id: 1, theme: 'dark' } })
    await act(async () => result.current.toggleTheme())
    expect(result.current.preference).toBe('dark')
  })
})

/** Signed in with a dark theme; `reload` takes what the server answers next, as a ping from another tab does. */
function AccountWrapper({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<TestUser>({ id: 1, theme: 'dark' })
  const applySaved = (saved: TestUser, field: 'theme') =>
    setUser((current) => (current.id === saved.id ? { ...current, [field]: saved[field] } : current))
  const refreshUser = async () => setUser(refreshUserSpy())
  return (
    <ThemeProvider>
      <TestAuthContext.Provider
        value={{ user, currentOwner, isAuthenticated: true, authMode: 'local', applySaved, refreshUser }}
      >
        {children}
      </TestAuthContext.Provider>
    </ThemeProvider>
  )
}

function useSelectAndReload() {
  const reload = useContext(TestAuthContext)!.refreshUser
  return { ...useSyncAndSelect(), reload }
}

type Rendered = { current: ReturnType<typeof useSelectAndReload> }
async function reloadWith(result: Rendered, answer: TestUser): Promise<void> {
  refreshUserSpy.mockReturnValueOnce(answer)
  await act(async () => result.current.reload())
}

describe('an account reload while a pick is still being saved', () => {
  it.each(['success', 'failure'] as const)('keeps the pending pick when its save ends in %s', async (outcome) => {
    const second = deferred<Reply>()
    put.mockResolvedValueOnce({ data: { id: 1, theme: 'light' } }).mockReturnValueOnce(second.promise)
    const { result } = renderHook(useSelectAndReload, { wrapper: AccountWrapper })

    act(() => result.current.setTheme('light'))
    act(() => result.current.setTheme('system'))
    await waitFor(() => expect(put).toHaveBeenCalledTimes(2))
    // Light is saved and System isn't yet, so a reload answers with Light.
    await reloadWith(result, { id: 1, theme: 'light' })
    expect(result.current.preference).toBe('system')

    await act(async () => {
      if (outcome === 'success') second.resolve({ data: { id: 1, theme: 'system' } })
      else second.reject(new Error('save failed'))
    })
    expect(result.current.preference).toBe('system')
    expect(localStorage.getItem('theme')).toBe('system')

    // Nothing's pending any more, so the account's value counts again.
    await reloadWith(result, { id: 1, theme: 'dark' })
    expect(result.current.preference).toBe('dark')
  })

  it("doesn't hold back the next account's own theme", async () => {
    const first = deferred<Reply>()
    put.mockReturnValueOnce(first.promise)
    const { result } = renderHook(useSelectAndReload, { wrapper: AccountWrapper })
    act(() => result.current.setTheme('system'))
    await waitFor(() => expect(put).toHaveBeenCalledTimes(1))

    owner = '2'
    await reloadWith(result, { id: 2, theme: 'light' })
    expect(result.current.preference).toBe('light')

    await act(async () => first.resolve({ data: { id: 1, theme: 'system' } }))
    expect(result.current.preference).toBe('light')
  })
})
