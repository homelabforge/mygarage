/**
 * Reminder create/edit form (standalone, for Tracking tab)
 *
 * Mileage input is an interval by default ("miles until due"). When
 * currentMileage is available, the form converts interval → absolute on
 * submit. Users can switch to "From last service" to enter a past odometer
 * reading + interval (due = lastDone + interval), which may already be overdue.
 * On edit, "From now" reverse-computes the remaining interval for display.
 *
 * The engine-hours target mirrors this exactly for parity: interval from now,
 * or last hours + interval. Hours stay dimensionless (no unit conversion).
 * `smart` reminders target the vehicle's PRIMARY usage dimension (mileage or
 * hours, from getUsageTracking), never both at once.
 */

import { useTranslation } from 'react-i18next'
import { useEffect, useState, type SyntheticEvent } from 'react'
import { Save, AlertTriangle } from 'lucide-react'
import FormModalWrapper from './FormModalWrapper'
import { Button, Field, Input, NumberInput, Textarea, Toggle } from './ui'
import { toast } from 'sonner'
import { useCreateReminder, useUpdateReminder } from '../hooks/useReminders'
import RecurrenceFields from './RecurrenceFields'
import MaintenanceTypeSelect from './MaintenanceTypeSelect'
import type { RecurrenceDraft, Reminder, ReminderType } from '../types/reminder'
import type { Vehicle } from '../types/vehicle'
import { useUnitFormat } from '../hooks/useUnitFormat'
import { canonicalFromUnitField, seedUnitField, unitFieldUnchanged, type UnitFieldOrigin } from '../utils/unitFormat'
import { readNumber } from '../utils/decimalSafe'
import { parseOptionalDecimal } from '../utils/decimalInput'
import { useNumberText } from './ui/useNumberText'
import { getUsageTracking } from '../utils/usageTracking'
import api from '../services/api'
import { actionErrorMessage } from '../utils/httpErrorHandler'
import { applyControlledFieldErrors, pastBaseline, type DisplayUnit } from '../utils/apiFormErrors'
import { getActiveLocale } from '@/constants/i18n'
import { withUnitSession } from '../contexts/UnitSession'

type BaselineMode = 'from_now' | 'from_last'

interface ReminderFormProps {
  vin: string
  reminder?: Reminder
  currentMileage?: number | null
  currentHours?: number | null
  onClose: () => void
  onSuccess: () => void
}

/**
 * All reminder-type definitions, keyed by value. `labelKey`/`descriptionKey`
 * are resolved through t() at render time — never store the English here.
 * The component filters/orders these per-vehicle via getUsageTracking (Task
 * 15) — hours-only vehicles never offer mileage/both, distance-only vehicles
 * never offer hours.
 */
export const REMINDER_TYPE_DEFS: Record<ReminderType, { labelKey: string; descriptionKey: string }> = {
  date: { labelKey: 'reminderForm.typeDate', descriptionKey: 'reminderForm.typeDateDescription' },
  mileage: { labelKey: 'reminderForm.typeMileage', descriptionKey: 'reminderForm.typeMileageDescription' },
  hours: { labelKey: 'reminderForm.typeHours', descriptionKey: 'reminderForm.typeHoursDescription' },
  both: { labelKey: 'reminderForm.typeBoth', descriptionKey: 'reminderForm.typeBothDescription' },
  smart: { labelKey: 'reminderForm.typeSmart', descriptionKey: 'reminderForm.typeSmartDescription' },
}

// The reminder types that carry a due date (the backend's rule too).
const DATED_TYPES = new Set<string>(['date', 'both', 'smart'])

// Engine hours aren't converted; the field reads to the tenth the server keeps.
const ENGINE_HOURS: DisplayUnit = {
  label: 'hr', // i18n-exempt: the unit symbol every hours field shows
  precision: 1,
  toDisplay: (hours) => hours ?? null,
}

