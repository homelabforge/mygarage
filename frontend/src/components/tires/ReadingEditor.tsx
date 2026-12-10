import { useState, type ReactElement } from 'react'
import { Gauge } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { toast } from 'sonner'

import { useUpdateTireReading } from '../../hooks/queries/useTires'
import { useUnitFormat } from '../../hooks/useUnitFormat'
import { useRefuseUnreadableNumbers } from '../../hooks/useRefuseUnreadableNumbers'
import { useMarkCarry } from '../../hooks/useMarkCarry'
import type { Tire, TirePosition, TireReading } from '../../types/tire'
import { formatDateForDisplay } from '../../utils/dateUtils'
import { toInputText, toReadersNotation } from '../../utils/decimalInput'
import { hoursFromField } from '../../utils/hoursFormat'
import { getActionErrorMessage } from '../../utils/httpErrorHandler'
import { canonicalFromTreadField } from '../../utils/treadEntry'
import { canonicalFromTypedUnitField, seedUnitField, type UnitFieldOrigin } from '../../utils/unitFormat'
import { num } from '../../utils/wireNumber'
import { Button, Drawer, Field, Input, NumberInput } from '../ui'
import MountEventFields from './MountEventFields'
import type { OdometerFieldValue } from '../../utils/odometerField'
import TreadField from './TreadField'
import { withUnitSession } from '../../contexts/UnitSession'

interface ReadingEditorProps {
  vin: string
  tire: Tire
  reading: TireReading
  open: boolean
  onClose: () => void
  labelFor: (position: TirePosition) => string
  /** Whether the vehicle takes an odometer. Defaults to true. */
  tracksDistance?: boolean
  /** Whether the vehicle takes an hour meter. Defaults to false. */
  tracksHours?: boolean
}

interface EditorState {
  recorded_at: string
  odometer_km: OdometerFieldValue
  engine_hours: string
  tread_depth_mm: string
  pressure_kpa: string
  notes: string
  origins: { tread_depth_mm: UnitFieldOrigin; pressure_kpa: UnitFieldOrigin }
}

/**
 * Correct one reading, in a nested drawer over the history (#225).
 *
 * Every rendered field is seeded from the reading and sent back, so clearing
 * one is deliberate; only the vehicle's own axes render, as in Log Reading.
 * Render with `key={reading.id}` so it seeds once per reading.
 */
