import { useState, type ReactElement } from 'react'
import { useTranslation } from 'react-i18next'
import { Disc } from 'lucide-react'
import { toast } from 'sonner'

import { useLogBrakeMeasurements } from '../../hooks/queries/useBrakes'
import { useUnitFormat } from '../../hooks/useUnitFormat'
import { useRefuseUnreadableNumbers } from '../../hooks/useRefuseUnreadableNumbers'
import { AXLE_OF, type BrakeMeasurementCorner, type BrakeOverview, type BrakePosition } from '../../types/brake'
import { formatDateForInput } from '../../utils/dateUtils'
import { hoursFromField } from '../../utils/hoursFormat'
import { getActionErrorMessage } from '../../utils/httpErrorHandler'
import { canonicalFromTypedUnitField } from '../../utils/unitFormat'
import { numberFromField } from '../../utils/decimalInput'
import MountEventFields from '../tires/MountEventFields'
import { movedTexts, useCarriedOdometer, useCarriedText, useMarkCarry } from '@/hooks/useMarkCarry'
import { Button, Drawer, Field, NumberInput } from '../ui'
import { useBrakeText } from './useBrakeText'
import { withUnitSession } from '../../contexts/UnitSession'

/** The figures one corner's fieldset holds, as typed, in mm. */
interface CornerFields {
  inner_pad_mm: string
  outer_pad_mm: string
  rotor_mm: string
  shoe_mm: string
  drum_mm: string
}

const EMPTY_CORNER: CornerFields = {
  inner_pad_mm: '',
  outer_pad_mm: '',
  rotor_mm: '',
  shoe_mm: '',
  drum_mm: '',
}

const DISC_FIELDS = ['inner_pad_mm', 'outer_pad_mm', 'rotor_mm'] as const
const DRUM_FIELDS = ['shoe_mm', 'drum_mm'] as const

interface LogBrakeMeasurementsDrawerProps {
  vin: string
  overview: BrakeOverview
  open: boolean
  onClose: () => void
}

/**
 * One form for every braked corner on the layout, because the wheels usually come off
 * together. A corner left blank is skipped. Remount it (with a `key`) to start
 * the form over.
 */
