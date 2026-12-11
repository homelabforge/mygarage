import { describe, it, expect, afterEach } from 'vitest'
import { isChunkLoadError, isOfflineChunkError } from '../chunkLoadError'

const CHUNK = 'Failed to fetch dynamically imported module: http://x/assets/VehicleDetail-a1b2.js'

function setOnline(value: boolean): void {
  Object.defineProperty(navigator, 'onLine', { value, configurable: true })
}

describe('isChunkLoadError', () => {
  // What each browser throws when import() of a page's chunk can't be fetched.
  it.each([
    ['Chrome', new TypeError(CHUNK)],
    ['Firefox', new TypeError('error loading dynamically imported module: http://x/assets/VehicleDetail-a1b2.js')],
    ['Safari', new TypeError('Importing a module script failed.')],
    // Vite's own, a plain Error.
    ['Vite CSS preload', new Error('Unable to preload CSS for /assets/VehicleDetail-a1b2.css')],
  ])('knows %s', (_browser, error) => {
    expect(isChunkLoadError(error)).toBe(true)
  })

  it('leaves every other error alone', () => {
    expect(isChunkLoadError(new TypeError('Cannot read properties of undefined'))).toBe(false)
    expect(isChunkLoadError(new Error('Network Error'))).toBe(false)
    expect(isChunkLoadError('Failed to fetch dynamically imported module')).toBe(false)
    expect(isChunkLoadError(null)).toBe(false)
  })
})

describe('isOfflineChunkError', () => {
  const originalOnLine = navigator.onLine

  afterEach(() => {
    setOnline(originalOnLine)
  })

  it('takes a chunk that failed offline', () => {
    setOnline(false)
    expect(isOfflineChunkError(new TypeError(CHUNK))).toBe(true)
  })

  it('leaves a chunk that failed online to the crash screen', () => {
    setOnline(true)
    expect(isOfflineChunkError(new TypeError(CHUNK))).toBe(false)
  })

  it('leaves any other error offline alone', () => {
    setOnline(false)
    expect(isOfflineChunkError(new TypeError('Cannot read properties of undefined'))).toBe(false)
  })

  // React.lazy keeps a failed import failed and throws the same error on every
  // later render, so after reconnecting that error still means "offline".
  it('still takes the same error once back online', () => {
    const error = new TypeError(CHUNK)
    setOnline(false)
    isOfflineChunkError(error)

    setOnline(true)
    expect(isOfflineChunkError(error)).toBe(true)
  })

  it('does not take a new failure online just because another one failed offline', () => {
    setOnline(false)
    isOfflineChunkError(new TypeError(CHUNK))

    setOnline(true)
    expect(isOfflineChunkError(new TypeError(CHUNK))).toBe(false)
  })
})