function ReadingEditor({
  vin,
  tire,
  reading,
  open,
  onClose,
  labelFor,
  tracksDistance = true,
  tracksHours = false,
}: ReadingEditorProps): ReactElement {
  const { t } = useTranslation('vehicles')
  const u = useUnitFormat()
  const update = useUpdateTireReading(vin)
  const refuseUnreadable = useRefuseUnreadableNumbers()
  const labels = {
    odometer: t('tireList.odometerWithUnit', { unit: u.distance.label }),
    tread: t('tireList.treadWithUnit', { unit: u.tread.label }),
    pressure: t('tireList.pressureWithUnit', { unit: u.pressure.label }),
  }

  const [form, setForm] = useState<EditorState>(() => {
    const odometer = seedUnitField(num(reading.odometer_km), u.distance)
    const tread = seedUnitField(num(reading.tread_depth_mm), u.tread)
    const pressure = seedUnitField(num(reading.pressure_kpa), u.pressure)
    return {
      recorded_at: reading.recorded_at,
      odometer_km: { typed: odometer.display, origin: odometer },
      engine_hours: reading.engine_hours != null ? toInputText(Number(reading.engine_hours), 1) : '',
      tread_depth_mm: toReadersNotation(tread.display),
      pressure_kpa: toReadersNotation(pressure.display),
      notes: reading.notes ?? '',
      origins: { tread_depth_mm: tread, pressure_kpa: pressure },
    }
  })
  // A refresh where the vehicle stops tracking distance or hours hides those boxes, not their text.
  useMarkCarry((move) =>
    setForm((prev) => ({
      ...prev,
      odometer_km: { ...prev.odometer_km, typed: move(prev.odometer_km.typed) },
      engine_hours: move(prev.engine_hours),
    }))
  )

  const save = (): void => {
    if (form.recorded_at === '') {
      toast.error(t('tireList.eventDateRequired'))
      return
    }
    if (
      refuseUnreadable([
        [labels.odometer, tracksDistance && form.odometer_km.typed],
        [t('common:engineHours'), tracksHours && form.engine_hours],
        [labels.tread, form.tread_depth_mm],
        [labels.pressure, form.pressure_kpa],
      ])
    )
      return
    const tread = canonicalFromTreadField(form.tread_depth_mm, form.origins.tread_depth_mm, u.tread)
    const pressure = canonicalFromTypedUnitField(form.pressure_kpa, form.origins.pressure_kpa, u.pressure)
    // The server's rule, checked here so the user reads it before a round trip.
    if (tread === null && pressure === null) {
      toast.error(t('tireList.treadOrPressureRequired'))
      return
    }
    update.mutate(
      {
        tireId: tire.id,
        readingId: reading.id,
        recorded_at: form.recorded_at,
        ...(tracksDistance
          ? {
              odometer_km: canonicalFromTypedUnitField(
                form.odometer_km.typed,
                form.odometer_km.origin,
                u.distance
              ),
            }
          : {}),
        ...(tracksHours ? { engine_hours: hoursFromField(form.engine_hours) } : {}),
        tread_depth_mm: tread,
        pressure_kpa: pressure,
        notes: form.notes.trim() || null,
      },
      {
        onSuccess: () => {
          toast.success(t('tireList.readingUpdated'))
          onClose()
        },
        onError: (err: unknown) =>
          toast.error(getActionErrorMessage(err, t('tireList.readingUpdateAction'))),
      }
    )
  }

  return (
    <Drawer
      nested
      open={open}
      onClose={onClose}
      /* The corner the tire had on the reading's date, from the server; null means
         it was in storage that day. No Literal in the schema, same cast as the
         period editor. */
      title={t('tireList.editReadingTitle', {
        position: labelFor((reading.position ?? null) as TirePosition),
        date: formatDateForDisplay(reading.recorded_at),
      })}
      icon={Gauge}
      width="xs"
      closeLabel={t('common:close')}
      footer={
        <>
          <Button variant="ghost" onClick={onClose}>
            {t('common:cancel')}
          </Button>
          <Button variant="primary" disabled={update.isPending} onClick={save}>
            {t('common:save')}
          </Button>
        </>
      }
    >
      <div className="space-y-3">
        <MountEventFields
          vin={vin}
          idPrefix="reading-edit"
          dateLabel={t('common:date')}
          date={form.recorded_at}
          onDateChange={(next) => setForm((prev) => ({ ...prev, recorded_at: next }))}
          odometerLabel={labels.odometer}
          odometer={form.odometer_km}
          onOdometerChange={(next) => setForm((prev) => ({ ...prev, odometer_km: next }))}
          tracksDistance={tracksDistance}
          tracksHours={tracksHours}
          hours={form.engine_hours}
          onHoursChange={(next) => setForm((prev) => ({ ...prev, engine_hours: next }))}
        />
        <TreadField
          id="reading-edit-tread"
          label={labels.tread}
          value={form.tread_depth_mm}
          onChange={(next) => setForm((prev) => ({ ...prev, tread_depth_mm: next }))}
          onConverted={() =>
            setForm((prev) => ({
              ...prev,
              origins: { ...prev.origins, tread_depth_mm: seedUnitField(null, u.tread) },
            }))
          }
        />
        <Field id="reading-edit-pressure" label={labels.pressure}>
          <NumberInput
            id="reading-edit-pressure"
            value={form.pressure_kpa}
            onChange={(e) => setForm((prev) => ({ ...prev, pressure_kpa: e.target.value }))}
          />
        </Field>
        <Field id="reading-edit-notes" label={t('tireList.notes')}>
          <Input
            id="reading-edit-notes"
            value={form.notes}
            onChange={(e) => setForm((prev) => ({ ...prev, notes: e.target.value }))}
          />
        </Field>
      </div>
    </Drawer>
  )
}

// Pins its units for as long as it is open (R4).
export default withUnitSession(ReadingEditor)
