import { describe, it, expect, vi, afterAll, onTestFailed } from 'vitest'
import { createElement, useEffect } from 'react'
import { render } from '@testing-library/react'
import { silenceSideFetchLogs } from './analyticsSideFetches'

// Wired up for real, so the it.fails tests below go red in their own afterEach.
const sideFetchesFailed = silenceSideFetchLogs()

// Each it.fails case says why it should fail, and its own failure is caught
// before it.fails flips the result. The afterAll compares the two for the
// cases that ran, so -t or a shuffle can't trip it.
const want: Record<string, string> = {}
const got: Record<string, string> = {}
function failsWith(reason: string): void {
  const name = expect.getState().currentTestName ?? ''
  want[name] = reason
  onTestFailed(({ task }) => {
    got[name] = (task.result?.errors ?? []).map((e) => e.message).join('\n')
  })
}

// Logs on its way out, like a page whose unmount lands a late failure.
function LogsOnUnmount(): null {
  useEffect(() => () => console.error('Failed to fetch tire analytics:', new Error('unmounted')), [])
  return null
}

describe('silenceSideFetchLogs', () => {
  afterAll(() => {
    expect(got).toEqual(want)
  })

  it('passes a test whose every line was checked', async () => {
    console.error('Failed to fetch vendor analytics:', new Error('no vendors'))
    await sideFetchesFailed('vendor')
    console.error('Failed to fetch comparison data:', new Error('no comparison'))
    await sideFetchesFailed({ other: 'Failed to fetch comparison data:' })
  })

  it.fails('fails a test that logs a line after its last check', async () => {
    failsWith('console.error swallowed lines after the last check: ["Something else broke:"]')
    console.error('Failed to fetch vendor analytics:', new Error('no vendors'))
    await sideFetchesFailed('vendor')
    console.error('Something else broke:', new Error('boom'))
  })

  it.fails('fails a test that never checks', () => {
    failsWith(
      'never waited for its logs, so nothing checked what console.error swallowed: ["Failed to fetch vendor analytics:"]',
    )
    console.error('Failed to fetch vendor analytics:', new Error('no vendors'))
  })

  it.fails('fails a test that restores the silence partway', async () => {
    failsWith('console.error was restored mid-test, so its lines went unchecked')
    console.error('Failed to fetch vendor analytics:', new Error('no vendors'))
    await sideFetchesFailed('vendor')
    vi.restoreAllMocks()
  })

  it.fails('fails a test that resets the silence partway', async () => {
    failsWith("console.error's silence was reset mid-test, so its lines went unchecked")
    console.error('Failed to fetch vendor analytics:', new Error('no vendors'))
    await sideFetchesFailed('vendor')
    // Just the silence: vi.resetAllMocks() would take setup's matchMedia mock with it.
    vi.mocked(console.error).mockReset()
  })

  it.fails('fails a test that logs after vi.clearAllMocks()', async () => {
    failsWith('console.error swallowed lines after the last check: ["Something else broke:"]')
    console.error('Failed to fetch vendor analytics:', new Error('no vendors'))
    await sideFetchesFailed('vendor')
    vi.clearAllMocks()
    console.error('Something else broke:', new Error('boom'))
  })

  it.fails('fails a test whose page logs on unmount', async () => {
    failsWith('console.error swallowed lines after the last check: ["Failed to fetch tire analytics:"]')
    // No afterEach(cleanup) in this file, so setup's would unmount it after the helper's check.
    render(createElement(LogsOnUnmount))
    await sideFetchesFailed()
  })
})
