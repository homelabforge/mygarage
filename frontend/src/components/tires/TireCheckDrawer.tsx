import { useState, type ReactElement } from 'react'
import { useTranslation } from 'react-i18next'
import { Link } from 'react-router-dom'
import { useQueryClient } from '@tanstack/react-query'
import { Gauge } from 'lucide-react'
import { toast } from 'sonner'

import { invalidateTireViews, useLogTireReadings } from '../../hooks/queries/useTires'
import { useUnitFormat } from '../../hooks/useUnitFormat'
import { useRefuseUnreadableNumbers } from '../../hooks/useRefuseUnreadableNumbers'
import type {
  MountedPosition,
  Tire,
  TireListResponse,
  TirePosition,
  TireReadingBatchCreate,
} from '../../types/tire'
import { formatDateForInput } from '../../utils/dateUtils'
import { hoursFromField } from '../../utils/hoursFormat'
import { applyControlledFieldErrors, type FieldUnits } from '../../utils/apiFormErrors'
import { actionErrorMessage } from '../../utils/httpErrorHandler'
import { canonicalFromTreadField } from '../../utils/treadEntry'
import { canonicalFromTypedUnitField, type UnitFieldOrigin } from '../../utils/unitFormat'
import { num } from '../../utils/wireNumber'
import { withUnitSession } from '../../contexts/UnitSession'
import { Button, Drawer, Field, NumberInput, Toggle } from '../ui'
import MountEventFields, { EMPTY_ODOMETER, type OdometerFieldValue } from './MountEventFields'
import TreadField from './TreadField'
import { useTirePositionLabels } from './useTirePositionLabels'
import { useMarkCarry } from '@/hooks/useMarkCarry'

/** A tire on a corner. */
type MountedTire = Tire & { position: MountedPosition }

/**
 * The tires on the vehicle in layout order, then any left on a corner the
 * layout doesn't have, like a car tire still at FL after the vehicle became a
 * motorcycle. The Tires tab lists them in this order too.
 */
export function mountedInLayoutOrder(tires: Tire[], positions: MountedPosition[]): MountedTire[] {
  const rank = (position: TirePosition): number => {
    const index = position == null ? -1 : positions.indexOf(position)
    return index === -1 ? positions.length : index
  }
  return tires
    .filter((tire): tire is MountedTire => tire.position != null && tire.retired_on == null)
    .sort((a, b) => rank(a.position) - rank(b.position))
}

/** Which tire is on which corner: a list that differs here is a different check. */
function mountedSignature(data: TireListResponse): string {
  return mountedInLayoutOrder(data.tires, data.positions)
    .map((tire) => `${tire.id}@${tire.position}`)
    .join(',')
}

/** One tire's figures, as typed. */
interface TireFigures {
  pressure: string
  tread: string
}

const BLANK: TireFigures = { pressure: '', tread: '' }

// Nothing is seeded, so every figure is read from what was typed.
const NO_ORIGIN: UnitFieldOrigin = { canonical: null, display: '' }

// The tire list the check was built from is out of date: a tire left (404), or moved, went to storage or retired (409).
const STALE_STATUSES = [404, 409]

interface TireCheckDrawerProps {
  vin: string
  data: TireListResponse
  open: boolean
  onClose: () => void
}

/**
 * A pressure (and, if asked, a tread depth) for every mounted tire, on one day,
 * saved whole or not at all. A tire left blank is skipped. Remount it (with a
 * `key`) to start over.
 *
 * It keeps the tires it opened with, so a refetch behind it can't drop or move
 * a tire someone is typing for. Save sends what was shown and the server
 * refuses a stale check; only then does it take the newer list.
 */
