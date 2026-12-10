import { useTranslation } from 'react-i18next'
import { Car, AlertTriangle, AlertCircle, Bell, Gauge } from 'lucide-react'
import type { Vehicle, VehicleDetailStats } from '../../types/vehicle'
import { NON_MOTORIZED_TYPES } from '../../schemas/vehicle'
import { useUnitFormat } from '../../hooks/useUnitFormat'
import { formatDateForDisplay } from '../../utils/dateUtils'
import { useDateLocale } from '../../hooks/useDateLocale'
import { getUsageTracking } from '../../utils/usageTracking'
import { yearMakeModel } from '../../utils/vehicleLabel'
import { formatNumber } from '../../utils/unitFormat'
import { Chip, Badge, Mono } from '../ui'
import { hasVin, identifierLabel } from '../../utils/vehicleIdentifier'

interface VehicleHeroProps {
  vehicle: Vehicle
  photoUrl: string | null
  fromCache: boolean
  detailStats: VehicleDetailStats | null
}

/**
 * Vehicle Detail hero (P5 Task 3). Full-bleed 300px cover photo (or diagonal-
 * stripe placeholder) + bg-derived scrim + absolute display-only overlays
 * (type chip, odometer reading chip incl. the reading DATE, nickname h1,
 * year/make/model, mono VIN), with an overdue/upcoming Badge top-right. The
 * photo, scrim and badge layers are pointer-events-none; the TEXT layer is NOT,
 * because that also blocks selecting the VIN (issue #179) and nothing beneath it
 * takes a click. Bespoke by design (G4 (a)). Reading is metric-canonical km
 * converted at the boundary (G9). The reading date renders `latest_odometer_km`'s
 * companion `latest_odometer_date` (m2) so every contract field is displayed.
 */
