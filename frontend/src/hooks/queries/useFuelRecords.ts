import { useCallback, useMemo } from 'react'
import { useQuery, useMutation, useQueryClient, type QueryClient } from '@tanstack/react-query'
import api from '@/services/api'
import { invalidateReadingViews } from '@/hooks/useReminders'
import type {
  FuelRecord,
  FuelRecordListResponse,
  FuelRecordCreate,
  FuelRecordUpdate,
  TankEthanolReading,
  TankEthanolSuggestionBatchResponse,
} from '@/types/fuel'

export interface UseFuelRecordsOptions {
  /** Records to skip — backend pagination cursor. Default 0. */
  skip?: number
  /**
   * Page size. Backend caps at 500. Phase 3.8 (issue #69): rc1 hit the
   * server-side default of 100 with no UI indication; the new
   * FuelRecordList exposes prev/next paging on top of this hook.
   */
  limit?: number
}

export function useFuelRecords(
  vin: string,
  includeHauling: boolean,
  options: UseFuelRecordsOptions = {}
) {
  const { skip = 0, limit = 50 } = options
  return useQuery({
    queryKey: ['fuelRecords', vin, includeHauling, skip, limit],
    queryFn: async () => {
      const params = new URLSearchParams({
        include_hauling: String(includeHauling),
        skip: String(skip),
        limit: String(limit),
      })
      const { data } = await api.get<FuelRecordListResponse>(
        `/vehicles/${vin}/fuel?${params.toString()}`
      )
      return data
    },
    enabled: !!vin,
  })
}

/**
 * Refetches the vehicle's fuel list. The rows carry their attachment counts, so
 * anything that adds or removes a fill-up's file calls this once it lands.
 */
export function useRefreshFuelRecords(vin: string): () => void {
  const queryClient = useQueryClient()
  return useCallback(() => {
    void queryClient.invalidateQueries({ queryKey: ['fuelRecords', vin] })
  }, [queryClient, vin])
}

/** A fill-up write can move or drop its DEF record, so the DEF views refresh too. */
function invalidateFuelWrite(queryClient: QueryClient, vin: string): void {
  queryClient.invalidateQueries({ queryKey: ['fuelRecords', vin] })
  queryClient.invalidateQueries({ queryKey: ['defRecords', vin] })
  queryClient.invalidateQueries({ queryKey: ['defAnalytics', vin] })
  invalidateReadingViews(queryClient, vin)
}

/** An update's answer, when it's the row it saved. */
function isSavedRow(saved: unknown, id: number): saved is FuelRecord {
  return typeof saved === 'object' && saved !== null && (saved as { id?: unknown }).id === id
}

/**
 * Puts a saved fill-up into every cached page of the list that holds it, so its row reads
 * what was saved before the refetch lands. With no record back to show, it waits for the
 * fuel views' own reads of the save instead (the write's invalidation already started them).
 */
export function useShowSavedFuelRecord(vin: string): (recordId: number, saved: unknown) => Promise<void> {
  const queryClient = useQueryClient()
  return useCallback(
    async (recordId: number, saved: unknown) => {
      if (isSavedRow(saved, recordId)) {
        queryClient.setQueriesData<FuelRecordListResponse>({ queryKey: ['fuelRecords', vin] }, (old) =>
          Array.isArray(old?.records)
            ? { ...old, records: old.records.map((r) => (r.id === recordId ? { ...r, ...saved } : r)) }
            : old,
        )
        return
      }
      await queryClient.refetchQueries({ queryKey: ['fuelRecords', vin], type: 'active' }, { cancelRefetch: false })
    },
    [queryClient, vin],
  )
}

export function useDeleteFuelRecord(vin: string) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (recordId: number) => {
      await api.delete(`/vehicles/${vin}/fuel/${recordId}`)
    },
    onSuccess: () => {
      invalidateFuelWrite(queryClient, vin)
    },
  })
}

interface ImportCSVResult {
  success_count: number
  skipped_count: number
  error_count: number
  errors: string[]
  warnings?: string[]
}

export function useCreateFuelRecord(vin: string) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (payload: FuelRecordCreate) => {
      const { data } = await api.post<FuelRecord>(`/vehicles/${vin}/fuel`, payload)
      return data
    },
    onSuccess: () => {
      invalidateFuelWrite(queryClient, vin)
    },
  })
}

