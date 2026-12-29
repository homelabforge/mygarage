import { describe, it, expect } from 'vitest'
import { renderHook } from '@testing-library/react'
import { useLatestRequest } from '../useLatestRequest'

/** A promise the test settles by hand, so answers can arrive in any order. */
function deferred<T>(): { promise: Promise<T>; resolve: (value: T) => void } {
  let resolve!: (value: T) => void
  const promise = new Promise<T>((r) => {
    resolve = r
  })
  return { promise, resolve }
}

describe('useLatestRequest', () => {
  it('lets only the newer of two requests land when they answer out of order', async () => {
    const { result } = renderHook(() => useLatestRequest())
    const landed: string[] = []
    const run = async (answer: Promise<string>): Promise<void> => {
      const isLatest = result.current.begin()
      const value = await answer
      if (isLatest()) landed.push(value)
    }
    const older = deferred<string>()
    const newer = deferred<string>()
    const first = run(older.promise)
    const second = run(newer.promise)

    newer.resolve('newer')
    await second
    older.resolve('older')
    await first

    expect(landed).toEqual(['newer'])
  })

  it('stales a request still out once dropAll runs', () => {
    const { result } = renderHook(() => useLatestRequest())
    const isLatest = result.current.begin()
    expect(isLatest()).toBe(true)

    result.current.dropAll()

    expect(isLatest()).toBe(false)
  })

  it('hands back the same handle every render, so it can sit in hook deps', () => {
    const { result, rerender } = renderHook(() => useLatestRequest())
    const first = result.current
    const isLatest = first.begin()

    rerender()

    expect(result.current).toBe(first)
    // The count carries across renders too.
    expect(isLatest()).toBe(true)
  })
})
