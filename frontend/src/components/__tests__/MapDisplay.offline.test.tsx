import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen } from '@testing-library/react'
import { silenceConsoleError } from '@/__tests__/actWarningGuard'
import { ErrorBoundary } from '../ErrorBoundary'

// What the map's lazy import throws when its code can't be downloaded.
vi.mock('../maps/LeafletMap', () => ({
  default: () => {
    throw new TypeError('Failed to fetch dynamically imported module: http://x/assets/LeafletMap-a1b2.js')
  },
}))

import MapDisplay from '../MapDisplay'

describe('MapDisplay offline', () => {
  const originalOnLine = navigator.onLine

  beforeEach(() => {
    silenceConsoleError()
    Object.defineProperty(navigator, 'onLine', { value: false, configurable: true })
  })

  afterEach(() => {
    Object.defineProperty(navigator, 'onLine', { value: originalOnLine, configurable: true })
  })

  it('says the map needs a connection instead of losing the page', async () => {
    render(
      <ErrorBoundary>
        <MapDisplay pois={[]} userLocation={{ lat: 0, lng: 0 }} radiusMeters={1000} onMarkerClick={() => {}} />
      </ErrorBoundary>
    )

    expect(await screen.findByText('pageOffline.map')).toBeInTheDocument()
    expect(screen.queryByText('Something went wrong')).not.toBeInTheDocument()
  })
})