function LogBrakeMeasurementsDrawer({
  vin,
  overview,
  open,
  onClose,
}: LogBrakeMeasurementsDrawerProps): ReactElement {
  const { t } = useTranslation('vehicles')
  const u = useUnitFormat()
  const text = useBrakeText()
  const log = useLogBrakeMeasurements(vin)
  const refuseUnreadable = useRefuseUnreadableNumbers()
  const typeOf = (position: BrakePosition) =>
    overview.axles.find((axle) => axle.axle === AXLE_OF[position])?.brake_type ?? 'disc'
  /* The layout's braked corners only. An off-layout corner, or one on an axle
     with no brakes, keeps its history but takes no new figures. */
  const positions = overview.corners
    .filter((c) => c.on_layout && c.brake_type !== 'none')
    .map((c) => c.position)
  const [date, setDate] = useState(() => formatDateForInput())
  // A refresh can hide every box here (no braked corner left) while the text stays.
  const [odometer, setOdometer] = useCarriedOdometer()
  const [hours, setHours] = useCarriedText()
  // Only what's been typed; an untouched corner reads as empty.
  const [corners, setCorners] = useState<Partial<Record<BrakePosition, CornerFields>>>({})
  // A refresh that drops a corner hides its boxes, so every corner kept is carried.
  useMarkCarry((move) =>
    setCorners((prev) =>
      Object.fromEntries(
        Object.entries(prev).map(([position, fields]) => [position, fields && movedTexts(fields, move)])
      )
    )
  )
  const cornerOf = (position: BrakePosition): CornerFields => corners[position] ?? EMPTY_CORNER
  // Every axle set to no brakes: say where to change it instead of showing an empty form.
  const braked = positions.length > 0

  const setField = (position: BrakePosition, name: keyof CornerFields, value: string): void =>
    setCorners((prev) => ({ ...prev, [position]: { ...(prev[position] ?? EMPTY_CORNER), [name]: value } }))

  const fieldLabels: Record<keyof CornerFields, string> = {
    inner_pad_mm: t('brakes.innerPad'),
    outer_pad_mm: t('brakes.outerPad'),
    rotor_mm: t('brakes.rotor'),
    shoe_mm: t('brakes.shoe'),
    drum_mm: t('brakes.drumDiameter'),
  }

  const handleSave = (): void => {
    if (!date) {
      toast.error(t('tireList.eventDateRequired'))
      return
    }
    const odometerLabel = t('brakes.odometerWithUnit', { unit: u.distance.label })
    if (
      refuseUnreadable([
        [odometerLabel, overview.tracks_distance && odometer.typed],
        [t('common:engineHours'), overview.tracks_hours && hours],
        ...positions.flatMap((position) =>
          (typeOf(position) === 'drum' ? DRUM_FIELDS : DISC_FIELDS).map(
            (name) => [`${text.labelFor(position)} · ${fieldLabels[name]}`, cornerOf(position)[name]] as const
          )
        ),
      ])
    )
      return
    const measured: BrakeMeasurementCorner[] = []
    for (const position of positions) {
      const names = typeOf(position) === 'drum' ? DRUM_FIELDS : DISC_FIELDS
      const figures: Partial<Record<keyof CornerFields, number>> = {}
      for (const name of names) {
        // A blank figure is left out, so the corner's other figures are kept; 0 stays 0.
        const value = numberFromField(cornerOf(position)[name])
        if (value !== null) figures[name] = value
      }
      if (Object.keys(figures).length > 0) measured.push({ position, ...figures })
    }
    if (measured.length === 0) {
      toast.error(t('brakes.nothingToLog'))
      return
    }
    log.mutate(
      {
        recorded_at: date,
        corners: measured,
        ...(overview.tracks_distance
          ? { odometer_km: canonicalFromTypedUnitField(odometer.typed, odometer.origin, u.distance) }
          : {}),
        ...(overview.tracks_hours ? { engine_hours: hoursFromField(hours) } : {}),
      },
      {
        onSuccess: () => {
          toast.success(t('brakes.logged'))
          onClose()
        },
        onError: (err: unknown) => toast.error(getActionErrorMessage(err, t('brakes.logAction'))),
      }
    )
  }

  return (
    <Drawer
      open={open}
      onClose={onClose}
      title={t('brakes.logTitle')}
      icon={Disc}
      width="md"
      closeLabel={t('common:close')}
      footer={
        <>
          <Button variant="ghost" onClick={onClose}>
            {t('common:cancel')}
          </Button>
          {braked && (
            <Button variant="primary" disabled={log.isPending} onClick={handleSave}>
              {t('common:save')}
            </Button>
          )}
        </>
      }
    >
      {braked ? (
        <div className="space-y-4">
          <MountEventFields
            vin={vin}
            idPrefix="brake-log"
            dateLabel={t('common:date')}
            date={date}
            onDateChange={setDate}
            odometerLabel={t('brakes.odometerWithUnit', { unit: u.distance.label })}
            odometer={odometer}
            onOdometerChange={setOdometer}
            tracksDistance={overview.tracks_distance}
            tracksHours={overview.tracks_hours}
            hours={hours}
            onHoursChange={setHours}
          />
          <div className="grid gap-3 sm:grid-cols-2">
            {positions.map((position) => {
              const type = typeOf(position)
              const names = type === 'drum' ? DRUM_FIELDS : DISC_FIELDS
              return (
                <fieldset key={position} className="space-y-2 rounded-card border border-border p-3">
                  <legend className="px-1 text-sm font-semibold">
                    {text.labelFor(position)} · {text.typeLabel(type)}
                  </legend>
                  {names.map((name) => {
                    const id = `brake-log-${position}-${name}`
                    return (
                      <Field key={name} id={id} label={fieldLabels[name]} unit="mm">
                        <NumberInput
                          id={id}
                          value={cornerOf(position)[name]}
                          onChange={(e) => setField(position, name, e.target.value)}
                        />
                      </Field>
                    )
                  })}
                </fieldset>
              )
            })}
          </div>
          <p className="text-sm text-text-mute">{t('brakes.logHint')}</p>
        </div>
      ) : (
        <p className="text-sm text-text-mute">{t('brakes.noBrakedAxle')}</p>
      )}
    </Drawer>
  )
}

// Pins its units for as long as it is open (R4).
export default withUnitSession(LogBrakeMeasurementsDrawer)
