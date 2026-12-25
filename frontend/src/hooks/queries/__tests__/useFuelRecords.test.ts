/**
 * A fill-up edit moves its DEF record along with it, and a delete removes it,
 * so the DEF list and its analytics have to refresh after either.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, renderHook, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import React from 'react'
import {
  useCreateFuelRecord,
  useDeleteFuelRecord,
  useTankEthanolSuggestions,
  useUpdateFuelRecord,
} from '../useFuelRecords'
import api from '../../../services/api'
import type { TankEthanolReading } from '../../../types/fuel'

vi.mock('../../../services/api', () => ({
  default: { get: vi.fn(), post: vi.fn(), put: vi.fn(), delete: vi.fn() },
}))

const VIN = '1HGCM82633A004352'

beforeEach(() => {
  vi.clearAllMocks()
  for (const verb of ['post', 'put', 'delete'] as const) {
    vi.mocked(api[verb]).mockResolvedValue({ data: {} } as { data: unknown })
  }
})

function wrapper(): { qc: QueryClient; Wrap: React.FC<{ children: React.ReactNode }> } {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } })
  return {
    qc,
    Wrap: function Wrap({ children }: { children: React.ReactNode }) {
      return React.createElement(QueryClientProvider, { client: qc }, children)
    },
  }
}

// eslint-disable-next-line @typescript-eslint/no-explicit-any
type AnyMutationHook = (vin: string) => { mutateAsync: (arg: any) => Promise<unknown> }

const CASES: [string, AnyMutationHook, unknown][] = [
  ['create', useCreateFuelRecord, { vin: VIN, date: '2026-10-01', odometer_km: 1000 }],
  ['update', useUpdateFuelRecord, { id: 1, date: '2026-10-02' }],
  ['delete', useDeleteFuelRecord, 1],
]

describe('fuel writes refresh the DEF views', () => {
  it.each(CASES)('%s invalidates the DEF list and analytics', async (_name, useHook, arg) => {
    const { Wrap, qc } = wrapper()
    const invalidateSpy = vi.spyOn(qc, 'invalidateQueries')
    const { result } = renderHook(() => useHook(VIN), { wrapper: Wrap })

    await result.current.mutateAsync(arg)

    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['fuelRecords', VIN] })
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['defRecords', VIN] })
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['defAnalytics', VIN] })
  })
})

const SUGGESTIONS_URL = `/vehicles/${VIN}/fuel/tank-ethanol-suggestions`

function reading(ethanol_pct: number): TankEthanolReading {
  return {
    ethanol_pct,
    first_read_at: '2026-03-02T15:20:00',
    minutes_after_fill: null,
    reading_count: 5,
    param_key: '52-EthanolFuel',
    same_day_as_fill: false,
  }
}

describe('the LiveLink chip in the fill-up list (ethanol blend)', () => {
  // Regression guard: the chip's save rides the existing update hook unchanged.
  it("the chip's save PUTs only the figure and re-asks the batch", async () => {
    const { Wrap, qc } = wrapper()
    const batchKey = ['fuelRecords', VIN, 'tankEthanolSuggestions', [7]]
    qc.setQueryData(batchKey, { suggestions: [{ record_id: 7, suggestion: reading(40) }] })
    const { result } = renderHook(() => useUpdateFuelRecord(VIN), { wrapper: Wrap })

    await result.current.mutateAsync({ id: 7, tank_ethanol_pct: 40 })

    expect(api.put).toHaveBeenCalledTimes(1)
    const [url, body] = vi.mocked(api.put).mock.calls[0] as [string, Record<string, unknown>]
    expect(url).toBe(`/vehicles/${VIN}/fuel/7`)
    // Only the figure: an id or any other key in the body would be a second edit.
    expect(Object.keys(body)).toEqual(['tank_ethanol_pct'])
    expect(body.tank_ethanol_pct).toBe(40)
    expect(qc.getQueryState(batchKey)?.isInvalidated).toBe(true)
  })

  it('asks the batch route for the ids, comma-separated, and maps the answer by record', async () => {
    vi.mocked(api.get).mockResolvedValue({
      data: {
        suggestions: [
          { record_id: 3, suggestion: reading(40) },
          { record_id: 9, suggestion: reading(0) },
        ],
      },
    })
    const { Wrap } = wrapper()
    const { result } = renderHook(() => useTankEthanolSuggestions(VIN, [3, 9], true), { wrapper: Wrap })

    await waitFor(() => expect(result.current.size).toBe(2))
    expect(api.get).toHaveBeenCalledTimes(1)
    expect(api.get).toHaveBeenCalledWith(
      SUGGESTIONS_URL,
      expect.objectContaining({ params: { record_ids: '3,9' } }),
    )
    expect(result.current.get(3)?.ethanol_pct).toBe(40)
    // A zero is a reading, not a missing one.
    expect(result.current.get(9)?.ethanol_pct).toBe(0)
    expect(result.current.has(4)).toBe(false)
  })

  it('asks for a page past the route cap in chunks of 50 and merges them under one key', async () => {
    // Every id the request names answers, so a dropped chunk shows as a missing id.
    vi.mocked(api.get).mockImplementation(async (_url, config) => {
      const ids = String((config as { params: { record_ids: string } }).params.record_ids).split(',').map(Number)
      return { data: { suggestions: ids.map((id) => ({ record_id: id, suggestion: reading(id % 100) })) } }
    })
    const ids = Array.from({ length: 51 }, (_, n) => 1000 + n)
    const { Wrap, qc } = wrapper()
    const { result } = renderHook(() => useTankEthanolSuggestions(VIN, ids, true), { wrapper: Wrap })

    await waitFor(() => expect(result.current.size).toBe(51))
    const asked = vi.mocked(api.get).mock.calls.map(
      ([, config]) => (config as { params: { record_ids: string } }).params.record_ids.split(',').map(Number),
    )
    expect(asked.map((chunk) => chunk.length)).toEqual([50, 1])
    expect(asked.flat()).toEqual(ids)
    expect(result.current.get(1000)?.ethanol_pct).toBe(0)
    expect(result.current.get(1050)?.ethanol_pct).toBe(50)
    expect(qc.getQueryCache().findAll({ queryKey: ['fuelRecords', VIN, 'tankEthanolSuggestions'] })).toHaveLength(1)
  })

  it('asks again after any fuel write, since it sits under the fuel records key', async () => {
    vi.mocked(api.get).mockResolvedValue({ data: { suggestions: [{ record_id: 3, suggestion: reading(40) }] } })
    const { Wrap, qc } = wrapper()
    const { result } = renderHook(() => useTankEthanolSuggestions(VIN, [3], true), { wrapper: Wrap })
    await waitFor(() => expect(result.current.size).toBe(1))
    expect(api.get).toHaveBeenCalledTimes(1)

    // What invalidateFuelWrite does after a save, a delete or an import.
    await act(async () => {
      await qc.invalidateQueries({ queryKey: ['fuelRecords', VIN] })
    })
    await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2))
  })

  it.each([
    ['disabled', [3, 9], false],
    ['given no ids', [], true],
  ] as const)('makes no request when %s', async (_case, ids, enabled) => {
    vi.mocked(api.get).mockResolvedValue({ data: { suggestions: [{ record_id: 3, suggestion: reading(40) }] } })
    const { Wrap } = wrapper()
    const { result } = renderHook(() => useTankEthanolSuggestions(VIN, [...ids], enabled), { wrapper: Wrap })

    // Give a request that shouldn't exist the time to land.
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(api.get).not.toHaveBeenCalled()
    expect(result.current.size).toBe(0)
  })

  it.each([
    ['an error', () => Promise.reject(new Error('boom'))],
    ['an answer with no suggestions array', () => Promise.resolve({ data: { suggestions: 'nope' } })],
    ['an answer of something else', () => Promise.resolve({ data: { records: [] } })],
  ] as const)('gives an empty map for %s', async (_case, answer) => {
    vi.mocked(api.get).mockImplementation(answer)
    const { Wrap, qc } = wrapper()
    const { result } = renderHook(() => useTankEthanolSuggestions(VIN, [3], true), { wrapper: Wrap })

    await waitFor(() => expect(api.get).toHaveBeenCalledTimes(1))
    await waitFor(() =>
      expect(qc.getQueryState(['fuelRecords', VIN, 'tankEthanolSuggestions', [3]])?.fetchStatus).toBe('idle'),
    )
    expect(result.current.size).toBe(0)
  })

  it('drops a stale answer when a later ask fails', async () => {
    vi.mocked(api.get).mockResolvedValueOnce({ data: { suggestions: [{ record_id: 3, suggestion: reading(40) }] } })
    const { Wrap, qc } = wrapper()
    const { result } = renderHook(() => useTankEthanolSuggestions(VIN, [3], true), { wrapper: Wrap })
    await waitFor(() => expect(result.current.size).toBe(1))

    // A refetch that fails keeps the old data in the cache; the chip mustn't offer it.
    vi.mocked(api.get).mockRejectedValueOnce(new Error('boom'))
    await qc.refetchQueries({ queryKey: ['fuelRecords', VIN, 'tankEthanolSuggestions'] })
    await waitFor(() => expect(result.current.size).toBe(0))
  })
})
