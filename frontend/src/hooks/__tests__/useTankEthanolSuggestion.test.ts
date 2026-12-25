/**
 * The fuel form's LiveLink ask, on its own: what it sends, when it asks, and how
 * a changed fill drops the old answer and the old request.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, renderHook, waitFor } from '@testing-library/react'
import api from '../../services/api'
import type { TankEthanolReading } from '../../types/fuel'
import { useTankEthanolSuggestion, type TankEthanolSuggestionQuery } from '../useTankEthanolSuggestion'

vi.mock('../../services/api', () => ({ default: { get: vi.fn() } }))

const VIN = '1HGCM82633A004352'
const URL = `/vehicles/${VIN}/fuel/tank-ethanol-suggestion`

function reading(ethanol_pct: number): TankEthanolReading {
  return {
    ethanol_pct,
    first_read_at: '2026-03-01T16:13:00',
    minutes_after_fill: 13,
    reading_count: 5,
    param_key: '52-EthanolFuel',
    same_day_as_fill: true,
  }
}

const BASE: TankEthanolSuggestionQuery = {
  vin: VIN,
  enabled: true,
  fillDate: '2026-03-01',
  filledAt: '',
  odometerKm: null,
  isFullTank: true,
  recordId: undefined,
}

type Call = { params: Record<string, unknown>; signal: AbortSignal }
const calls = (): Call[] => vi.mocked(api.get).mock.calls.map(([, config]) => config as Call)

/** A promise the case settles by hand. */
function deferred(): { promise: Promise<{ data: unknown }>; resolve: (data: unknown) => void } {
  let resolve: (data: unknown) => void = () => {}
  const promise = new Promise<{ data: unknown }>((settle) => {
    resolve = (data) => settle({ data })
  })
  return { promise, resolve }
}

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(api.get).mockResolvedValue({ data: { suggestion: null } })
})

describe('useTankEthanolSuggestion', () => {
  it('asks with the date and the full-tank flag, and only the optional params it has', async () => {
    vi.mocked(api.get).mockResolvedValue({ data: { suggestion: reading(42) } })
    const { result } = renderHook(() => useTankEthanolSuggestion(BASE))

    await waitFor(() => expect(result.current.suggestion?.ethanol_pct).toBe(42))
    expect(api.get).toHaveBeenCalledTimes(1)
    expect(vi.mocked(api.get).mock.calls[0][0]).toBe(URL)
    expect(calls()[0].params).toEqual({ fill_date: '2026-03-01', is_full_tank: true })
  })

  it('sends the time, the odometer and the record when it has them, a partial included', async () => {
    renderHook(() =>
      useTankEthanolSuggestion({ ...BASE, filledAt: '2026-03-01T10:00', odometerKm: 72420.5, isFullTank: false, recordId: 5 }),
    )
    await waitFor(() => expect(api.get).toHaveBeenCalledTimes(1))
    expect(calls()[0].params).toEqual({
      fill_date: '2026-03-01',
      filled_at: '2026-03-01T10:00',
      odometer_km: 72420.5,
      is_full_tank: false,
      record_id: 5,
    })
  })

  it('a suggestion of 0 is a reading', async () => {
    vi.mocked(api.get).mockResolvedValue({ data: { suggestion: reading(0) } })
    const { result } = renderHook(() => useTankEthanolSuggestion(BASE))
    await waitFor(() => expect(result.current.suggestion?.ethanol_pct).toBe(0))
  })

  it.each([
    ['disabled', { enabled: false }],
    ['given no date', { fillDate: '' }],
    ['given half a date', { fillDate: '2026-03' }],
  ])('asks nothing when %s', async (_case, change) => {
    const { result } = renderHook(() => useTankEthanolSuggestion({ ...BASE, ...change }))
    await act(async () => {})
    expect(api.get).not.toHaveBeenCalled()
    expect(result.current.suggestion).toBeNull()
  })

  it.each([
    ['a null suggestion', () => Promise.resolve({ data: { suggestion: null } })],
    ['an error', () => Promise.reject(new Error('boom'))],
    ['an answer of something else', () => Promise.resolve({ data: { records: [] } })],
    ['a suggestion with no figure', () => Promise.resolve({ data: { suggestion: { minutes_after_fill: 13 } } })],
  ])('gives null for %s', async (_case, answer) => {
    vi.mocked(api.get).mockImplementation(answer as typeof api.get)
    const { result } = renderHook(() => useTankEthanolSuggestion(BASE))
    await waitFor(() => expect(api.get).toHaveBeenCalledTimes(1))
    await act(async () => {})
    expect(result.current.suggestion).toBeNull()
  })

  it('a new fill drops the old answer at once, aborts the old ask and ignores its late answer', async () => {
    const first = deferred()
    vi.mocked(api.get).mockImplementationOnce(() => first.promise as ReturnType<typeof api.get>)
    const { result, rerender } = renderHook((query: TankEthanolSuggestionQuery) => useTankEthanolSuggestion(query), {
      initialProps: BASE,
    })
    await waitFor(() => expect(api.get).toHaveBeenCalledTimes(1))

    const second = deferred()
    vi.mocked(api.get).mockImplementationOnce(() => second.promise as ReturnType<typeof api.get>)
    rerender({ ...BASE, filledAt: '2026-03-01T11:30' })
    await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2))
    expect(calls()[0].signal.aborted).toBe(true)
    expect(calls()[1].signal.aborted).toBe(false)

    await act(async () => first.resolve({ suggestion: reading(99) }))
    expect(result.current.suggestion).toBeNull()
    await act(async () => second.resolve({ suggestion: reading(40) }))
    expect(result.current.suggestion?.ethanol_pct).toBe(40)

    // Shown, then the fill moves again: gone before any new answer.
    vi.mocked(api.get).mockImplementationOnce(() => deferred().promise as ReturnType<typeof api.get>)
    rerender({ ...BASE, filledAt: '2026-03-01T11:30', isFullTank: false })
    expect(result.current.suggestion).toBeNull()
  })

  it.each([
    ['the date', { fillDate: '2026-03-02' }],
    ['the time', { filledAt: '2026-03-01T11:30' }],
    ['the odometer', { odometerKm: 80467 }],
    ['the full-tank flag', { isFullTank: false }],
    ['the record', { recordId: 6 }],
  ])('asks again when %s changes', async (_case, change) => {
    const { rerender } = renderHook((query: TankEthanolSuggestionQuery) => useTankEthanolSuggestion(query), {
      initialProps: BASE,
    })
    await waitFor(() => expect(api.get).toHaveBeenCalledTimes(1))
    rerender({ ...BASE, ...change })
    await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2))
  })

  it('dismiss puts the answer away', async () => {
    vi.mocked(api.get).mockResolvedValue({ data: { suggestion: reading(42) } })
    const { result } = renderHook(() => useTankEthanolSuggestion(BASE))
    await waitFor(() => expect(result.current.suggestion).not.toBeNull())
    act(() => result.current.dismiss())
    expect(result.current.suggestion).toBeNull()
  })
})
