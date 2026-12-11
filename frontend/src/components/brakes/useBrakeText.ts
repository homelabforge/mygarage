import { useTranslation } from 'react-i18next'

import { getActiveLocale } from '../../constants/i18n'
import { useUnitFormat } from '../../hooks/useUnitFormat'
import { formatDateForDisplay } from '../../utils/dateUtils'
import { formatHours } from '../../utils/hoursFormat'
import { cachedNumberFormat } from '../../utils/numberFormatCache'
import { num } from '../../utils/wireNumber'
import type { BrakeAxleName, BrakeCorner, BrakeOverview, BrakePosition, BrakeType } from '../../types/brake'
import type { Tone } from '../ui'

/**
 * A brake figure in millimetres. Brakes are millimetres only for now (#202):
 * pad gauges and the MIN TH stamped on a rotor read in mm.
 */
export function formatMm(value: number | string): string {
  const locale = getActiveLocale()
  const shown = cachedNumberFormat(`${locale}|mm`, locale, {
    minimumFractionDigits: 1,
    maximumFractionDigits: 2,
  }).format(Number(value))
  return `${shown} mm`
}

interface BrakeText {
  /** "Front Left" and so on, from the tire screen's own corner names. */
  labelFor: (position: BrakePosition) => string
  /** "Disc" / "Drum" / "No brakes". */
  typeLabel: (type: BrakeType) => string
  /** "Front axle" and so on; a trailer's lone axle is just "Axle". */
  axleLabel: (axle: BrakeAxleName) => string
  /** The chip a corner shows, with its tone. */
  chip: (corner: BrakeCorner) => { label: string; tone: Tone }
  /** What the wear estimate line says, for every status. */
  wearSummary: (corner: BrakeCorner, overview: BrakeOverview) => string
  /** "Sep 4, 2026 @ 46,050 mi", or the date alone when no reading came with it. */
  measuredLine: (corner: BrakeCorner, overview: BrakeOverview) => string
}

/**
 * The words the brake screens share.
 *
 * Every key is a literal t() call: validate-i18n-usage only sees literal keys,
 * and a computed one would ship a raw key on a typo.
 */
export function useBrakeText(): BrakeText {
  const { t } = useTranslation('vehicles')
  const u = useUnitFormat()

  const positionLabels: Record<BrakePosition, string> = {
    FL: t('tireList.positions.FL'),
    FR: t('tireList.positions.FR'),
    RL: t('tireList.positions.RL'),
    RR: t('tireList.positions.RR'),
    F: t('tireList.positions.F'),
    R: t('tireList.positions.R'),
    SL: t('tireList.positions.SL'),
    SR: t('tireList.positions.SR'),
    ML: t('tireList.positions.ML'),
    MR: t('tireList.positions.MR'),
  }

  const typeLabels: Record<BrakeType, string> = {
    disc: t('brakes.disc'),
    drum: t('brakes.drum'),
    none: t('brakes.none'),
  }

  const axleLabels: Record<BrakeAxleName, string> = {
    front: t('brakes.frontAxle'),
    middle: t('brakes.middleAxle'),
    rear: t('brakes.rearAxle'),
    single: t('brakes.singleAxle'),
  }

  const usageText = (overview: BrakeOverview, value: number | string): string =>
    overview.usage_axis === 'hours' ? formatHours(value) : u.distance.format(num(value))

  const wearStatusText = (corner: BrakeCorner, overview: BrakeOverview): string => {
    const hours = overview.usage_axis === 'hours'
    switch (corner.wear_status) {
      case 'projected': {
        const date = corner.projected_wear_date ? formatDateForDisplay(corner.projected_wear_date) : null
        /* No distance when the newest measurement has no reading: the date alone. */
        if (corner.projected_usage_remaining == null) return date ?? '—'
        const left = `~${usageText(overview, corner.projected_usage_remaining)}`
        return date ? `${left} · ${date}` : left
      }
      case 'at_or_below_minimum':
        return t('brakes.wear.replaceNow')
      case 'replaced_not_measured':
        return corner.brake_type === 'drum' ? t('brakes.wear.newShoes') : t('brakes.wear.newPads')
      case 'insufficient_measurements':
        return t('brakes.wear.needsSecond')
      case 'no_usage_figures': {
        /* The measurement that needs the reading: the latest, or an older one
           that last read the thinner pad. None: an earlier one with a reading is missing. */
        const on = corner.reading_needed_on
        if (on == null) return hours ? t('brakes.wear.needsEarlierHours') : t('brakes.wear.needsEarlierOdometer')
        /* The latest only when it has none: a second check that day may have one. */
        const latestReading = hours ? corner.measured_hours : corner.measured_odometer_km
        if (on === corner.measured_on && latestReading == null) {
          return hours ? t('brakes.wear.needsHours') : t('brakes.wear.needsOdometer')
        }
        const date = formatDateForDisplay(on)
        return hours ? t('brakes.wear.needsHoursOn', { date }) : t('brakes.wear.needsOdometerOn', { date })
      }
      case 'no_usage_between':
        return hours ? t('brakes.wear.needsLaterHours') : t('brakes.wear.needsLaterOdometer')
      case 'not_decreasing':
        return t('brakes.wear.notDecreasing')
      case 'no_brakes':
        return t('brakes.wear.noBrakes')
      case 'usage_not_tracked':
        return t('brakes.wear.usageNotTracked')
      default:
        return t('brakes.wear.notMeasured')
    }
  }

  return {
    labelFor: (position) => positionLabels[position],
    typeLabel: (type) => typeLabels[type],
    axleLabel: (axle) => axleLabels[axle],
    chip: (corner) => {
      // Nothing on it to measure, so not "Not measured" either.
      if (corner.wear_status === 'no_brakes') return { label: t('brakes.none'), tone: 'muted' }
      switch (corner.condition) {
        case 'replace_now':
          return { label: t('brakes.condition.replaceNow'), tone: 'danger' }
        case 'due_soon':
          return { label: t('brakes.condition.dueSoon'), tone: 'warning' }
        case 'unknown':
          return { label: t('brakes.condition.unknown'), tone: 'muted' }
        default:
          return corner.wear_status === 'insufficient_measurements'
            ? { label: t('brakes.condition.oneMeasurement'), tone: 'info' }
            : { label: t('brakes.condition.ok'), tone: 'success' }
      }
    },
    wearSummary: (corner, overview) => {
      const summary = wearStatusText(corner, overview)
      /* The thinnest pad has no estimate of its own, but the other pad's date
         is what turned the chip: say when. */
      if (corner.wear_status !== 'projected' && corner.worn_by) {
        const date = formatDateForDisplay(corner.worn_by)
        return `${summary} · ${t('brakes.wear.otherPadBy', { date })}`
      }
      return summary
    },
    measuredLine: (corner, overview) => {
      if (!corner.measured_on) return '—'
      const date = formatDateForDisplay(corner.measured_on)
      // A trailer that used to be a car keeps its old odometer, but it means nothing now.
      if (!overview.tracks_distance && !overview.tracks_hours) return date
      const reading =
        overview.usage_axis === 'hours' ? corner.measured_hours : corner.measured_odometer_km
      return reading != null ? `${date} @ ${usageText(overview, reading)}` : date
    },
  }
}
