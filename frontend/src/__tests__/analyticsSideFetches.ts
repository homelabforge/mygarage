import { afterEach, beforeEach, expect, type MockInstance } from 'vitest'
import { cleanup, waitFor } from '@testing-library/react'
import { silenceConsoleError } from './actWarningGuard'

/** The analytics page's side fetches, by the word its failure log uses. */
export type SideFetch = 'vendor' | 'seasonal' | 'tire' | 'fuel blend'

/** What one mount of the page fetches on the side, on a motorized vehicle. */
export const FULL_PAGE_LOAD = ['vendor', 'seasonal', 'tire', 'fuel blend'] as const satisfies readonly SideFetch[]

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
 * check (unmount included), fails in its own afterEach.
 */
export function silenceSideFetchLogs(): (...expected: Array<SideFetch | OtherLine>) => Promise<void> {
  let consoleError: MockInstance<typeof console.error>
  let silence: unknown
  // Kept as they're printed, not read off the spy, so vi.clearAllMocks() can't drop any.
  let logged: string[] = []
  let checked = 0
  let waited = false

  beforeEach(() => {
    logged = []
    checked = 0
    waited = false
    consoleError = silenceConsoleError((args) => logged.push(String(args[0])))
    silence = consoleError.getMockImplementation()
  })
  afterEach(() => {
    try {
      // Unmount here, so what the page logs on its way out gets checked whatever
      // order the file registered its own cleanup in.
      cleanup()
      // Restored mid-test, the spy stops collecting, so nothing after it got checked.
      // The spy is the method it replaced, hence the identity check.
      if ((console.error as unknown) !== consoleError) throw new Error('console.error was restored mid-test, so its lines went unchecked')
      // Reset, it prints again instead of collecting.
      if (consoleError.getMockImplementation() !== silence) throw new Error("console.error's silence was reset mid-test, so its lines went unchecked")
      const unchecked = JSON.stringify(logged.slice(checked))
      if (!waited) throw new Error(`never waited for its logs, so nothing checked what console.error swallowed: ${unchecked}`)
      if (unchecked !== '[]') throw new Error(`console.error swallowed lines after the last check: ${unchecked}`)
    } finally {
      consoleError.mockRestore()
    }
  })

  // The tire and fuel blend lines also mark the end of those sections' own
  // loads, which only start once the page has rendered.
  return async (...expected) => {
    const want = expected.map((e) => (typeof e === 'string' ? `Failed to fetch ${e} analytics:` : e.other)).sort()
    // Counted inside the check, so a line logged while waitFor settles stays unchecked.
    let upTo = checked
    await waitFor(() => {
      const fresh = logged.slice(checked)
      expect([...fresh].sort()).toEqual(want)
      upTo = checked + fresh.length
    })
    checked = upTo
    waited = true
  }
}
