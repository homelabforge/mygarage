import { lazy } from 'react'

/**
 * Whether an error is a page's code failing to download: what `import()` of a
 * lazy route throws when its chunk can't be fetched. Each browser words it
 * differently, and Vite throws its own when a chunk's CSS can't be preloaded.
 */
const CHUNK_LOAD_MESSAGES = [
  'Failed to fetch dynamically imported module', // Chrome, Edge
  'error loading dynamically imported module', // Firefox
  'Importing a module script failed', // Safari
  'Unable to preload CSS for', // Vite
]

export function isChunkLoadError(error: unknown): boolean {
  if (!(error instanceof Error)) return false
  return CHUNK_LOAD_MESSAGES.some((message) => error.message.includes(message))
}

// React.lazy keeps a failed load failed and throws the same error object on
// every later render, so an error caught offline still means "offline" after
// reconnecting. A new failure while online isn't in here and stays a crash.
const failedOffline = new WeakSet<Error>()

/**
 * React.lazy for the app's code: an import that fails while offline is noted
 * as it fails. React only gets to the error on its next render, and the
 * connection can be back by then. Every lazy goes through this
 * (src/__tests__/lazy-parts-offline.test.ts).
 */
export const lazyChunk: typeof lazy = (load) =>
  lazy(() =>
    load().catch((error: unknown) => {
      if (!navigator.onLine && error instanceof Error && isChunkLoadError(error)) failedOffline.add(error)
      throw error
    })
  )

/**
 * Whether an error is a page's code that couldn't download because the device
 * was offline: now, or when this same error failed or was first caught.
 * Remembers the errors it takes.
 */
export function isOfflineChunkError(error: unknown): boolean {
  if (!(error instanceof Error) || !isChunkLoadError(error)) return false
  if (failedOffline.has(error)) return true
  if (navigator.onLine) return false
  failedOffline.add(error)
  return true
}
