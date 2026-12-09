import { describe, it, expect, vi, onTestFailed } from 'vitest'
import { silenceSideFetchLogs } from './analyticsSideFetches'

// Wired up for real, so the it.fails tests below go red in their own afterEach.
const sideFetchesFailed = silenceSideFetchLogs()

// Why each of those failed, caught before it.fails flips the result.
const why: Record<string, string> = {}
function noteWhy(name: string): void {
  onTestFailed(({ task }) => {
    why[name] = (task.result?.errors ?? []).map((e) => e.message).join('\n')
  })
}

describe('silenceSideFetchLogs', () => {
  it('passes a test whose every line was checked', async () => {
    console.error('Failed to fetch vendor analytics:', new Error('no vendors'))
    await sideFetchesFailed('vendor')
    console.error('Failed to fetch comparison data:', new Error('no comparison'))
    await sideFetchesFailed({ other: 'Failed to fetch comparison data:' })
  })

  it.fails('fails a test that logs a line after its last check', async () => {
    noteWhy('late')
    console.error('Failed to fetch vendor analytics:', new Error('no vendors'))
    await sideFetchesFailed('vendor')
    console.error('Something else broke:', new Error('boom'))
  })

  it.fails('fails a test that never checks', () => {
    noteWhy('never')
    console.error('Failed to fetch vendor analytics:', new Error('no vendors'))
  })

  it.fails('fails a test that restores the silence partway', async () => {
    noteWhy('restored')
    console.error('Failed to fetch vendor analytics:', new Error('no vendors'))
    await sideFetchesFailed('vendor')
    vi.restoreAllMocks()
  })

  it('failed each of those in its own afterEach, for its own reason', async () => {
    expect(why).toEqual({
      late: 'console.error swallowed lines after the last check: ["Something else broke:"]',
      never:
        'never waited for its logs, so nothing checked what console.error swallowed: ["Failed to fetch vendor analytics:"]',
      restored: 'console.error was restored mid-test, so its lines went unchecked',
    })
    // Logged nothing, and says so, or this one fails too.
    await sideFetchesFailed()
  })
})
