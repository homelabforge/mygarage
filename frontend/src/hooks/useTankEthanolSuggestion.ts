import { useEffect, useState } from 'react'
import api from '../services/api'
import type { TankEthanolReading, TankEthanolSuggestionResponse } from '../types/fuel'

/** The fill as the save would send it, so the server places the same fill-up. */
export interface TankEthanolSuggestionQuery {
  vin: string
  /** Ask at all (the box shows). */
  enabled: boolean
  fillDate: string | undefined
  /** `YYYY-MM-DDTHH:mm`, or '' for a fill with no time. */
  filledAt: string
  /** Canonical km through the save's own origin, or null for none. */
  odometerKm: number | null
  /** Always sent: left out, the server reads a partial. */
  isFullTank: boolean
  /** Set on an edit only. */
  recordId: number | undefined
}

export interface TankEthanolSuggestion {
  suggestion: TankEthanolReading | null
  dismiss: () => void
}

/** The reading in an answer, or null for none, or for any answer without a figure. */
function readTankSuggestion(data: unknown): TankEthanolReading | null {
  const suggestion = (data as Partial<TankEthanolSuggestionResponse> | null | undefined)?.suggestion
  return typeof suggestion?.ethanol_pct === 'number' ? suggestion : null
}

/**
 * What LiveLink read after this fill-up, for the fuel form. Asked fresh whenever the
 * fill moves, never cached (R21), and nothing is saved until the user takes it.
 */
export function useTankEthanolSuggestion({
  vin,
  enabled,
  fillDate,
  filledAt,
  odometerKm,
  isFullTank,
  recordId,
}: TankEthanolSuggestionQuery): TankEthanolSuggestion {
  const [suggestion, setSuggestion] = useState<TankEthanolReading | null>(null)
  useEffect(() => {
    // Another fill now, so the old answer goes at once.
    setSuggestion(null)
    if (!enabled || !fillDate || !/^\d{4}-\d{2}-\d{2}$/.test(fillDate)) return
    const params: Record<string, string | number | boolean> = { fill_date: fillDate, is_full_tank: isFullTank }
    if (filledAt) params.filled_at = filledAt
    if (odometerKm != null) params.odometer_km = odometerKm
    if (recordId != null) params.record_id = recordId
    const controller = new AbortController()
    api
      .get<TankEthanolSuggestionResponse>(`/vehicles/${vin}/fuel/tank-ethanol-suggestion`, {
        params,
        signal: controller.signal,
      })
      .then((response) => {
        if (!controller.signal.aborted) setSuggestion(readTankSuggestion(response.data))
      })
      .catch(() => {
        // Aborted or refused, so there's nothing to offer.
      })
    return () => controller.abort()
  }, [vin, enabled, fillDate, filledAt, odometerKm, isFullTank, recordId])
  return { suggestion, dismiss: () => setSuggestion(null) }
}
