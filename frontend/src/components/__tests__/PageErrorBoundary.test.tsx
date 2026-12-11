import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { lazy, Suspense, useEffect, type ComponentType } from 'react'
import { BrowserRouter, MemoryRouter, Link, Routes, Route, useParams } from 'react-router-dom'
import { silenceConsoleError } from '@/__tests__/actWarningGuard'
import { ErrorBoundary } from '../ErrorBoundary'
import PageErrorBoundary from '../PageErrorBoundary'
import { lazyChunk } from '../../utils/chunkLoadError'

const CHUNK = 'Failed to fetch dynamically imported module: http://x/assets/VehicleDetail-a1b2.js'

function setOnline(value: boolean): void {
  Object.defineProperty(navigator, 'onLine', { value, configurable: true })
}

/** A lazy page whose code can't be downloaded, the way the app's routes load. */
function unloadable(error: Error = new TypeError(CHUNK)): ComponentType {
  return lazy(() => Promise.reject(error))
}

const mounts = { shell: 0, page: 0 }

/** Stands in for the Layout that ProtectedRoute's boundary wraps. */
function Shell(): React.ReactNode {
  useEffect(() => {
    mounts.shell += 1
  }, [])
  return <div data-testid="shell" />
}

/** Outside the boundary, so they stay when it shows the message. */
function Links(): React.ReactNode {
  return (
    <nav>
      <Link to="/other">elsewhere</Link>
      <Link to="/vehicles/X">back</Link>
      <Link to="/vehicles/Y">next vehicle</Link>
      <Link to="/slow">slow page</Link>
    </nav>
  )
}

function VehiclePage(): React.ReactNode {
  const { vin } = useParams()
  useEffect(() => {
    mounts.page += 1
  }, [])
  return <div>Vehicle {vin}</div>
}

/** The app's own boundary and Suspense above the page one, as in App.tsx. */
function renderApp(vehicle: React.ReactNode, { home = false } = {}) {
  return render(
    <ErrorBoundary>
      <MemoryRouter initialEntries={['/vehicles/X']}>
        <Links />
        <Suspense fallback={<div>Loading</div>}>
          <PageErrorBoundary onHome={home ? () => {} : undefined}>
            <Shell />
            <Routes>
              <Route path="/vehicles/:vin" element={vehicle} />
              <Route path="/other" element={<div>Other page</div>} />
            </Routes>
          </PageErrorBoundary>
        </Suspense>
      </MemoryRouter>
    </ErrorBoundary>
  )
}

