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
import { getActionErrorMessage, parseApiError } from '../../utils/httpErrorHandler'
import { canonicalFromTreadField } from '../../utils/treadEntry'
import { canonicalFromTypedUnitField, type UnitFieldOrigin } from '../../utils/unitFormat'
import { num } from '../../utils/wireNumber'
import { withUnitSession } from '../../contexts/UnitSession'
import { Button, Drawer, Field, NumberInput, Toggle } from '../ui'
import MountEventFields, { EMPTY_ODOMETER, type OdometerFieldValue } from './MountEventFields'
import TreadField from './TreadField'
import { useTirePositionLabels } from './useTirePositionLabels'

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
 */
function TireCheckDrawer({ vin, data, open, onClose }: TireCheckDrawerProps): ReactElement {
  const { t } = useTranslation('vehicles')
  const u = useUnitFormat()
  const { labelFor } = useTirePositionLabels()
  const queryClient = useQueryClient()
  const log = useLogTireReadings(vin)
  const refuseUnreadable = useRefuseUnreadableNumbers()
  const tires = mountedInLayoutOrder(data.tires, data.positions)
  const [date, setDate] = useState(() => formatDateForInput())
  const [odometer, setOdometer] = useState<OdometerFieldValue>(EMPTY_ODOMETER)
  const [hours, setHours] = useState('')
  const [withTread, setWithTread] = useState(false)
  // Keyed by tire id, so a refreshed list keeps what was typed for the tires still on it.
  const [typed, setTyped] = useState<Record<number, TireFigures>>({})

  const figuresOf = (tireId: number): TireFigures => typed[tireId] ?? BLANK
  const setFigure = (tireId: number, name: keyof TireFigures, value: string): void =>
    setTyped((prev) => ({ ...prev, [tireId]: { ...(prev[tireId] ?? BLANK), [name]: value } }))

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
          [`${labelFor(tire.position)} · ${pressureLabel}`, figuresOf(tire.id).pressure] as const,
          [`${labelFor(tire.position)} · ${treadLabel}`, withTread && figuresOf(tire.id).tread] as const,
        ]),
      ])
    )
      return
    const readings: TireReadingBatchCreate['readings'] = []
    for (const tire of tires) {
      const figures = figuresOf(tire.id)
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
          // The server's detail names ids and corner codes, so say it plainly and
          // refresh. The drawer stays open with what was typed.
          if (STALE_STATUSES.includes(parseApiError(err).status)) {
            toast.error(t('tireCheck.staleTires'))
            invalidateTireViews(queryClient, vin)
            return
          }
          toast.error(getActionErrorMessage(err, t('tireCheck.logAction')))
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
              const figures = figuresOf(tire.id)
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
                      onChange={(e) => setFigure(tire.id, 'pressure', e.target.value)}
                    />
                  </Field>
                  {withTread && (
                    <TreadField
                      id={`${id}-tread`}
                      label={treadLabel}
                      value={figures.tread}
                      onChange={(next) => setFigure(tire.id, 'tread', next)}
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
