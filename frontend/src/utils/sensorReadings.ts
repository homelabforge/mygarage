/**
 * Showing a preset sensor's readings: the Live tab's tank card and the
 * settings drawer's compact list share these, so a reading reads the same in
 * both places.
 */

import type { Tone } from '@/components/ui'
import type { LiveSensor, TelemetryLatestValue } from '@/types/livelink'
import { parseAPITimestampMs } from './parseAPITimestamp'
import type { ConvertedTelemetry } from './telemetryUnits'
import { convertTelemetryValue } from './telemetryUnits'
import { formatAtPrecision, type UnitFormat } from './unitFormat'

/** How the server says a reading is shown (the preset declares it). */
export type ReadingFormat = 'value' | 'boolean' | 'count' | 'of_max'

export interface ReadingShownAs {
  format?: ReadingFormat
  max_value?: number | null
}

/** The `t` these helpers take, and the components beside them share. */
export type Translate = (key: string, options?: Record<string, unknown>) => string

/** Which alert line a reading is past, as the server works it out. */
type AlertBand = TelemetryLatestValue['alert_band']

/** `muted` is a level that hasn't been measured since (`levelIsOld`). */
export type TankTone = Extract<Tone, 'accent' | 'warning' | 'danger' | 'muted'>

/** Red past either critical line, amber past any other (a low battery wants
 *  replacing, it is not an emergency). */
const BAND_TONE = {
  critical: 'danger',
  critical_high: 'danger',
  low: 'warning',
  high: 'warning',
} as const satisfies Record<NonNullable<AlertBand>, TankTone>

/**
 * How much newer than the level a rejected read must be before the level
 * counts as old. A sloshing tank throws the odd bad read between good ones,
 * and this keeps it from flickering.
 */
export const STALE_AFTER_MS = 5 * 60 * 1000

/**
 * "Tank 1 sensor heard" under "Tank 1" is "Sensor heard". A name someone
 * changed by hand, which no longer starts with the sensor's name, is shown
 * whole.
 */
export function sensorReadingName(name: string, sensorLabel: string | null | undefined): string {
  const prefix = sensorLabel ? `${sensorLabel} ` : ''
  const rest = prefix && name.startsWith(prefix) ? name.slice(prefix.length) : name
  return rest.charAt(0).toUpperCase() + rest.slice(1)
}

/**
 * One reading as the user reads it.
 *
 * `value` readings go through the unit adapter like every other gauge; the
 * rest are not quantities: a boolean is Yes or No, a count a whole number, a
 * grade "3 of 3".
 */
export function formatSensorReading(
  value: number,
  paramKey: string,
  unit: string | null,
  shownAs: ReadingShownAs,
  unitFormat: UnitFormat,
  t: Translate,
): ConvertedTelemetry {
  switch (shownAs.format) {
    case 'boolean':
      return { text: value >= 0.5 ? t('common:yes') : t('common:no'), unit: '' }
    case 'count':
      return { text: formatAtPrecision(Math.round(value), 0), unit: '' }
    case 'of_max':
      if (shownAs.max_value != null) {
        return {
          text: t('common:ofMax', { value: formatAtPrecision(Math.round(value), 0), max: shownAs.max_value }),
          unit: '',
        }
      }
      break
    default:
      break
  }
  return convertTelemetryValue(value, paramKey, unit, unitFormat)
}

/**
 * The tank's fill colour, from its own alert lines (set per tank in Settings).
 * Past no line it is the user's accent: the tank is just full to its level,
 * which a green "OK" would overstate.
 */
export function tankLevelTone(band: AlertBand): TankTone {
  return band ? BAND_TONE[band] : 'accent'
}

/** A reading's colour beside the tank. */
export function readingTone(band: AlertBand): Extract<Tone, 'danger' | 'warning' | 'default'> {
  return band ? BAND_TONE[band] : 'default'
}

/**
 * Whether the tank's level hasn't been measured since its timestamp: the
 * sensor's rejected-reads count is above 0 and stamped more than
 * `STALE_AFTER_MS` after the level. The count runs since the last good read,
 * so a newer non-zero one means nothing good has come in since.
 *
 * Both times are the server's, so a browser clock that's off can't move it.
 * No level means nothing to call old.
 */
export function levelIsOld(
  level: TelemetryLatestValue | undefined,
  rejected: TelemetryLatestValue | undefined,
): boolean {
  if (!level || !rejected || !(rejected.value > 0)) return false
  const levelAt = parseAPITimestampMs(level.timestamp)
  const rejectedAt = parseAPITimestampMs(rejected.timestamp)
  return levelAt !== null && rejectedAt !== null && rejectedAt - levelAt > STALE_AFTER_MS
}

/** What one tank card shows. */
export interface TankContent {
  /** The level is mapped and not hidden (reported or not), so the tank is drawn. */
  readonly drawsTank: boolean
  /** The readings beside it: reported, not hidden, not the level. */
  readonly rows: ReadonlyArray<{ reading: NonNullable<LiveSensor['readings']>[number]; value: TelemetryLatestValue }>
}

/**
 * Apply the Settings switches to one sensor's card. A hidden reading leaves
 * the list; a hidden level takes the tank graphic with it. A card left with
 * neither is not drawn at all.
 */
export function tankContent(
  sensor: LiveSensor,
  values: ReadonlyMap<string, TelemetryLatestValue>,
): TankContent {
  const shown = (value: TelemetryLatestValue | undefined): boolean => value?.show_on_dashboard !== false
  return {
    drawsTank: sensor.fill_key != null && shown(values.get(sensor.fill_key)),
    rows: (sensor.readings ?? []).flatMap((reading) => {
      const value = values.get(reading.param_key)
      return reading.param_key !== sensor.fill_key && value && shown(value) ? [{ reading, value }] : []
    }),
  }
}