export function useUpdateFuelRecord(vin: string) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async ({ id, ...payload }: FuelRecordUpdate & { id: number }) => {
      const { data } = await api.put(`/vehicles/${vin}/fuel/${id}`, payload)
      return data
    },
    onSuccess: () => {
      invalidateFuelWrite(queryClient, vin)
    },
  })
}

/** One shared empty answer, so an idle or failed ask hands out the same Map every render. */
const NO_SUGGESTIONS: ReadonlyMap<number, TankEthanolReading> = new Map()

/** Mirrors SUGGESTION_BATCH_MAX in the backend's tank_ethanol_suggestion.py: the batch route 422s past it. */
const SUGGESTION_BATCH_MAX = 50

/**
 * What LiveLink read for each of these fill-ups, keyed by record id, for the
 * list's chips. Never cached: a remount asks the server again, and any fuel
 * write re-asks too, since the key sits under the `fuelRecords` prefix.
 * Nothing is saved from here.
 */
export function useTankEthanolSuggestions(
  vin: string,
  recordIds: number[],
  enabled: boolean,
): ReadonlyMap<number, TankEthanolReading> {
  const { data, isError } = useQuery({
    queryKey: ['fuelRecords', vin, 'tankEthanolSuggestions', recordIds],
    queryFn: async ({ signal }) => {
      // A page can outgrow the route's cap, so ask in chunks, all at once, and merge them.
      const chunks: number[][] = []
      for (let start = 0; start < recordIds.length; start += SUGGESTION_BATCH_MAX) {
        chunks.push(recordIds.slice(start, start + SUGGESTION_BATCH_MAX))
      }
      const answers = await Promise.all(
        chunks.map(async (chunk) => {
          const { data } = await api.get<TankEthanolSuggestionBatchResponse>(
            `/vehicles/${vin}/fuel/tank-ethanol-suggestions`,
            { params: { record_ids: chunk.join(',') }, signal },
          )
          const items: unknown = (data as { suggestions?: unknown } | undefined)?.suggestions
          return Array.isArray(items) ? (items as unknown[]) : []
        }),
      )
      return { suggestions: answers.flat() }
    },
    enabled: enabled && recordIds.length > 0,
    staleTime: 0,
    gcTime: 0,
    retry: false,
  })
  return useMemo(() => {
    // A failed re-ask keeps the old answer in the cache, and that one mustn't be offered.
    const items: unknown = isError ? undefined : (data as { suggestions?: unknown } | undefined)?.suggestions
    if (!Array.isArray(items)) return NO_SUGGESTIONS
    const byRecord = new Map<number, TankEthanolReading>()
    for (const item of items as Partial<TankEthanolSuggestionBatchResponse['suggestions'][number]>[]) {
      if (typeof item?.record_id === 'number' && typeof item.suggestion?.ethanol_pct === 'number') {
        byRecord.set(item.record_id, item.suggestion)
      }
    }
    return byRecord
  }, [data, isError])
}

export function useImportFuelCSV(vin: string) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async ({
      formData,
      format = 'csv',
    }: {
      formData: FormData
      format?: 'csv' | 'fuelio' | 'drivvo' | 'tesla' | 'external'
    }) => {
      const path =
        format === 'csv'
          ? `/import/vehicles/${vin}/fuel/csv`
          : `/import/vehicles/${vin}/fuel/${format}`
      const { data } = await api.post<ImportCSVResult>(path, formData, {
        headers: {
          'Content-Type': 'multipart/form-data',
        },
      })
      return data
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['fuelRecords', vin] })
      invalidateReadingViews(queryClient, vin)
    },
  })
}

export interface FuelReceiptDraft {
  date?: string | null
  odometer_km?: number | null
  liters?: number | null
  kwh?: number | null
  cost?: number | null
  price_per_unit?: number | null
  /** per_kwh on a charge receipt (kWh, no litres), else per_volume. */
  price_basis?: string | null
  fuel_type_used?: string | null
  notes?: string | null
  station_name?: string | null
}

export interface FuelReceiptParseResponse {
  draft: FuelReceiptDraft
  source: string
  /** The file sent would pass the attachment upload's checks. */
  attachable: boolean
}

export function useParseFuelReceipt(vin: string) {
  return useMutation({
    mutationFn: async (formData: FormData) => {
      const { data } = await api.post<FuelReceiptParseResponse>(
        `/vehicles/${vin}/fuel/parse-receipt`,
        formData,
        {
          headers: {
            'Content-Type': 'multipart/form-data',
          },
        },
      )
      return data
    },
  })
}