export default function VehicleHero({ vehicle, photoUrl, fromCache, detailStats }: VehicleHeroProps) {
  const { t } = useTranslation('vehicles')
  const u = useUnitFormat()
  const dateLocale = useDateLocale()

  // Null is a stored type the app doesn't know. It still has an odometer.
  const isMotorized =
    vehicle.vehicle_type == null ||
    !(NON_MOTORIZED_TYPES as readonly string[]).includes(vehicle.vehicle_type)

  // Usage reading(s): engine hours for hour-metered vehicles, odometer
  // distance otherwise — derived from `latest_hours` (the maintained
  // aggregate), NOT the retired stale-hours column. Hours carry no
  // companion date (a single current value). A dual-tracking vehicle (both
  // dimensions enabled) shows its PRIMARY dimension as the headline reading
  // plus the other dimension as a secondary chip.
  const usage = detailStats ? getUsageTracking(detailStats) : null
  const primaryIsHours = usage?.primary === 'hours'
  const isDualTracking = !!usage && usage.tracksDistance && usage.tracksHours

  const primaryReading = primaryIsHours
    ? detailStats?.latest_hours != null
      ? t('vehicleStats.hoursValue', { value: formatNumber(Number(detailStats.latest_hours)) })
      : null
    : isMotorized && detailStats?.latest_odometer_km
      ? u.distance.formatPrimary(parseFloat(detailStats.latest_odometer_km))
      : null

  const primaryLabel = primaryIsHours ? t('detail.misc.hours') : t('detail.misc.odometer')

  // Companion reading date (m2) — distance only; a formatted date is DATA, not
  // UI copy (G2), so it needs no i18n key. Rendered only when there's a reading.
  const primaryReadingDate =
    !primaryIsHours && primaryReading && detailStats?.latest_odometer_date
      ? formatDateForDisplay(
          detailStats.latest_odometer_date,
          { year: 'numeric', month: 'short', day: 'numeric' },
          dateLocale,
        )
      : null

  // Secondary reading — the OTHER usage dimension, dual-tracking vehicles only.
  const secondaryReading = isDualTracking
    ? primaryIsHours
      ? isMotorized && detailStats?.latest_odometer_km
        ? u.distance.formatPrimary(parseFloat(detailStats.latest_odometer_km))
        : null
      : detailStats?.latest_hours != null
        ? t('vehicleStats.hoursValue', { value: formatNumber(Number(detailStats.latest_hours)) })
        : null
    : null

  const secondaryLabel = primaryIsHours ? t('detail.misc.odometer') : t('detail.misc.hours')

  const overdue = detailStats?.overdue_count ?? 0
  const dueSoon = detailStats?.due_soon_count ?? 0

  return (
    <div className="relative h-[300px] overflow-hidden rounded-[18px] border border-border">
      {/* Photo or diagonal-stripe placeholder */}
      {photoUrl ? (
        <img
          src={photoUrl}
          alt={vehicle.nickname}
          className="pointer-events-none absolute inset-0 h-full w-full object-cover"
        />
      ) : (
        <div className="pointer-events-none absolute inset-0 flex items-center justify-center [background:repeating-linear-gradient(135deg,var(--color-photo-a)_0_16px,var(--color-photo-b)_16px_32px)]">
          <Car aria-hidden="true" className="h-20 w-20 text-text-mute opacity-40" />
        </div>
      )}

      {/* Scrim — bg-derived, theme-aware, bottom-up */}
      <div className="pointer-events-none absolute inset-0 bg-gradient-to-t from-bg via-bg/55 to-transparent" />

      {/* Overdue / due-soon badge (top-right, display-only); same rule as the
          dashboard card, and the key-facts strip carries the pending total. */}
      {overdue > 0 ? (
        <div className="pointer-events-none absolute right-4 top-4">
          <Badge tone="danger" icon={AlertCircle}>{t('vehicleStats.overdue', { count: overdue })}</Badge>
        </div>
      ) : dueSoon > 0 ? (
        <div className="pointer-events-none absolute right-4 top-4">
          <Badge tone="warning" icon={Bell}>{t('vehicleStats.dueSoon', { count: dueSoon })}</Badge>
        </div>
      ) : null}

      {/* Bottom overlay: type chip + reading chip + name + ymm + VIN.
          ★ NOT `pointer-events-none`, and that is deliberate (issue #179). It
          reads as harmless on a display-only layer, but it also stops the text
          inside receiving a SELECTION, by mouse drag or by long-press, and the
          VIN sits here. It is the value people most often want to copy out of
          this app. Nothing underneath needs the clicks: the photo, the scrim and
          the badge layers are each `pointer-events-none` and the hero root has
          no handler, so passing pointers through this strip bought nothing.
          If a click target is ever added beneath, re-disable pointers on this
          wrapper and put `pointer-events-auto` on the text block rather than
          taking selection away again. */}
      <div className="absolute inset-x-6 bottom-5">
        <div className="mb-2 flex flex-wrap items-center gap-2.5">
          <Chip tone="accent">
            {vehicle.vehicle_type
              ? t(`vehicleTypeLabels.${vehicle.vehicle_type}`, { defaultValue: vehicle.vehicle_type })
              : t('common:unknown')}
          </Chip>
          {primaryReading ? (
            <span className="inline-flex items-center gap-1.5 rounded-chip bg-badge-bg px-2.5 py-1 text-text-dim">
              <Gauge aria-hidden="true" className="h-3.5 w-3.5" />
              <span className="text-[11px] font-medium">{primaryLabel}</span>
              <span className="text-[11px]">·</span>
              <Mono size="sm">{primaryReading}</Mono>
              {primaryReadingDate ? (
                <>
                  <span className="text-[11px]">·</span>
                  <span className="text-[11px]">{primaryReadingDate}</span>
                </>
              ) : null}
            </span>
          ) : null}
          {secondaryReading ? (
            <span className="inline-flex items-center gap-1.5 rounded-chip bg-badge-bg px-2.5 py-1 text-text-dim">
              <Gauge aria-hidden="true" className="h-3.5 w-3.5" />
              <span className="text-[11px] font-medium">{secondaryLabel}</span>
              <span className="text-[11px]">·</span>
              <Mono size="sm">{secondaryReading}</Mono>
            </span>
          ) : null}
          {vehicle.sold_date ? <Badge tone="warning">{t('vehicleCard.sold')}</Badge> : null}
        </div>
        <h1 className="text-[clamp(24px,3.5vw,32px)] font-extrabold tracking-[-.02em] text-text">
          {vehicle.nickname}
        </h1>
        <p className="mt-0.5 text-sm text-text-mute">
          {yearMakeModel(vehicle)}
        </p>
        <Mono size="sm" tone="muted" variant="vin" className="mt-1 block [overflow-wrap:anywhere]">
          {hasVin(vehicle)
            ? vehicle.vin
            : vehicle.identifier
              ? `${identifierLabel(vehicle, t)} ${vehicle.identifier}`
              : null}
        </Mono>
        {fromCache ? (
          <div className="mt-2 flex items-center gap-2 text-xs text-warning">
            <AlertTriangle aria-hidden="true" className="h-4 w-4" />
            <span>{t('detail.offlineCachedData')}</span>
          </div>
        ) : null}
      </div>
    </div>
  )
}
