/**
 * A fill-up edit moves its DEF record along with it, and a delete removes it,
 * so the DEF list and its analytics have to refresh after either.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { renderHook } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import React from 'react'
import { useCreateFuelRecord, useDeleteFuelRecord, useUpdateFuelRecord } from '../useFuelRecords'
import api from '../../../services/api'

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
