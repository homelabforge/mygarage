import { afterEach, beforeEach, expect, type MockInstance } from 'vitest'
import { waitFor } from '@testing-library/react'
import { silenceConsoleError } from './actWarningGuard'

/** The analytics page's side fetches, by the word its failure log uses. */
export type SideFetch = 'vendor' | 'seasonal' | 'tire'

/** Any other line a test expects the page to log, spelled out in full. */
export interface OtherLine {
  other: string
}

/**
 * For analytics tests whose fixtures fail the side fetches. The page logs each
 * failure and carries on, so console.error is quiet for the whole file, and the
 * wait this hands back checks the lines logged since its last check are exactly
 * the ones listed. List a fetch twice when the test loads it twice.
 *
 * It fails closed: a test that never waits, or logs anything after its last
 * check, fails in its own afterEach.
 */
export function silenceSideFetchLogs(): (...expected: Array<SideFetch | OtherLine>) => Promise<void> {
  let consoleError: MockInstance<typeof console.error>
  let checked = 0
  let waited = false
  const lines = (): string[] => consoleError.mock.calls.map(([line]) => String(line))

  beforeEach(() => {
    consoleError = silenceConsoleError()
    checked = 0
    waited = false
  })
  afterEach(() => {
    try {
      // Restored mid-test, the spy stops collecting, so nothing after it got checked.
      // The spy is the method it replaced, hence the identity check.
      if ((console.error as unknown) !== consoleError) throw new Error('console.error was restored mid-test, so its lines went unchecked')
      const unchecked = JSON.stringify(lines().slice(checked))
      if (!waited) throw new Error(`never waited for its logs, so nothing checked what console.error swallowed: ${unchecked}`)
      if (unchecked !== '[]') throw new Error(`console.error swallowed lines after the last check: ${unchecked}`)
    } finally {
      consoleError.mockRestore()
    }
  })

  // The tire line also marks the end of TireAnalyticsSection's own load, which
  // only starts once the page has rendered.
  return async (...expected) => {
    const want = expected.map((e) => (typeof e === 'string' ? `Failed to fetch ${e} analytics:` : e.other)).sort()
    // Counted inside the check, so a line logged while waitFor settles stays unchecked.
    let upTo = checked
    await waitFor(() => {
      const fresh = lines().slice(checked)
      expect([...fresh].sort()).toEqual(want)
      upTo = checked + fresh.length
    })
    checked = upTo
    waited = true
  }
}
