import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import { lazy, Suspense, useState, type ComponentType } from 'react'
import { silenceConsoleError } from '@/__tests__/actWarningGuard'
import { ErrorBoundary } from '../ErrorBoundary'
import ChunkBoundary from '../ChunkBoundary'

const CHUNK = 'Failed to fetch dynamically imported module: http://x/assets/LeafletMap-a1b2.js'

function setOnline(value: boolean): void {
  Object.defineProperty(navigator, 'onLine', { value, configurable: true })
}

function unloadable(error: Error = new TypeError(CHUNK)): ComponentType {
  return lazy(() => Promise.reject(error))
}

/** A page with a lazy part (a map, a drawer section) the user can close and open again. */
function Host({ Part }: { Part: ComponentType }): React.ReactNode {
  const [open, setOpen] = useState(true)
  return (
    <div>
      <p>Rest of the page</p>
      <button type="button" onClick={() => setOpen((value) => !value)}>
        toggle
      </button>
      {open ? (
        <ChunkBoundary part="map">
          <Suspense fallback={<div>Loading map</div>}>
            <Part />
          </Suspense>
        </ChunkBoundary>
      ) : null}
    </div>
  )
}

function renderHost(Part: ComponentType) {
  return render(
    <ErrorBoundary>
      <Host Part={Part} />
    </ErrorBoundary>
  )
}

describe('ChunkBoundary', () => {
  const originalOnLine = navigator.onLine
  let reload: ReturnType<typeof vi.fn>
  let health: ReturnType<typeof vi.fn>

  beforeEach(() => {
    silenceConsoleError()
    reload = vi.fn()
    vi.stubGlobal('location', { ...window.location, reload })
    health = vi.fn().mockResolvedValue({ ok: true })
    vi.stubGlobal('fetch', health)
  })

  afterEach(() => {
    setOnline(originalOnLine)
    vi.unstubAllGlobals()
  })

  it('keeps the page and says that part needs a connection', async () => {
    setOnline(false)
    renderHost(unloadable())

    expect(await screen.findByText('pageOffline.map')).toBeInTheDocument()
    expect(screen.getByText('Rest of the page')).toBeInTheDocument()
    expect(screen.queryByText('Something went wrong')).not.toBeInTheDocument()
  })

  // A reload the server can't answer lands on the offline page (a static card
  // with no way back in an installed app), so the button waits for the server.
  it('offers a reload only once the server answers, and never reloads by itself', async () => {
    setOnline(false)
    renderHost(unloadable())
    await screen.findByText('pageOffline.map')
    expect(screen.queryByRole('button', { name: 'pageOffline.reload' })).not.toBeInTheDocument()

    let answer: (value: { ok: boolean }) => void = () => {}
    health.mockImplementationOnce(() => new Promise((resolve) => (answer = resolve)))
    setOnline(true)
    act(() => {
      window.dispatchEvent(new Event('online'))
    })
    expect(health).toHaveBeenCalledWith('/api/health', expect.objectContaining({ cache: 'no-store' }))
    expect(screen.queryByRole('button', { name: 'pageOffline.reload' })).not.toBeInTheDocument()
    expect(screen.getByText('pageOffline.map')).toBeInTheDocument()

    await act(async () => {
      answer({ ok: true })
    })
    expect(screen.getByText('pageOffline.backOnline')).toBeInTheDocument()
    expect(screen.queryByText('pageOffline.map')).not.toBeInTheDocument()
    expect(reload).not.toHaveBeenCalled()

    fireEvent.click(screen.getByRole('button', { name: 'pageOffline.reload' }))
    expect(reload).toHaveBeenCalledTimes(1)
  })

  it('takes the reload back away when the connection drops again', async () => {
    setOnline(false)
    renderHost(unloadable())
    await screen.findByText('pageOffline.map')
    setOnline(true)
    await act(async () => {
      window.dispatchEvent(new Event('online'))
    })
    expect(screen.getByRole('button', { name: 'pageOffline.reload' })).toBeInTheDocument()

    setOnline(false)
    act(() => {
      window.dispatchEvent(new Event('offline'))
    })
    expect(screen.queryByRole('button', { name: 'pageOffline.reload' })).not.toBeInTheDocument()
    expect(screen.getByText('pageOffline.map')).toBeInTheDocument()

    setOnline(true)
    await act(async () => {
      window.dispatchEvent(new Event('online'))
    })
    expect(screen.getByRole('button', { name: 'pageOffline.reload' })).toBeInTheDocument()
    expect(health).toHaveBeenCalledTimes(2)
  })

  it('still says so when that part is opened again online', async () => {
    setOnline(false)
    renderHost(unloadable())
    await screen.findByText('pageOffline.map')
    fireEvent.click(screen.getByText('toggle'))
    expect(screen.queryByText('pageOffline.map')).not.toBeInTheDocument()

    setOnline(true)
    fireEvent.click(screen.getByText('toggle'))

    expect(await screen.findByRole('button', { name: 'pageOffline.reload' })).toBeInTheDocument()
    expect(screen.getByText('pageOffline.backOnline')).toBeInTheDocument()
    expect(screen.queryByText('Something went wrong')).not.toBeInTheDocument()
  })

  it('leaves a failed load while online to the app crash screen', async () => {
    setOnline(true)
    renderHost(unloadable())

    expect(await screen.findByText('Something went wrong')).toBeInTheDocument()
  })

  it('leaves any other error offline to the app crash screen', async () => {
    setOnline(false)
    renderHost(unloadable(new TypeError('Cannot read properties of undefined')))

    expect(await screen.findByText('Something went wrong')).toBeInTheDocument()
  })
})