function TireCheckDrawer({ vin, data, open, onClose }: TireCheckDrawerProps): ReactElement {
  const { t } = useTranslation('vehicles')
  const u = useUnitFormat()
  const { labelFor } = useTirePositionLabels()
  const queryClient = useQueryClient()
  const log = useLogTireReadings(vin)
  const refuseUnreadable = useRefuseUnreadableNumbers()
  const [shown, setShown] = useState(data)
  // Set by a stale refusal: take the next list whose tires sit differently.
  const [resync, setResync] = useState(false)
  if (resync && mountedSignature(data) !== mountedSignature(shown)) {
    setShown(data)
    setResync(false)
  }
  const tires = mountedInLayoutOrder(shown.tires, shown.positions)
  const [date, setDate] = useState(() => formatDateForInput())
  const [odometer, setOdometer] = useState<OdometerFieldValue>(EMPTY_ODOMETER)
  const [hours, setHours] = useState('')
  const [withTread, setWithTread] = useState(false)
  // Keyed by corner, since a figure is read off a corner: after a refresh that
  // finds the tires rotated, it stays with the corner it was read on.
  const [typed, setTyped] = useState<Partial<Record<string, TireFigures>>>({})
  // Turning tread off hides its boxes while their text stays here.
  useMarkCarry((move) =>
    setTyped((prev) => {
      const next = { ...prev }
      for (const [position, figures] of Object.entries(prev)) {
        if (figures !== undefined) next[position] = { pressure: move(figures.pressure), tread: move(figures.tread) }
      }
      return next
    })
  )

  const figuresOf = (tire: MountedTire): TireFigures => typed[tire.position] ?? BLANK
  const setFigure = (tire: MountedTire, name: keyof TireFigures, value: string): void =>
    setTyped((prev) => ({ ...prev, [tire.position]: { ...(prev[tire.position] ?? BLANK), [name]: value } }))

  const pressureLabel = t('tireList.pressureWithUnit', { unit: u.pressure.label })
  const treadLabel = t('tireList.treadWithUnit', { unit: u.tread.label })
  const odometerLabel = t('tireList.odometerWithUnit', { unit: u.distance.label })

  const handleSave = (): void => {
    if (!date) {
      toast.error(t('tireList.eventDateRequired'))
      return
    }
    if (
      refuseUnreadable([
        [odometerLabel, data.tracks_distance && odometer.typed],
        [t('common:engineHours'), data.tracks_hours && hours],
        ...tires.flatMap((tire) => [
          [`${labelFor(tire.position)} · ${pressureLabel}`, figuresOf(tire).pressure] as const,
          [`${labelFor(tire.position)} · ${treadLabel}`, withTread && figuresOf(tire).tread] as const,
        ]),
      ])
    )
      return
    const readings: TireReadingBatchCreate['readings'] = []
    for (const tire of tires) {
      const figures = figuresOf(tire)
      const pressure = canonicalFromTypedUnitField(figures.pressure, NO_ORIGIN, u.pressure)
      // A tread behind the closed toggle isn't sent, even if it was typed before.
      const tread = withTread ? canonicalFromTreadField(figures.tread, NO_ORIGIN, u.tread) : null
      if (pressure === null && tread === null) continue
      readings.push({
        tire_id: tire.id,
        // The corner this check showed it on, so a tire moved since is refused, not misfiled.
        position: tire.position,
        ...(pressure !== null ? { pressure_kpa: pressure } : {}),
        ...(tread !== null ? { tread_depth_mm: tread } : {}),
      })
    }
    if (readings.length === 0) {
      toast.error(t('tireList.treadOrPressureRequired'))
      return
    }
    log.mutate(
      {
        recorded_at: date,
        readings,
        ...(data.tracks_distance
          ? { odometer_km: canonicalFromTypedUnitField(odometer.typed, odometer.origin, u.distance) }
          : {}),
        ...(data.tracks_hours ? { engine_hours: hoursFromField(hours) } : {}),
      },
      {
        onSuccess: () => {
          toast.success(t('tireCheck.logged'))
          onClose()
        },
        onError: (err: unknown) => {
          // A refused figure comes back as `readings.<n>.<field>`: name its corner
          // and say the bound in the unit it was typed in.
          const units: FieldUnits = {}
          const labels: Record<string, string> = {}
          readings.forEach((reading, index) => {
            const corner = labelFor(reading.position)
            units[`readings.${index}.pressure_kpa`] = u.pressure
            labels[`readings.${index}.pressure_kpa`] = `${corner} · ${pressureLabel}`
            units[`readings.${index}.tread_depth_mm`] = u.tread
            labels[`readings.${index}.tread_depth_mm`] = `${corner} · ${treadLabel}`
          })
          const { parsed, attached, unhandled } = applyControlledFieldErrors(err, Object.keys(labels), units)
          // The server's detail names ids and corner codes, so say it plainly and
          // refresh. The drawer stays open with what was typed.
          if (STALE_STATUSES.includes(parsed.status)) {
            toast.error(t('tireCheck.staleTires'))
            setResync(true)
            invalidateTireViews(queryClient, vin)
            return
          }
          for (const problem of attached) toast.error(`${labels[problem.field]}: ${problem.message}`)
          if (attached.length === 0 || unhandled.length > 0) {
            toast.error(actionErrorMessage(parsed, t('tireCheck.logAction')))
          }
        },
      }
    )
  }

  const empty = tires.length === 0

  return (
    <Drawer
      open={open}
      onClose={onClose}
      title={t('tireCheck.title')}
      icon={Gauge}
      width="md"
      closeLabel={t('common:close')}
      footer={
        empty ? (
          <Button variant="ghost" onClick={onClose}>
            {t('common:close')}
          </Button>
        ) : (
          <>
            <Button variant="ghost" onClick={onClose}>
              {t('common:cancel')}
            </Button>
            <Button variant="primary" disabled={log.isPending} onClick={handleSave}>
              {t('common:save')}
            </Button>
          </>
        )
      }
    >
      {empty ? (
        <div className="space-y-3">
          <p className="text-sm text-text-mute">{t('tireCheck.noTires')}</p>
          <Link
            to={`/vehicles/${vin}?tab=tires`}
            onClick={onClose}
            className="text-sm text-(--accent-fg) hover:underline"
          >
            {t('tireCheck.goToTires')}
          </Link>
        </div>
      ) : (
        <div className="space-y-4">
          <MountEventFields
            vin={vin}
            idPrefix="tire-check"
            dateLabel={t('common:date')}
            date={date}
            onDateChange={setDate}
            odometerLabel={odometerLabel}
            odometer={odometer}
            onOdometerChange={setOdometer}
            tracksDistance={data.tracks_distance}
            tracksHours={data.tracks_hours}
            hours={hours}
            onHoursChange={setHours}
          />
          <Toggle
            id="tire-check-with-tread"
            label={t('tireCheck.addTread')}
            checked={withTread}
            onChange={setWithTread}
          />
          <div className="grid gap-3 sm:grid-cols-2">
            {tires.map((tire) => {
              const id = `tire-check-${tire.id}`
              const figures = figuresOf(tire)
              const lastPressure = num(tire.pressure_kpa)
              return (
                <fieldset key={tire.id} className="space-y-2 rounded-card border border-border p-3">
                  <legend className="px-1 text-sm font-semibold">{labelFor(tire.position)}</legend>
                  <Field id={`${id}-pressure`} label={pressureLabel}>
                    {/* The last pressure is a hint, not a value, so a tire left alone stays blank. */}
                    <NumberInput
                      id={`${id}-pressure`}
                      value={figures.pressure}
                      placeholder={lastPressure === null ? undefined : u.pressure.format(lastPressure)}
                      onChange={(e) => setFigure(tire, 'pressure', e.target.value)}
                    />
                  </Field>
                  {withTread && (
                    <TreadField
                      id={`${id}-tread`}
                      label={treadLabel}
                      value={figures.tread}
                      onChange={(next) => setFigure(tire, 'tread', next)}
                      // Nothing was seeded, so there's no origin to drop.
                      onConverted={() => undefined}
                    />
                  )}
                </fieldset>
              )
            })}
          </div>
        </div>
      )}
    </Drawer>
  )
}

// Pins its units for as long as it is open (R4).
export default withUnitSession(TireCheckDrawer)