function ReminderForm({ vin, reminder, currentMileage, currentHours, onClose, onSuccess }: ReminderFormProps) {
  const { t } = useTranslation('forms')
  const isEdit = !!reminder
  const createMutation = useCreateReminder(vin)
  const updateMutation = useUpdateReminder(vin)
  const hasMileage = currentMileage != null && currentMileage > 0
  const hasHours = currentHours != null && currentHours > 0
  const u = useUnitFormat()
  // currentMileage is in canonical km, shown in `units.distance`. It used to be
  // converted on `useUnitPreference().system`, which spec D8 collapses from
  // VOLUME, so a `{volume: 'L', distance: 'mi'}` account read its odometer in
  // kilometres beside a `mi` label and every target below was computed from it.
  const currentDisplay = u.distance.toDisplay(currentMileage)

  // Task 15 — which usage dimension(s) this vehicle tracks, driving the
  // reminder-type options + due_hours field visibility below. Defaults mirror
  // getUsageTracking's own distance-primary default so the form doesn't
  // flash the wrong options before the vehicle fetch resolves. Independent
  // `/vehicles/{vin}` fetch, mirroring FuelRecordForm/ServiceVisitForm (Tasks
  // 13/14) rather than threading a new prop through ReminderList.
  const [vehicleUsageUnit, setVehicleUsageUnit] = useState<string>('distance')
  const [vehicleSecondaryUsageEnabled, setVehicleSecondaryUsageEnabled] = useState<boolean>(false)
  useEffect(() => {
    const fetchVehicleUsage = async () => {
      try {
        const response = await api.get(`/vehicles/${vin}`)
        const vehicleData: Vehicle = response.data
        setVehicleUsageUnit(vehicleData.usage_unit || 'distance')
        setVehicleSecondaryUsageEnabled(!!vehicleData.secondary_usage_enabled)
      } catch {
        // Silent fail - non-critical for field visibility
      }
    }
    fetchVehicleUsage()
  }, [vin])
  const { tracksDistance, tracksHours, primary } = getUsageTracking({
    usage_unit: vehicleUsageUnit,
    secondary_usage_enabled: vehicleSecondaryUsageEnabled,
  })

  // Type options filtered by which dimension(s) this vehicle tracks: hours-only
  // never offers mileage/both (backend rejects those combos for an hours-only
  // vehicle anyway), distance-only never offers hours, dual offers everything.
  const reminderTypeOrder: ReminderType[] = tracksDistance && tracksHours
    ? ['date', 'mileage', 'hours', 'both', 'smart']
    : tracksHours
      ? ['date', 'hours', 'smart']
      : ['date', 'mileage', 'both', 'smart']
  const reminderTypeOptions = reminderTypeOrder.map((value) => ({ value, ...REMINDER_TYPE_DEFS[value] }))

  const [error, setError] = useState<string | null>(null)
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({})
  const [submitting, setSubmitting] = useState(false)
  const [title, setTitle] = useState(reminder?.title ?? '')
  const [reminderType, setReminderType] = useState<ReminderType>(
    (reminder?.reminder_type as ReminderType) ?? 'date'
  )
  const [dueDate, setDueDate] = useState(reminder?.due_date ?? '')
  const [mileageMode, setMileageMode] = useState<BaselineMode>('from_now')
  const [hoursMode, setHoursMode] = useState<BaselineMode>('from_now')
  const [lastDoneMileageText, setLastDoneMileageText] = useState('')
  const [lastDoneHoursText, setLastDoneHoursText] = useState('')

  // For edits: reverse-compute the remaining interval from the absolute
  // canonical km target. Kept in CANONICAL km, because it is what the origin
  // below has to hand back: the display is rounded to the distance unit's
  // precision, and 80468 km shows as 50001 mi, which converts back to
  // 80468.6 km. Reopening a reminder and saving it untouched would move the
  // target by that difference every time.
  const initialRemainingKm = (() => {
    const dueKmNum = readNumber(reminder?.due_mileage_km)
    if (dueKmNum == null) return null
    return currentMileage != null ? Math.max(0, dueKmNum - currentMileage) : dueKmNum
  })()
  const [mileageIntervalOrigin] = useState<UnitFieldOrigin>(() =>
    seedUnitField(initialRemainingKm, u.distance),
  )
  const [mileageIntervalText, setMileageIntervalText] = useState(mileageIntervalOrigin.display)

  // Task 15 (revised) — hours input is always an interval ("engine-hours
  // until due"), mirroring the mileage field above exactly. On edit, reverse-
  // compute the remaining interval (in hours — dimensionless, no unit
  // conversion) from the absolute due_hours target.
  const initialHoursInterval = (() => {
    const dh = reminder?.due_hours
    if (dh == null) return undefined
    const dhNum = typeof dh === 'string' ? parseFloat(dh) : dh
    if (isNaN(dhNum)) return undefined
    const remainingHours = currentHours != null ? Math.max(0, dhNum - currentHours) : dhNum
    return Math.round(remainingHours * 10) / 10
  })()
  const hoursIntervalBox = useNumberText(initialHoursInterval)

  const mileageInterval = (() => {
    const n = parseOptionalDecimal(mileageIntervalText)
    return n == null ? undefined : Math.round(n)
  })()
  const hoursInterval = hoursIntervalBox.value()
  const lastDoneMileage = (() => {
    const n = parseOptionalDecimal(lastDoneMileageText)
    return n == null ? undefined : Math.round(n)
  })()
  const lastDoneHours = parseOptionalDecimal(lastDoneHoursText)

  const [notes, setNotes] = useState(reminder?.notes ?? '')

  // v3.5.0 — a recurring reminder is a maintenance RULE: intervals, a type,
  // and an anchor the backend derives the thresholds from. The rule's
  // pending reminder always counts from the last service, so the absolute
  // due fields below are never sent for it.
  const [recurring, setRecurring] = useState<boolean>(!!(reminder?.rule && reminder.rule.is_active))
  const [recurrence, setRecurrence] = useState<RecurrenceDraft>(() => ({
    interval_km: readNumber(reminder?.rule?.interval_km),
    interval_months: reminder?.rule?.interval_months ?? undefined,
    interval_days: reminder?.rule?.interval_days ?? undefined,
    interval_hours: readNumber(reminder?.rule?.interval_hours),
  }))
  const [maintenanceType, setMaintenanceType] = useState<string | undefined>(
    reminder?.maintenance_type ?? undefined,
  )
  const [lastDoneDate, setLastDoneDate] = useState('')

  const mileageFromLast = hasMileage && mileageMode === 'from_last'
  const hoursFromLast = hasHours && hoursMode === 'from_last'

  // Compute target for display in user's units
  const absoluteTarget = (() => {
    if (!mileageInterval) return undefined
    if (mileageFromLast && lastDoneMileage != null) {
      return lastDoneMileage + mileageInterval
    }
    if (hasMileage && currentDisplay != null && !mileageFromLast) {
      return currentDisplay + mileageInterval
    }
    return mileageInterval
  })()

  // Hours target for display — dimensionless, so no display-unit conversion
  // (unlike absoluteTarget above), mirroring the same baseline+interval math.
  const absoluteHoursTarget = (() => {
    if (hoursInterval == null) return undefined
    if (hoursFromLast && lastDoneHours != null) {
      return lastDoneHours + hoursInterval
    }
    if (hasHours && currentHours != null && !hoursFromLast) {
      return currentHours + hoursInterval
    }
    return hoursInterval
  })()

  const mileageTargetOverdue =
    mileageFromLast &&
    absoluteTarget != null &&
    currentDisplay != null &&
    absoluteTarget <= currentDisplay

  const hoursTargetOverdue =
    hoursFromLast &&
    absoluteHoursTarget != null &&
    currentHours != null &&
    absoluteHoursTarget <= currentHours

  // Task 15 — smart reminders target the vehicle's PRIMARY dimension (keeps
  // the backend's exactly-one-of{mileage,hours} rule trivially satisfied: we
  // never populate both). A dual vehicle defaults to distance-primary unless
  // usage_unit === 'hours'.
  const smartUsesHours = reminderType === 'smart' && primary === 'hours'
  const needsMileageField = reminderType === 'mileage' || reminderType === 'both' ||
    (reminderType === 'smart' && !smartUsesHours)
  const needsHoursField = reminderType === 'hours' || smartUsesHours

  const modeButtonClass = (active: boolean) =>
    `flex-1 text-center px-3 py-2 rounded-lg border text-sm font-medium transition-colors ${
      active
        ? 'border-(--accent-line) bg-(--accent-soft) text-(--accent-fg)'
        : 'border-border bg-surface-2 text-text hover:border-(--accent-line)'
    }`

  const handleSubmit = async (e: SyntheticEvent<HTMLFormElement>) => {
    e.preventDefault()
    setError(null)
    setFieldErrors({})

    if (!title.trim()) {
      setError(t('reminder.titleRequired'))
      return
    }

    if (recurring) {
      const hasInterval =
        recurrence.interval_km != null ||
        recurrence.interval_months != null ||
        recurrence.interval_days != null ||
        recurrence.interval_hours != null
      if (!hasInterval) {
        setError(t('reminder.recurrenceRequired'))
        return
      }
      if (recurrence.interval_km != null && recurrence.interval_hours != null) {
        setError(t('reminder.recurrenceDistanceOrHours'))
        return
      }
      // "From last service" on a new rule: whatever the owner entered (a date
      // alone is enough) is the anchor. It never depends on the vehicle
      // already having readings.
      const fromLast = !isEdit && mileageMode === 'from_last'
      if (fromLast && !lastDoneDate && lastDoneMileage == null && lastDoneHours == null) {
        setError(t('reminder.lastDoneRequired'))
        return
      }
      if (fromLast && lastDoneMileage != null && currentDisplay != null && lastDoneMileage > currentDisplay) {
        setError(t('reminder.lastDoneExceedsCurrentMileage'))
        return
      }
      const lastKm = fromLast && lastDoneMileage != null ? u.distance.toCanonical(lastDoneMileage) : null
      setSubmitting(true)
      try {
        if (isEdit && reminder) {
          await updateMutation.mutateAsync({
            id: reminder.id,
            title,
            // Null, not undefined: the update skips keys that aren't sent, so
            // cleared notes stayed.
            notes: notes || null,
            maintenance_type: maintenanceType ?? null,
            recurrence,
          })
          toast.success(t('reminder.updated'))
        } else {
          await createMutation.mutateAsync({
            title,
            notes: notes || undefined,
            maintenance_type: maintenanceType,
            recurrence,
            anchor: fromLast
              ? {
                  date: lastDoneDate || undefined,
                  odometer_km: lastKm ?? undefined,
                  hours: lastDoneHours,
                }
              : undefined,
          })
          toast.success(t('reminder.created'))
        }
        onSuccess()
      } catch (err) {
        const { parsed, attached, unhandled, errorsByField } = applyControlledFieldErrors(err, ['title', 'notes'])
        if (attached.length > 0) setFieldErrors(errorsByField)
        if (attached.length === 0 || unhandled.length > 0) {
          setError(actionErrorMessage(parsed, t('reminder.saveAction')))
        }
      } finally {
        setSubmitting(false)
      }
      return
    }

    if (DATED_TYPES.has(reminderType) && !dueDate) {
      setError(t('reminder.dueDateRequired'))
      return
    }

    // An edit that leaves a stored target's field exactly as it opened keeps
    // that target. The field shows the REMAINING interval clamped at zero, so
    // an overdue reminder opens at 0 and would otherwise be refused (and a
    // re-save would move its target to the current reading).
    const mileageUntouched =
      isEdit &&
      readNumber(reminder?.due_mileage_km) != null &&
      mileageMode === 'from_now' &&
      unitFieldUnchanged(mileageIntervalText, mileageIntervalOrigin)
    const hoursUntouched =
      isEdit &&
      readNumber(reminder?.due_hours) != null &&
      hoursMode === 'from_now' &&
      // Compared as a number, so the seed shown the comma way still counts.
      hoursInterval === initialHoursInterval

    if (needsMileageField && !mileageInterval && !mileageUntouched) {
      setError(t('reminder.distanceRequired'))
      return
    }

    if (needsMileageField && mileageFromLast) {
      if (lastDoneMileage == null || lastDoneMileage <= 0) {
        setError(t('reminder.lastDoneMileageRequired'))
        return
      }
      if (currentDisplay != null && lastDoneMileage > currentDisplay) {
        setError(t('reminder.lastDoneExceedsCurrentMileage'))
        return
      }
    }

    if (needsHoursField && !hoursInterval && !hoursUntouched) {
      setError(t('reminder.hoursRequired'))
      return
    }

    if (needsHoursField && hoursFromLast) {
      if (lastDoneHours == null || lastDoneHours <= 0) {
        setError(t('reminder.lastDoneHoursRequired'))
        return
      }
      if (currentHours != null && lastDoneHours > currentHours) {
        setError(t('reminder.lastDoneExceedsCurrentHours'))
        return
      }
    }

    // Convert user-entered values (in `units.distance`) to canonical km, then
    // add the baseline for the absolute target. Never sent for an hours-only or
    // smart-hours reminder — the backend rejects both metrics at once.
    // The ROUNDED display value is what goes back through the origin, because
    // it is what the field shows and what the target hint quotes; an untouched
    // field matches its origin exactly and returns the stored canonical.
    const intervalKm = canonicalFromUnitField(
      mileageInterval,
      mileageIntervalOrigin,
      u.distance,
    )
    let due_mileage_km: number | undefined
    // What the interval field counts from, so a server bound on the target
    // can be said as an interval too.
    let mileageBaselineKm = 0
    if (needsMileageField && mileageUntouched) {
      due_mileage_km = readNumber(reminder?.due_mileage_km) ?? undefined
      mileageBaselineKm = currentMileage ?? 0
    } else if (needsMileageField) {
      if (mileageFromLast && lastDoneMileage != null && intervalKm != null) {
        // The baseline is typed, never seeded, so there is no origin to
        // preserve and the plain adapter is the whole conversion.
        const lastKm = u.distance.toCanonical(lastDoneMileage)
        due_mileage_km = lastKm != null ? lastKm + intervalKm : undefined
        mileageBaselineKm = lastKm ?? 0
      } else if (hasMileage && intervalKm != null && !mileageFromLast) {
        due_mileage_km = currentMileage! + intervalKm
        mileageBaselineKm = currentMileage!
      } else {
        due_mileage_km = intervalKm ?? undefined
      }
    }

    // due_hours mirrors due_mileage_km's baseline + interval conversion.
    let due_hours: number | undefined
    let hoursBaseline = 0
    if (needsHoursField && hoursUntouched) {
      due_hours = readNumber(reminder?.due_hours) ?? undefined
      hoursBaseline = currentHours ?? 0
    } else if (needsHoursField) {
      if (hoursFromLast && lastDoneHours != null && hoursInterval != null) {
        due_hours = lastDoneHours + hoursInterval
        hoursBaseline = lastDoneHours
      } else if (hasHours && hoursInterval != null && !hoursFromLast) {
        due_hours = currentHours! + hoursInterval
        hoursBaseline = currentHours!
      } else {
        due_hours = hoursInterval ?? undefined
      }
    }

    // A negative interval is fine (a mark already passed) as long as the
    // target it lands on is above zero, which is all the server asks.
    if (needsMileageField && !mileageUntouched && due_mileage_km != null && due_mileage_km <= 0) {
      setError(t('reminder.distanceTargetNotPositive'))
      return
    }
    // The server keeps a tenth of an hour, so 0.04 h counts as zero there too.
    if (needsHoursField && !hoursUntouched && due_hours != null && Math.round(due_hours * 10) <= 0) {
      setError(t('reminder.hoursTargetNotPositive'))
      return
    }

    setSubmitting(true)
    try {
      if (isEdit && reminder) {
        await updateMutation.mutateAsync({
          id: reminder.id,
          title,
          reminder_type: reminderType,
          // Null for a target the chosen type doesn't use, and for cleared
          // notes: the update skips keys that aren't sent, so a date-only
          // reminder kept its old mileage, a mileage-only one kept its old
          // (hidden) date and went overdue on it, and a smart one switched
          // from mileage to hours kept both and got a 422. Safe here: an
          // active rule is stopped by this same save (recurrence: null below).
          due_date: DATED_TYPES.has(reminderType) ? dueDate || null : null,
          due_mileage_km: due_mileage_km ?? null,
          due_hours: due_hours ?? null,
          notes: notes || null,
          // Repeat switched off on a rule-backed reminder: the rule stops and
          // the one-off values shown in the form (edited or not) are saved.
          ...(reminder.rule?.is_active ? { recurrence: null } : {}),
        })
        toast.success(t('reminder.updated'))
      } else {
        await createMutation.mutateAsync({
          title,
          reminder_type: reminderType,
          due_date: dueDate || undefined,
          due_mileage_km,
          due_hours,
          notes: notes || undefined,
        })
        toast.success(t('reminder.created'))
      }
      onSuccess()
    } catch (err) {
      // Render targets: title, due_date, due_mileage_km, due_hours, notes.
      // `reminder_type` has no Field wrapper (it's a button group), so a
      // problem addressed to it must fall through to the banner below.
      const { parsed, attached, unhandled, errorsByField } = applyControlledFieldErrors(err, [
        'title',
        'due_date',
        'due_mileage_km',
        'due_hours',
        'notes',
      ], {
        due_mileage_km: pastBaseline(u.distance, mileageBaselineKm),
        due_hours: pastBaseline(ENGINE_HOURS, hoursBaseline),
      })
      if (attached.length > 0) {
        setFieldErrors(errorsByField)
      }
      if (attached.length === 0 || unhandled.length > 0) {
        setError(actionErrorMessage(parsed, t('reminder.saveAction')))
      }
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <FormModalWrapper
      title={isEdit ? t('reminder.editTitle') : t('reminder.createTitle')}
      onClose={onClose}
      width="sm"
      footer={
        <>
          <Button variant="secondary" onClick={onClose} disabled={submitting}>
            {t('common:cancel')}
          </Button>
          <Button type="submit" form="reminder-form" icon={Save} loading={submitting} disabled={submitting}>
            {submitting ? t('common:saving') : isEdit ? t('common:update') : t('common:create')}
          </Button>
        </>
      }
    >
      <form id="reminder-form" onSubmit={handleSubmit} className="space-y-4">
        {error && (
          <div className="bg-danger/10 border border-danger rounded-lg p-3 flex items-center gap-2">
            <AlertTriangle aria-hidden="true" className="w-5 h-5 text-danger" />
            <p className="text-sm text-danger">{error}</p>
          </div>
        )}

        <Field id="reminder-title" label={t('common:title')} required error={fieldErrors.title}>
          <Input
            id="reminder-title"
            type="text"
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            placeholder={t('reminder.titlePlaceholder')}
            maxLength={200}
            disabled={submitting}
          />
        </Field>

        <Toggle
          id="reminder-recurring"
          label={t('reminder.repeat')}
          checked={recurring}
          onChange={setRecurring}
          disabled={submitting}
        />

        {recurring && (
          <div className="space-y-3">
            <p className="text-xs text-text-mute">{t('reminder.repeatHelp')}</p>
            <Field id="reminder-maintenance-type" label={t('reminder.maintenanceType')} hint={t('reminder.maintenanceTypeHint')}>
              <MaintenanceTypeSelect
                id="reminder-maintenance-type"
                value={maintenanceType}
                onChange={setMaintenanceType}
                disabled={submitting}
              />
            </Field>
            <RecurrenceFields
              idPrefix="reminder"
              value={recurrence}
              onChange={setRecurrence}
              tracksDistance={tracksDistance}
              tracksHours={tracksHours}
              disabled={submitting}
            />
            {!isEdit && (
              <div className="space-y-3">
                <span id="reminder-recurring-baseline-label" className="block text-sm font-medium text-text">
                  {t('reminder.lastDoneBaseline')}
                </span>
                <div role="group" aria-labelledby="reminder-recurring-baseline-label" className="flex gap-2">
                  <button
                    type="button"
                    disabled={submitting}
                    aria-pressed={mileageMode === 'from_now'}
                    className={modeButtonClass(mileageMode === 'from_now')}
                    onClick={() => { setMileageMode('from_now'); setHoursMode('from_now') }}
                  >
                    {t('reminderForm.modeFromNow')}
                  </button>
                  <button
                    type="button"
                    disabled={submitting}
                    aria-pressed={mileageMode === 'from_last'}
                    className={modeButtonClass(mileageMode === 'from_last')}
                    onClick={() => { setMileageMode('from_last'); setHoursMode('from_last') }}
                  >
                    {t('reminderForm.modeFromLast')}
                  </button>
                </div>
                {mileageMode === 'from_last' && (
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                    <Field id="reminder-last-done-date" label={t('reminder.lastDoneDate')}>
                      <Input
                        id="reminder-last-done-date"
                        type="date"
                        value={lastDoneDate}
                        onChange={(e) => setLastDoneDate(e.target.value)}
                        disabled={submitting}
                      />
                    </Field>
                    {tracksDistance && (
                      <Field id="reminder-last-done-mileage" label={t('reminder.lastDoneMileage')} unit={u.distance.label}>
                        <NumberInput
                          id="reminder-last-done-mileage"
                          value={lastDoneMileageText}
                          onChange={(e) => setLastDoneMileageText(e.target.value)}
                          placeholder={t('reminderForm.mileageExamplePlaceholder')}
                          disabled={submitting}
                        />
                      </Field>
                    )}
                    {tracksHours && (
                      <Field id="reminder-last-done-hours" label={t('reminder.lastDoneHours')} unit="hr">
                        <NumberInput
                          id="reminder-last-done-hours"
                          value={lastDoneHoursText}
                          onChange={(e) => setLastDoneHoursText(e.target.value)}
                          placeholder={t('reminderForm.lastDoneHoursPlaceholder')}
                          disabled={submitting}
                        />
                      </Field>
                    )}
                  </div>
                )}
              </div>
            )}
          </div>
        )}

        {!recurring && (<>
        <div>
          <span
            id="reminder-type-label"
            className="block text-sm font-medium text-text mb-1"
          >
            {t('reminder.reminderType')}
          </span>
          <div
            role="group"
            aria-labelledby="reminder-type-label"
            className="grid grid-cols-2 gap-2"
          >
            {reminderTypeOptions.map((type) => (
              <button
                key={type.value}
                type="button"
                onClick={() => setReminderType(type.value)}
                disabled={submitting}
                aria-pressed={reminderType === type.value}
                className={`text-left p-3 rounded-lg border transition-colors ${
                  reminderType === type.value
                    ? 'border-(--accent-line) bg-(--accent-soft) text-(--accent-fg)'
                    : 'border-border bg-surface-2 text-text hover:border-(--accent-line)'
                }`}
              >
                <div className="text-sm font-medium">{t(type.labelKey)}</div>
                <div className="text-xs text-text-mute mt-0.5">{t(type.descriptionKey)}</div>
              </button>
            ))}
          </div>
        </div>

        {DATED_TYPES.has(reminderType) && (
          <Field id="reminder-due-date" label={t('reminder.dueDate')} required error={fieldErrors.due_date}>
            <Input
              id="reminder-due-date"
              type="date"
              value={dueDate}
              onChange={(e) => setDueDate(e.target.value)}
              disabled={submitting}
            />
          </Field>
        )}

        {needsMileageField && (
          <div className="space-y-3">
            {hasMileage && (
              <div>
                {/* Deliberately not a label element: one with no htmlFor
                    associates with nothing, and the control here is a group of
                    buttons rather than a single form element. */}
                <span
                  id="reminder-mileage-baseline-label"
                  className="block text-sm font-medium text-text mb-1"
                >
                  {t('reminder.mileageBaseline')}
                </span>
                <div
                  role="group"
                  aria-labelledby="reminder-mileage-baseline-label"
                  className="flex gap-2"
                >
                  <button
                    type="button"
                    disabled={submitting}
                    aria-pressed={mileageMode === 'from_now'}
                    className={modeButtonClass(mileageMode === 'from_now')}
                    onClick={() => setMileageMode('from_now')}
                  >
                    {t('reminderForm.modeFromNow')}
                  </button>
                  <button
                    type="button"
                    disabled={submitting}
                    aria-pressed={mileageMode === 'from_last'}
                    className={modeButtonClass(mileageMode === 'from_last')}
                    onClick={() => setMileageMode('from_last')}
                  >
                    {t('reminderForm.modeFromLast')}
                  </button>
                </div>
              </div>
            )}

            {mileageFromLast && (
              <Field
                id="reminder-last-done-mileage"
                label={t('reminder.lastDoneMileage')}
                unit={u.distance.label}
                required
              >
                <NumberInput
                  id="reminder-last-done-mileage"
                  value={lastDoneMileageText}
                  onChange={(e) => setLastDoneMileageText(e.target.value)}
                  placeholder={t('reminderForm.mileageExamplePlaceholder')}
                  disabled={submitting}
                />
              </Field>
            )}

            <Field
              id="reminder-mileage"
              label={
                !hasMileage
                  ? t('reminder.dueMileage')
                  : mileageFromLast
                    ? t('reminder.mileageInterval')
                    : t('reminder.distanceUntilDue')
              }
              unit={u.distance.label}
              required
              error={fieldErrors.due_mileage_km}
            >
              <NumberInput
                id="reminder-mileage"
                value={mileageIntervalText}
                onChange={(e) => setMileageIntervalText(e.target.value)}
                /* One example reading for every account. R5 calls a
                   placeholder an EXAMPLE value with nothing canonical to
                   convert, and it was still being chosen by the collapsed
                   system, so a litres-and-miles account read "e.g., 148000"
                   beside a `mi` label. A reading that reads plausibly in either
                   unit needs no branch, which is what this form's interval hint
                   and WarrantyForm's mileage hint have always done. */
                placeholder={
                  hasMileage
                    ? t('reminderForm.mileageIntervalPlaceholder')
                    : t('reminderForm.mileageExamplePlaceholder')
                }
                disabled={submitting}
              />
            </Field>
            {mileageFromLast && mileageInterval && lastDoneMileage != null ? (
              <>
                <p className="text-xs text-text-mute">
                  {t('reminderForm.mileageLastTargetHint', {
                    last: Math.round(lastDoneMileage).toLocaleString(getActiveLocale()),
                    interval: mileageInterval.toLocaleString(getActiveLocale()),
                    target: Math.round(absoluteTarget ?? 0).toLocaleString(getActiveLocale()),
                    unit: u.distance.label,
                  })}
                </p>
                {mileageTargetOverdue && currentDisplay != null && (
                  <p className="text-xs text-danger">
                    {t('reminderForm.mileageLastOverdueNote', {
                      current: Math.round(currentDisplay).toLocaleString(getActiveLocale()),
                      unit: u.distance.label,
                    })}
                  </p>
                )}
              </>
            ) : hasMileage && !mileageFromLast && mileageInterval && currentDisplay != null ? (
              <p className="text-xs text-text-mute">
                {t('reminderForm.mileageTargetHint', {
                  current: Math.round(currentDisplay).toLocaleString(getActiveLocale()),
                  interval: mileageInterval.toLocaleString(getActiveLocale()),
                  target: Math.round(absoluteTarget ?? 0).toLocaleString(getActiveLocale()),
                  unit: u.distance.label,
                })}
              </p>
            ) : !hasMileage ? (
              <p className="text-xs text-warning">{t('reminder.noOdometerData')}</p>
            ) : null}
            {isEdit && hasMileage && !mileageFromLast && initialRemainingKm !== null && initialRemainingKm <= 0 && (
              <p className="text-xs text-danger">
                {t('reminder.overdueHint')}
              </p>
            )}
          </div>
        )}

        {/* Task 15 (revised) — engine-hours target, interval-based to mirror
            the mileage field above exactly. Dimensionless: no unit conversion,
            but the same current+interval / last+interval baseline math applies. */}
        {needsHoursField && (
          <div className="space-y-3">
            {hasHours && (
              <div>
                {/* Deliberately not a label element: one with no htmlFor
                    associates with nothing, and the control here is a group of
                    buttons rather than a single form element. */}
                <span
                  id="reminder-hours-baseline-label"
                  className="block text-sm font-medium text-text mb-1"
                >
                  {t('reminder.hoursBaseline')}
                </span>
                <div
                  role="group"
                  aria-labelledby="reminder-hours-baseline-label"
                  className="flex gap-2"
                >
                  <button
                    type="button"
                    disabled={submitting}
                    aria-pressed={hoursMode === 'from_now'}
                    className={modeButtonClass(hoursMode === 'from_now')}
                    onClick={() => setHoursMode('from_now')}
                  >
                    {t('reminderForm.modeFromNow')}
                  </button>
                  <button
                    type="button"
                    disabled={submitting}
                    aria-pressed={hoursMode === 'from_last'}
                    className={modeButtonClass(hoursMode === 'from_last')}
                    onClick={() => setHoursMode('from_last')}
                  >
                    {t('reminderForm.modeFromLast')}
                  </button>
                </div>
              </div>
            )}

            {hoursFromLast && (
              <Field
                id="reminder-last-done-hours"
                label={t('reminder.lastDoneHours')}
                unit="hr"
                required
              >
                <NumberInput
                  id="reminder-last-done-hours"
                  value={lastDoneHoursText}
                  onChange={(e) => setLastDoneHoursText(e.target.value)}
                  placeholder={t('reminderForm.lastDoneHoursPlaceholder')}
                  disabled={submitting}
                />
              </Field>
            )}

            <Field
              id="reminder-hours"
              label={
                !hasHours
                  ? t('reminder.dueHours')
                  : hoursFromLast
                    ? t('reminder.hoursInterval')
                    : t('reminder.hoursUntilDue')
              }
              unit="hr"
              required
              error={fieldErrors.due_hours}
            >
              <NumberInput
                id="reminder-hours"
                value={hoursIntervalBox.text}
                onChange={(e) => hoursIntervalBox.setText(e.target.value)}
                placeholder={
                  hasHours
                    ? t('reminderForm.hoursIntervalPlaceholder')
                    : t('reminderForm.hoursAbsolutePlaceholder')
                }
                disabled={submitting}
              />
            </Field>
            {hoursFromLast && hoursInterval != null && lastDoneHours != null ? (
              <>
                <p className="text-xs text-text-mute">
                  {t('reminderForm.hoursLastTargetHint', {
                    last: lastDoneHours.toLocaleString(getActiveLocale()),
                    interval: hoursInterval.toLocaleString(getActiveLocale()),
                    target: (absoluteHoursTarget ?? 0).toLocaleString(getActiveLocale()),
                  })}
                </p>
                {hoursTargetOverdue && currentHours != null && (
                  <p className="text-xs text-danger">
                    {t('reminderForm.hoursLastOverdueNote', {
                      current: currentHours.toLocaleString(getActiveLocale()),
                    })}
                  </p>
                )}
              </>
            ) : hasHours && !hoursFromLast && hoursInterval != null && currentHours != null ? (
              <p className="text-xs text-text-mute">
                {t('reminderForm.hoursTargetHint', {
                  current: currentHours.toLocaleString(getActiveLocale()),
                  interval: hoursInterval.toLocaleString(getActiveLocale()),
                  target: (absoluteHoursTarget ?? 0).toLocaleString(getActiveLocale()),
                })}
              </p>
            ) : !hasHours ? (
              <p className="text-xs text-warning">{t('reminder.noHoursData')}</p>
            ) : null}
            {isEdit && hasHours && !hoursFromLast && initialHoursInterval !== undefined && initialHoursInterval <= 0 && (
              <p className="text-xs text-danger">
                {t('reminder.overdueHoursHint')}
              </p>
            )}
          </div>
        )}

        {reminderType === 'smart' && (
          <div className="bg-(--accent-soft) border border-(--accent-line) rounded-lg p-3">
            <p className="text-xs text-text-mute">
              {t('reminder.smartModeDescription')}
            </p>
          </div>
        )}

        </>)}

        <Field id="reminder-notes" label={t('common:notes')} error={fieldErrors.notes}>
          <Textarea
            id="reminder-notes"
            value={notes}
            onChange={(e) => setNotes(e.target.value)}
            placeholder={t('reminder.optionalNotes')}
            rows={2}
            disabled={submitting}
          />
        </Field>
      </form>
    </FormModalWrapper>
  )
}

// Pins its units for as long as it is open (R4).
export default withUnitSession(ReminderForm)
