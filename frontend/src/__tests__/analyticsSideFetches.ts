import { afterEach, beforeEach, expect, type MockInstance } from 'vitest'
import { waitFor } from '@testing-library/react'
import { silenceConsoleError } from './actWarningGuard'

/** The analytics page's side fetches, by the word its failure log uses. */
export type SideFetch = 'vendor' | 'seasonal' | 'tire'

/**
 * For analytics tests whose fixtures fail the side fetches. The page logs each
 * failure and carries on, so console.error is quiet for the whole file, and the
 * wait this hands back checks the quieted lines are exactly those failures.
 * List a fetch twice when the test loads it twice.
 */
export function silenceSideFetchLogs(): (...failed: SideFetch[]) => Promise<void> {
  let consoleError: MockInstance<typeof console.error>
  beforeEach(() => {
    consoleError = silenceConsoleError()
  })
  afterEach(() => {
    consoleError.mockRestore()
  })
  // The tire line also marks the end of TireAnalyticsSection's own load, which
  // only starts once the page has rendered.
  return (...failed) =>
    waitFor(() => {
      const logged = consoleError.mock.calls.map(([line]) => String(line)).sort()
      expect(logged).toEqual(failed.map((name) => `Failed to fetch ${name} analytics:`).sort())
    })
}