describe('PageErrorBoundary', () => {
  const originalOnLine = navigator.onLine
  let reload: ReturnType<typeof vi.fn>
  let health: ReturnType<typeof vi.fn>

  beforeEach(() => {
    silenceConsoleError()
    mounts.shell = 0
    mounts.page = 0
    reload = vi.fn()
    // Only reload is replaced: BrowserRouter and the hook read the live URL.
    const real = window.location
    vi.stubGlobal(
      'location',
      new Proxy({} as Location, {
        get: (_target, key) => {
          if (key === 'reload') return reload
          const value: unknown = Reflect.get(real, key)
          return typeof value === 'function' ? value.bind(real) : value
        },
      })
    )
    health = vi.fn().mockResolvedValue({ ok: true })
    vi.stubGlobal('fetch', health)
  })

  afterEach(() => {
    vi.useRealTimers()
    setOnline(originalOnLine)
    vi.unstubAllGlobals()
  })

  it('says the page needs a connection when its code fails to load offline', async () => {
    setOnline(false)
    const Page = unloadable()
    renderApp(<Page />)

    expect(await screen.findByText('pageOffline.title')).toBeInTheDocument()
    expect(screen.queryByText('Something went wrong')).not.toBeInTheDocument()
  })

  it('leaves a failed load while online to the app crash screen', async () => {
    setOnline(true)
    const Page = unloadable()
    renderApp(<Page />)

    expect(await screen.findByText('Something went wrong')).toBeInTheDocument()
    expect(screen.queryByText('pageOffline.title')).not.toBeInTheDocument()
  })

  it('leaves any other error offline to the app crash screen', async () => {
    setOnline(false)
    const Page = unloadable(new TypeError('Cannot read properties of undefined'))
    renderApp(<Page />)

    expect(await screen.findByText('Something went wrong')).toBeInTheDocument()
    expect(screen.queryByText('pageOffline.title')).not.toBeInTheDocument()
  })

  it('reloads once the server answers after the connection is back', async () => {
    setOnline(false)
    const Page = unloadable()
    renderApp(<Page />)
    await screen.findByText('pageOffline.title')
    expect(health).not.toHaveBeenCalled()

    setOnline(true)
    act(() => {
      window.dispatchEvent(new Event('online'))
    })

    await waitFor(() => expect(reload).toHaveBeenCalledTimes(1))
    expect(health).toHaveBeenCalledWith('/api/health', expect.objectContaining({ cache: 'no-store' }))
  })

  // A reload the server can't answer lands on the offline page instead.
  it('waits for the server before reloading, then tries again', async () => {
    setOnline(false)
    const Page = unloadable()
    renderApp(<Page />)
    await screen.findByText('pageOffline.title')

    vi.useFakeTimers()
    health
      .mockResolvedValueOnce({ ok: false })
      .mockRejectedValueOnce(new TypeError('Failed to fetch'))
      .mockResolvedValueOnce({ ok: false })
      .mockResolvedValueOnce({ ok: false })
    setOnline(true)
    await act(async () => {
      window.dispatchEvent(new Event('online'))
    })
    expect(health).toHaveBeenCalledTimes(1)

    await act(async () => {
      await vi.advanceTimersByTimeAsync(1999)
    })
    expect(health).toHaveBeenCalledTimes(1)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1)
    })
    expect(health).toHaveBeenCalledTimes(2)
    expect(reload).not.toHaveBeenCalled()

    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000)
    })
    expect(health).toHaveBeenCalledTimes(3)
    expect(reload).not.toHaveBeenCalled()

    await act(async () => {
      await vi.advanceTimersByTimeAsync(9999)
    })
    expect(health).toHaveBeenCalledTimes(3)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1)
    })
    expect(health).toHaveBeenCalledTimes(4)

    // From then on every 30 s, never faster.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(29_999)
    })
    expect(health).toHaveBeenCalledTimes(4)
    health.mockResolvedValue({ ok: true })
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1)
    })
    expect(health).toHaveBeenCalledTimes(5)
    expect(reload).toHaveBeenCalledTimes(1)
  })

  it('stops asking while offline and starts again on the next reconnect', async () => {
    setOnline(false)
    const Page = unloadable()
    renderApp(<Page />)
    await screen.findByText('pageOffline.title')

    vi.useFakeTimers()
    health.mockResolvedValue({ ok: false })
    setOnline(true)
    await act(async () => {
      window.dispatchEvent(new Event('online'))
    })
    expect(health).toHaveBeenCalledTimes(1)

    setOnline(false)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(60_000)
    })
    expect(health).toHaveBeenCalledTimes(1)

    // A fresh reconnect starts the waits over from the shortest.
    setOnline(true)
    await act(async () => {
      window.dispatchEvent(new Event('online'))
    })
    expect(health).toHaveBeenCalledTimes(2)
    health.mockResolvedValue({ ok: true })
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000)
    })
    expect(health).toHaveBeenCalledTimes(3)
    expect(reload).toHaveBeenCalledTimes(1)
  })

  it('asks once at a time, however many reconnects arrive', async () => {
    setOnline(false)
    const Page = unloadable()
    renderApp(<Page />)
    await screen.findByText('pageOffline.title')

    vi.useFakeTimers()
    let answer: (value: { ok: boolean }) => void = () => {}
    health.mockImplementationOnce(() => new Promise((resolve) => (answer = resolve)))
    health.mockResolvedValue({ ok: false })
    setOnline(true)
    await act(async () => {
      window.dispatchEvent(new Event('online'))
      window.dispatchEvent(new Event('online'))
    })
    expect(health).toHaveBeenCalledTimes(1)

    // Not answered, then a reconnect while the next try waits: that wait is
    // replaced, not doubled.
    await act(async () => {
      answer({ ok: false })
    })
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000)
      window.dispatchEvent(new Event('online'))
    })
    expect(health).toHaveBeenCalledTimes(2)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1500)
    })
    expect(health).toHaveBeenCalledTimes(2)
    expect(reload).not.toHaveBeenCalled()
  })

  // Router navigations run in a transition: while the next page's code loads,
  // the message stays up but the URL has already moved on.
  it('does not reload the next page while it is still loading', async () => {
    window.history.pushState({}, '', '/vehicles/X')
    setOnline(false)
    const Page = unloadable()
    let finish: () => void = () => {}
    const Slow = lazy(() => new Promise<{ default: ComponentType }>((resolve) => (finish = () => resolve({ default: () => <div>Slow page</div> }))))
    render(
      <ErrorBoundary>
        <BrowserRouter>
          <Links />
          <Suspense fallback={<div>Loading</div>}>
            <PageErrorBoundary>
              <Routes>
                <Route path="/vehicles/:vin" element={<Page />} />
                <Route path="/slow" element={<Slow />} />
              </Routes>
            </PageErrorBoundary>
          </Suspense>
        </BrowserRouter>
      </ErrorBoundary>
    )
    await screen.findByText('pageOffline.title')

    let answer: (value: { ok: boolean }) => void = () => {}
    health.mockImplementationOnce(() => new Promise((resolve) => (answer = resolve)))
    setOnline(true)
    act(() => {
      window.dispatchEvent(new Event('online'))
    })
    fireEvent.click(screen.getByText('slow page'))
    expect(screen.getByText('pageOffline.title')).toBeInTheDocument()

    await act(async () => {
      answer({ ok: true })
    })
    expect(reload).not.toHaveBeenCalled()

    await act(async () => {
      finish()
    })
    expect(await screen.findByText('Slow page')).toBeInTheDocument()
    window.history.pushState({}, '', '/')
  })

  function renderBrowser(pages: Record<string, React.ReactNode>) {
    return render(
      <ErrorBoundary>
        <BrowserRouter>
          <Links />
          <Link to="/vehicles/X?tab=fuel">fuel tab</Link>
          <Link to="/other">to the other page</Link>
          <Suspense fallback={<div>Loading</div>}>
            <PageErrorBoundary>
              <Routes>
                {Object.entries(pages).map(([path, element]) => (
                  <Route key={path} path={path} element={element} />
                ))}
              </Routes>
            </PageErrorBoundary>
          </Suspense>
        </BrowserRouter>
      </ErrorBoundary>
    )
  }

  // The App's Suspense sits above the nav: leaving the message must not swap
  // the whole app for the loading screen while the next page's code arrives.
  it('keeps the app on screen while the next page loads', async () => {
    window.history.pushState({}, '', '/vehicles/X')
    setOnline(false)
    const Page = unloadable()
    let finish: () => void = () => {}
    const Slow = lazy(() => new Promise<{ default: ComponentType }>((resolve) => (finish = () => resolve({ default: () => <div>Slow page</div> }))))
    render(
      <ErrorBoundary>
        <BrowserRouter>
          <Suspense fallback={<div>Loading</div>}>
            <Links />
            <PageErrorBoundary>
              <Routes>
                <Route path="/vehicles/:vin" element={<Page />} />
                <Route path="/slow" element={<Slow />} />
              </Routes>
            </PageErrorBoundary>
          </Suspense>
        </BrowserRouter>
      </ErrorBoundary>
    )
    await screen.findByText('pageOffline.title')

    setOnline(true)
    fireEvent.click(screen.getByText('slow page'))
    await waitFor(() => expect(window.location.pathname).toBe('/slow'))
    expect(screen.queryByText('Loading')).not.toBeInTheDocument()
    expect(screen.getByText('elsewhere')).toBeInTheDocument()

    await act(async () => {
      finish()
    })
    expect(await screen.findByText('Slow page')).toBeInTheDocument()
    window.history.pushState({}, '', '/')
  })

  // Same page, so the same message: a reload still brings it.
  it('reloads the failed page after its query changes', async () => {
    window.history.pushState({}, '', '/vehicles/X')
    setOnline(false)
    const Page = unloadable()
    renderBrowser({ '/vehicles/:vin': <Page /> })
    await screen.findByText('pageOffline.title')

    fireEvent.click(screen.getByText('fuel tab'))
    await waitFor(() => expect(window.location.search).toBe('?tab=fuel'))
    expect(screen.getByText('pageOffline.title')).toBeInTheDocument()
    setOnline(true)
    await act(async () => {
      window.dispatchEvent(new Event('online'))
    })

    await waitFor(() => expect(reload).toHaveBeenCalledTimes(1))
    window.history.pushState({}, '', '/')
  })

  it('reloads the next failed page the user moved to', async () => {
    window.history.pushState({}, '', '/vehicles/X')
    setOnline(false)
    const Page = unloadable()
    const Other = unloadable()
    renderBrowser({ '/vehicles/:vin': <Page />, '/other': <Other /> })
    await screen.findByText('pageOffline.title')

    fireEvent.click(screen.getByText('to the other page'))
    await waitFor(() => expect(window.location.pathname).toBe('/other'))
    expect(await screen.findByText('pageOffline.title')).toBeInTheDocument()
    setOnline(true)
    await act(async () => {
      window.dispatchEvent(new Event('online'))
    })

    await waitFor(() => expect(reload).toHaveBeenCalledTimes(1))
    window.history.pushState({}, '', '/')
  })

  // The service worker answers a reload it can't fetch with the offline page.
  it('does not reload if the connection drops again before the server answers', async () => {
    setOnline(false)
    const Page = unloadable()
    renderApp(<Page />)
    await screen.findByText('pageOffline.title')

    let answer: (value: { ok: boolean }) => void = () => {}
    health.mockImplementationOnce(() => new Promise((resolve) => (answer = resolve)))
    setOnline(true)
    act(() => {
      window.dispatchEvent(new Event('online'))
    })
    setOnline(false)
    await act(async () => {
      answer({ ok: true })
    })
    expect(reload).not.toHaveBeenCalled()

    setOnline(true)
    await act(async () => {
      window.dispatchEvent(new Event('online'))
    })
    await waitFor(() => expect(reload).toHaveBeenCalledTimes(1))
  })

  // The download fails offline, but React only gets to the error after the
  // connection is back: it still counts as offline.
  it('takes a page that failed offline even when the error is caught after reconnecting', async () => {
    setOnline(false)
    let fail: (error: Error) => void = () => {}
    const Page = lazyChunk(() => new Promise<{ default: ComponentType }>((_resolve, reject) => (fail = reject)))
    renderApp(<Page />)
    await screen.findByText('Loading')

    await act(async () => {
      fail(new TypeError(CHUNK))
      await Promise.resolve()
      await Promise.resolve()
      setOnline(true)
    })

    expect(await screen.findByText('pageOffline.title')).toBeInTheDocument()
    expect(screen.queryByText('Something went wrong')).not.toBeInTheDocument()
  })

  it('gives up on a request that never answers and asks again', async () => {
    setOnline(false)
    const Page = unloadable()
    renderApp(<Page />)
    await screen.findByText('pageOffline.title')

    vi.useFakeTimers()
    health.mockImplementationOnce(
      (_url: string, init: RequestInit) =>
        new Promise((_resolve, reject) =>
          init.signal?.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')))
        )
    )
    setOnline(true)
    await act(async () => {
      window.dispatchEvent(new Event('online'))
    })
    expect(health).toHaveBeenCalledTimes(1)

    await act(async () => {
      await vi.advanceTimersByTimeAsync(8000 + 2000)
    })
    expect(health).toHaveBeenCalledTimes(2)
    expect(reload).toHaveBeenCalledTimes(1)
  })

  it('leaves no retry waiting once the user has left', async () => {
    setOnline(false)
    const Page = unloadable()
    renderApp(<Page />)
    await screen.findByText('pageOffline.title')

    vi.useFakeTimers()
    let answer: (value: { ok: boolean }) => void = () => {}
    health.mockImplementationOnce(() => new Promise((resolve) => (answer = resolve)))
    setOnline(true)
    await act(async () => {
      window.dispatchEvent(new Event('online'))
    })
    fireEvent.click(screen.getByText('elsewhere'))
    expect(screen.getByText('Other page')).toBeInTheDocument()

    await act(async () => {
      answer({ ok: false })
    })
    expect(vi.getTimerCount()).toBe(0)
  })

  it('does not reload a page the user has already left', async () => {
    setOnline(false)
    const Page = unloadable()
    renderApp(<Page />)
    await screen.findByText('pageOffline.title')

    let answer: (value: { ok: boolean }) => void = () => {}
    health.mockImplementationOnce(() => new Promise((resolve) => (answer = resolve)))
    setOnline(true)
    act(() => {
      window.dispatchEvent(new Event('online'))
    })
    expect(health).toHaveBeenCalledTimes(1)

    fireEvent.click(screen.getByText('elsewhere'))
    await screen.findByText('Other page')
    await act(async () => {
      answer({ ok: true })
    })

    expect(reload).not.toHaveBeenCalled()
  })

  it('does not reload on a reconnect when nothing failed', async () => {
    setOnline(false)
    renderApp(<VehiclePage />)

    setOnline(true)
    act(() => {
      window.dispatchEvent(new Event('online'))
    })

    expect(screen.getByText('Vehicle X')).toBeInTheDocument()
    await act(async () => {})
    expect(health).not.toHaveBeenCalled()
    expect(reload).not.toHaveBeenCalled()
  })

  it('lets the next page render after a navigation', async () => {
    setOnline(false)
    const Page = unloadable()
    renderApp(<Page />)
    await screen.findByText('pageOffline.title')

    fireEvent.click(screen.getByText('elsewhere'))

    expect(screen.getByText('Other page')).toBeInTheDocument()
    expect(screen.queryByText('pageOffline.title')).not.toBeInTheDocument()
  })

  // React.lazy keeps the failed load failed, so coming back to the page once
  // online throws the same error again: it still needs the reload.
  it('reloads a page that failed offline when it is opened again online', async () => {
    setOnline(false)
    const Page = unloadable()
    renderApp(<Page />)
    await screen.findByText('pageOffline.title')
    fireEvent.click(screen.getByText('elsewhere'))
    await screen.findByText('Other page')

    setOnline(true)
    fireEvent.click(screen.getByText('back'))

    expect(await screen.findByText('pageOffline.title')).toBeInTheDocument()
    expect(screen.queryByText('Something went wrong')).not.toBeInTheDocument()
    await waitFor(() => expect(reload).toHaveBeenCalledTimes(1))
    // Caught once: the page change and the catch land together, and the
    // message isn't cleared and caught again (a second, orphaned request).
    expect(health).toHaveBeenCalledTimes(1)
  })

  // ProtectedRoute's boundary wraps the whole Layout: a page change must not
  // rebuild the nav (focus, open menus) or a vehicle page switching vehicles.
  it('keeps the shell and the page mounted across navigations', () => {
    setOnline(true)
    renderApp(<VehiclePage />)
    const shell = screen.getByTestId('shell')

    fireEvent.click(screen.getByText('next vehicle'))
    expect(screen.getByText('Vehicle Y')).toBeInTheDocument()
    fireEvent.click(screen.getByText('elsewhere'))
    expect(screen.getByText('Other page')).toBeInTheDocument()

    expect(screen.getByTestId('shell')).toBe(shell)
    expect(mounts.shell).toBe(1)
    expect(mounts.page).toBe(1)
  })

  it('offers the dashboard where there is no nav to go back with', async () => {
    setOnline(false)
    const Page = unloadable()
    renderApp(<Page />, { home: true })

    const link = await screen.findByRole('link', { name: 'pageOffline.home' })
    expect(link).toHaveAttribute('href', '/')
  })

  it('leaves the dashboard link out inside the app chrome', async () => {
    setOnline(false)
    const Page = unloadable()
    renderApp(<Page />)

    await screen.findByText('pageOffline.title')
    expect(screen.queryByRole('link', { name: 'pageOffline.home' })).not.toBeInTheDocument()
  })
})
