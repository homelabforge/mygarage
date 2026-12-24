/**
 * Reminder list component for the Tracking tab.
 *
 * A reminder derived from a maintenance rule shows the rule's intervals, the
 * service it counts from, its due thresholds (mileage OR date, whichever
 * comes first) and, separately, the projected date the mileage is reached at
 * the current driving rate. Marking done opens the completion dialog so the
 * real date and reading anchor the next cycle. Applying a pack previews
 * first. Pending reminders of one maintenance type are flagged as possible
 * duplicates with a Review action.
 *
 * A pending row says where it stands (#192): a status chip and stripe when
 * overdue or due soon, and a bar from its start to due with what's left, all
 * computed by the server. A row with two targets says what's left on both,
 * the bar's first (D4a).
 */

import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Bell, Plus, Check, X, Edit, Trash2, Clock, Gauge, Zap, Timer, Package, PackagePlus, Repeat, GitMerge, ShieldCheck } from 'lucide-react'
import { toast } from 'sonner'
import {
  useReminders,
  useMarkReminderDismissed,
  useDeleteReminder,
  useReminderDuplicates,
  useReminderPacks,
  useDeletePack,
} from '../hooks/useReminders'
import { useLatestMileage } from '../hooks/useLatestMileage'
import { useLatestHours } from '../hooks/useLatestHours'
import { formatDateForDisplay } from '../utils/dateUtils'
import { useDateLocale } from '../hooks/useDateLocale'
import ReminderForm, { REMINDER_TYPE_DEFS } from './ReminderForm'
import CompleteReminderDialog from './CompleteReminderDialog'
import { getActionErrorMessage } from '../utils/httpErrorHandler'
import ApplyPackDialog from './ApplyPackDialog'
import SavePackDialog, { type ExistingPack } from './SavePackDialog'
import RenamePackDialog from './RenamePackDialog'
import ReconcileDuplicatesDialog from './ReconcileDuplicatesDialog'
import SnoozeReminderDialog from './SnoozeReminderDialog'
import { describeRecurrence } from './RecurrenceFields'
import { todayInHousehold } from '../constants/i18n'
import type { DuplicateGroup, Reminder, ReminderStatus, ReminderType } from '../types/reminder'
import type { Vehicle } from '../types/vehicle'
import { useUnitFormat } from '../hooks/useUnitFormat'
import { getUsageTracking } from '../utils/usageTracking'
import { packDisplayName } from '../utils/reminderPacks'
import { Button, IconButton, Card, Chip, Mono, EmptyState, ProgressMeter, Select, useConfirm, type ProgressMeterTone } from './ui'
import { formatAtPrecision } from '@/utils/numberFormat'

interface ReminderListProps {
  /** The parent already holds it (G5a-10). */
  vehicle: Vehicle
}

const STATUS_TABS: { id: ReminderStatus; labelKey: string }[] = [
  { id: 'pending', labelKey: 'reminderList.statusPending' },
  { id: 'done', labelKey: 'reminderList.statusDone' },
  { id: 'dismissed', labelKey: 'reminderList.statusDismissed' },
]

// One sentence per status: the status used to go in as the raw enum, which
// read "No done reminders" in every language.
const EMPTY_KEYS: Record<ReminderStatus, string> = {
  pending: 'reminderList.noRemindersPending',
  done: 'reminderList.noRemindersDone',
  dismissed: 'reminderList.noRemindersDismissed',
}

const TYPE_ICONS: Record<string, typeof Bell> = {
  date: Clock,
  mileage: Gauge,
  hours: Timer,
  both: Bell,
  smart: Zap,
}

type DueStatus = NonNullable<Reminder['due_status']>

/**
 * How each status looks, in one place (RD-8): the bar's fill, which is also
 * the chip's tone, and for the two that need attention a row stripe and a
 * chip.
 *
 * A left stripe rather than a recoloured border: Card's base sets
 * `border-border`, and two utilities on one property resolve by stylesheet
 * order, not class order. `border-left-color` is its own property.
 */
const STATUS_STYLE: Record<DueStatus, { tone: ProgressMeterTone; warm?: boolean; stripe?: string; labelKey?: string }> = {
  overdue: { tone: 'danger', stripe: 'border-l-4 border-l-danger', labelKey: 'reminderList.statusOverdue' },
  due_soon: { tone: 'warning', stripe: 'border-l-4 border-l-warning', labelKey: 'reminderList.statusDueSoon' },
  on_track: { tone: 'accent', warm: true },
  snoozed: { tone: 'muted' },
}

/** What's left is read in this order after the bar's own dimension (D4a). */
const REMAINING_ORDER = ['date', 'distance', 'hours'] as const
type RemainingBasis = (typeof REMAINING_ORDER)[number]

/** The form's label for a stored type, or undefined for one it doesn't offer (D6a). */
const typeLabelKey = (type: string): string | undefined =>
  Object.hasOwn(REMINDER_TYPE_DEFS, type) ? REMINDER_TYPE_DEFS[type as ReminderType].labelKey : undefined

export default function ReminderList({ vehicle }: ReminderListProps) {
  const vin = vehicle.vin
  const { t } = useTranslation('vehicles')
  const { t: tForms } = useTranslation('forms')
  const confirm = useConfirm()
  const dateLocale = useDateLocale()
  const u = useUnitFormat()
  const [activeStatus, setActiveStatus] = useState<ReminderStatus>('pending')
  const [showForm, setShowForm] = useState(false)
  const [editingReminder, setEditingReminder] = useState<Reminder | undefined>()
  const [completing, setCompleting] = useState<Reminder | undefined>()
  const [selectedPack, setSelectedPack] = useState('')
  const [previewingPack, setPreviewingPack] = useState<{ id: string; name: string } | undefined>()
  //   false        = closed
  //   true         = saving a NEW pack
  //   {id, name}   = saving this vehicle OVER that pack
  const [savingPack, setSavingPack] = useState<true | ExistingPack | false>(
    false,
  )
  const [renamingPack, setRenamingPack] = useState<{ id: string; name: string } | undefined>()
  const [reviewingGroup, setReviewingGroup] = useState<DuplicateGroup | undefined>()
  const [snoozing, setSnoozing] = useState<Reminder | undefined>()

  const { tracksDistance, tracksHours } = getUsageTracking({
    usage_unit: vehicle.usage_unit,
    secondary_usage_enabled: vehicle.secondary_usage_enabled,
  })
  const { data: packs = [] } = useReminderPacks(vehicle.vehicle_type)
  const deletePackMutation = useDeletePack()

  const formatDate = (dateStr: string | null | undefined): string => {
    if (!dateStr) return '-'
    return formatDateForDisplay(dateStr, { year: 'numeric', month: 'short', day: 'numeric' }, dateLocale)
  }

  const { data: currentMileage } = useLatestMileage(vin)
  const { data: currentHours } = useLatestHours(vin)
  const { data: reminders = [], isLoading } = useReminders(vin, activeStatus)
  const { data: duplicateGroups = [] } = useReminderDuplicates(vin)
  const dismissMutation = useMarkReminderDismissed(vin)
  const deleteMutation = useDeleteReminder(vin)

  const handleDismiss = async (id: number) => {
    try {
      await dismissMutation.mutateAsync(id)
      toast.success(t('reminderList.dismissed'))
    } catch {
      toast.error(t('reminderList.dismissError'))
    }
  }

  const handleDelete = async (id: number) => {
    try {
      await deleteMutation.mutateAsync(id)
      toast.success(t('reminderList.deleted'))
    } catch {
      toast.error(t('reminderList.deleteError'))
    }
  }

  const handleEdit = (reminder: Reminder) => {
    setEditingReminder(reminder)
    setShowForm(true)
  }

  const handleFormClose = () => {
    setShowForm(false)
    setEditingReminder(undefined)
  }

  /** The chosen pack, when it is one this user may change. Rename and delete
   *  hang off the selection rather than off a separate management screen. */
  const editablePack = packs.find((p) => p.id === selectedPack && p.is_custom && p.can_edit)

  const handleDeletePack = async (packId: string, name: string): Promise<void> => {
    if (!(await confirm({ message: t('packList.deleteConfirm', { name }), confirmLabel: t('common:delete') }))) return
    try {
      await deletePackMutation.mutateAsync(packId)
      setSelectedPack('')
      toast.success(t('packList.deleted'))
    } catch (err) {
      toast.error(getActionErrorMessage(err, t('packList.delete')))
    }
  }

  const openPackPreview = () => {
    const pack = packs.find((p) => p.id === selectedPack)
    if (!pack) return
    setPreviewingPack({ id: pack.id, name: packDisplayName(pack, t) })
  }

  const anchorText = (reminder: Reminder): string | null => {
    if (!reminder.anchor_kind || !reminder.anchor_date) return null
    const reading =
      reminder.anchor_odometer_km != null
        ? u.distance.format(Number(reminder.anchor_odometer_km))
        : reminder.anchor_hours != null
          ? t('reminderList.dueAtHours', { n: formatAtPrecision(Number(reminder.anchor_hours), 1) })
          : null
    if (reminder.anchor_kind === 'baseline') {
      return t('reminderList.countingFrom', { date: formatDate(reminder.anchor_date), reading: reading ?? '' })
    }
    return t('reminderList.lastDone', { date: formatDate(reminder.anchor_date), reading: reading ?? '' })
  }

  // #211 — a reminder the country-profile inspection engine keeps: where its
  // date comes from, and the window before the due date it may be done in.
  // The engine's rule is its source AND the inspection type; a stray is a person's.
  const isAutomaticInspection = (reminder: Reminder): boolean => {
    const type = reminder.rule ? reminder.rule.maintenance_type : reminder.maintenance_type
    return (
      type === 'state_inspection' &&
      (reminder.source === 'inspection' || reminder.rule?.source === 'inspection')
    )
  }

  // Only the pending row: the rule says how the current cycle counts, and a
  // done re-test's rule is back on the regular cycle by then (R1-M3).
  const automaticInspectionHint = (reminder: Reminder): string | undefined => {
    if (reminder.status !== 'pending') return undefined
    const rule = reminder.rule
    if (reminder.anchor_kind === 'baseline') return t('reminderList.inspectionFromRegistration')
    if (reminder.retest) {
      // A re-test window comes as days (PT, LU) or months (FR, ES, DE, IT), and
      // country_profile.py caps retest_window_months at 3, hence the 3 here.
      // No window means the failure left the old due date standing.
      const months = rule?.interval_months ?? null
      if (rule?.interval_days != null || (months != null && months <= 3)) {
        return t('reminderList.inspectionRetest')
      }
      return t('reminderList.inspectionFailedKeptDate')
    }
    // The engine only kept the date if its offset belongs to this very inspection.
    if (rule?.due_offset_days && rule.due_offset_anchor_date === reminder.anchor_date) {
      return t('reminderList.inspectionKeptDate')
    }
    return t('reminderList.inspectionFromLast')
  }

  const windowOpensOn = (reminder: Reminder): string | null => {
    const leadDays = reminder.rule?.lead_days
    // A re-test has no window, and a failure with none is due on the day it
    // failed, so one counted back from it would open before the test (F-6).
    if (!leadDays || !reminder.due_date || reminder.status !== 'pending' || reminder.retest) return null
    // Only an inspection has one; a retyped oil change can keep its lead days.
    if (reminder.rule?.maintenance_type !== 'state_inspection') return null
    const opens = new Date(`${reminder.due_date}T00:00:00`)
    opens.setDate(opens.getDate() - leadDays)
    const iso = `${opens.getFullYear()}-${String(opens.getMonth() + 1).padStart(2, '0')}-${String(opens.getDate()).padStart(2, '0')}`
    return t('reminderList.inspectionWindowOpen', { date: formatDate(iso) })
  }

  /** What is left along one dimension, in the vehicle's units; null when that target isn't set. */
  const remainingFor = (reminder: Reminder, basis: RemainingBasis): string | null => {
    switch (basis) {
      case 'distance': {
        if (reminder.km_until_due == null) return null
        const km = Number(reminder.km_until_due)
        const distance = u.distance.format(Math.abs(km))
        return km < 0
          ? t('reminderList.distanceOver', { distance })
          : t('reminderList.distanceLeft', { distance })
      }
      case 'hours': {
        if (reminder.hours_until_due == null) return null
        const hours = Number(reminder.hours_until_due)
        const n = formatAtPrecision(Math.abs(hours), 1)
        return hours < 0 ? t('reminderList.hoursOver', { n }) : t('reminderList.hoursLeft', { n })
      }
      case 'date': {
        const days = reminder.days_until_due
        if (days == null) return null
        if (days === 0) return t('reminderList.dueToday')
        return days < 0
          ? t('reminderList.daysOverdue', { count: -days })
          : t('reminderList.daysLeft', { count: days })
      }
    }
  }

  /** The bar's dimension first, then each other set one, date, distance, hours (D4a). */
  const remainingParts = (reminder: Reminder): string[] => {
    const lead = REMAINING_ORDER.find((basis) => basis === reminder.progress_basis)
    const order = lead ? [lead, ...REMAINING_ORDER.filter((basis) => basis !== lead)] : REMAINING_ORDER
    return order.map((basis) => remainingFor(reminder, basis)).filter((part): part is string => part !== null)
  }

  // The groups are pending reminders only, so a closed row is never in one.
  const duplicateIds = new Set(duplicateGroups.flatMap((group) => group.reminder_ids))

  const rulesById = new Map<number, Reminder>()
  for (const r of reminders) rulesById.set(r.id, r)

  // Strictly-before, matching the backend's is_reminder_snoozed: on the
  // `until` date itself the snooze has expired and the chip drops.
  const today = todayInHousehold()
  const isSnoozed = (reminder: Reminder): boolean =>
    reminder.snoozed_until != null && today < reminder.snoozed_until

  return (
    <div className="space-y-4">
      {/* Header */}
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-2">
          <Bell aria-hidden="true" className="w-5 h-5 text-text-mute" />
          <h3 className="text-lg font-semibold text-text">{t('reminderList.title')}</h3>
        </div>
        <Button
          variant="primary"
          size="sm"
          icon={Plus}
          onClick={() => { setEditingReminder(undefined); setShowForm(true) }}
        >
          {t('reminderList.addReminder')}
        </Button>
      </div>

      <div className="flex flex-wrap items-end gap-2">
        {packs.length > 0 && (
          <>
            <div className="min-w-[220px] flex-1">
              <Select
                id="reminder-pack"
                aria-label={t('reminderList.applyPackAria')}
                value={selectedPack}
                onChange={(e) => setSelectedPack(e.target.value)}
                options={[
                  { value: '', label: t('reminderList.choosePack') },
                  // One list, built-in and saved together, with the saved ones
                  // marked. Two sections would stop mattering the moment you
                  // have your own.
                  ...packs.map((p) => ({
                    value: p.id,
                    label: p.is_custom ? `${p.name} (${t('packList.saved')})` : packDisplayName(p, t),
                  })),
                ]}
              />
            </div>
            <Button
              variant="secondary"
              size="sm"
              icon={Package}
              disabled={!selectedPack}
              onClick={openPackPreview}
            >
              {t('reminderList.applyPack')}
            </Button>
          </>
        )}
        {/* Routine action, on the primary surface, away from anything
            destructive. Offered whether or not any pack exists yet: saving the
            first one is exactly when the list is empty. */}
        <Button variant="secondary" size="sm" icon={PackagePlus} onClick={() => setSavingPack(true)}>
          {t('savePack.title')}
        </Button>
        {editablePack && (
          <>
            <Button
              variant="secondary"
              size="sm"
              icon={PackagePlus}
              onClick={() => setSavingPack(editablePack)}
            >
              {t('packList.overwrite')}
            </Button>
            <Button
              variant="secondary"
              size="sm"
              icon={Edit}
              onClick={() => setRenamingPack({ id: editablePack.id, name: editablePack.name })}
            >
              {t('packList.rename')}
            </Button>
            <Button
              variant="danger"
              size="sm"
              icon={Trash2}
              onClick={() => void handleDeletePack(editablePack.id, editablePack.name)}
            >
              {t('packList.delete')}
            </Button>
          </>
        )}
      </div>

      {duplicateGroups.length > 0 && (
        <div className="rounded-lg border border-warning bg-warning/10 p-3 space-y-2">
          <p className="text-sm text-text">{t('reminderList.duplicatesFound', { count: duplicateGroups.length })}</p>
          <ul className="space-y-1">
            {duplicateGroups.map((group) => (
              <li key={group.maintenance_type} className="flex items-center justify-between gap-2">
                <span className="text-xs text-text-mute">
                  {t(`maintenanceTypes.${group.maintenance_type}`, { defaultValue: group.label })}
                  {' · '}
                  {t('reminderList.duplicateCount', { count: group.reminder_ids.length })}
                </span>
                <Button variant="secondary" size="sm" icon={GitMerge} onClick={() => setReviewingGroup(group)}>
                  {t('reminderList.review')}
                </Button>
              </li>
            ))}
          </ul>
        </div>
      )}

      {/* Status filter */}
      <div className="flex flex-wrap gap-2">
        {STATUS_TABS.map((tab) => (
          <Chip
            key={tab.id}
            onClick={() => setActiveStatus(tab.id)}
            selected={activeStatus === tab.id}
          >
            {t(tab.labelKey)}
          </Chip>
        ))}
      </div>

      {/* Reminder list */}
      {isLoading ? (
        <div className="text-center py-8 text-text-mute">{t('reminderList.loading')}</div>
      ) : reminders.length === 0 ? (
        <EmptyState
          icon={Bell}
          size="sm"
          title={t(EMPTY_KEYS[activeStatus])}
        />
      ) : (
        <div className="space-y-3">
          {reminders.map((reminder) => {
            const TypeIcon = TYPE_ICONS[reminder.reminder_type] || Bell
            const recurrence = describeRecurrence(
              reminder.rule,
              (km) => u.distance.format(km),
              (key, options) => tForms(key, options),
            )
            const isDuplicate = duplicateIds.has(reminder.id)
            const anchor = anchorText(reminder)
            // Only a pending row says where it stands; a closed one keeps its history look.
            const status = reminder.status === 'pending' ? reminder.due_status ?? null : null
            const style = status ? STATUS_STYLE[status] : undefined
            const remaining = status ? remainingParts(reminder).join(' · ') || null : null
            const typeKey = typeLabelKey(reminder.reminder_type)
            const supersededBy = reminder.superseded_by_id != null ? rulesById.get(reminder.superseded_by_id) : undefined
            return (
              <Card key={reminder.id} padding="sm" className={style?.stripe ?? ''}>
                <div className="flex items-start justify-between gap-3">
                  <div className="flex items-start gap-3 flex-1 min-w-0">
                    <TypeIcon aria-hidden="true" className="w-5 h-5 text-(--accent-fg) mt-0.5 shrink-0" />
                    <div className="min-w-0">
                      <h4 className="text-sm font-medium text-text">{reminder.title}</h4>
                      <div className="flex flex-wrap gap-2 mt-1 items-center">
                        {style?.labelKey && <Chip tone={style.tone}>{t(style.labelKey)}</Chip>}
                        {typeKey && <Chip>{tForms(typeKey)}</Chip>}
                        {recurrence && reminder.rule?.is_active && (
                          <Chip tone="accent">
                            <Repeat aria-hidden="true" className="w-3 h-3" />
                            {t('reminderList.every', { interval: recurrence })}
                          </Chip>
                        )}
                        {isAutomaticInspection(reminder) && (
                          <span title={automaticInspectionHint(reminder)}>
                            <Chip tone="accent" icon={ShieldCheck}>{t('reminderList.automaticInspection')}</Chip>
                          </span>
                        )}
                        {isDuplicate && reminder.status === 'pending' && (
                          <Chip tone="warning">{t('reminderList.possibleDuplicate')}</Chip>
                        )}
                        {isSnoozed(reminder) && reminder.status === 'pending' && (
                          <Chip>{t('reminderList.snoozedUntil', { date: formatDate(reminder.snoozed_until) })}</Chip>
                        )}
                        {reminder.due_date && (
                          <span className="text-xs text-text-mute">
                            {t('reminderList.due')}: <Mono size="xs" tone="muted">{formatDate(reminder.due_date)}</Mono>
                          </span>
                        )}
                        {reminder.due_mileage_km && (
                          <span className="text-xs text-text-mute">
                            {t('reminderList.due')}: <Mono size="xs" tone="muted">{u.distance.format(parseFloat(String(reminder.due_mileage_km)))}</Mono>
                          </span>
                        )}
                        {/* Task 15 — hours-based target. Dimensionless: no UnitFormatter
                            conversion, unlike due_mileage_km above — fixed "hr" unit,
                            same convention as the engine-hours reading elsewhere. */}
                        {reminder.due_hours && (
                          <span className="text-xs text-text-mute">
                            <Mono size="xs" tone="muted">
                              {t('reminderList.dueAtHours', { n: formatAtPrecision(Number(reminder.due_hours), 1) })}
                            </Mono>
                          </span>
                        )}
                        {reminder.estimated_due_date && (
                          <span className="text-xs text-(--accent-fg)">
                            {t('reminderList.estimated')}: <Mono size="xs" tone="accent">{formatDate(reminder.estimated_due_date)}</Mono>
                          </span>
                        )}
                      </div>
                      {style && reminder.progress != null && (
                        <div className="mt-2 flex items-center gap-2">
                          <ProgressMeter
                            className="max-w-48 flex-1"
                            label={t('reminderList.progressLabel', { title: reminder.title })}
                            percent={reminder.progress * 100}
                            tone={style.tone}
                            warm={style.warm}
                            valueText={remaining ?? undefined}
                          />
                          {remaining && (
                            <span className="text-xs text-text-mute whitespace-nowrap">{remaining}</span>
                          )}
                        </div>
                      )}
                      {reminder.projected_usage_date && reminder.status === 'pending' && (
                        <p className="text-xs text-text-mute mt-1">
                          {t('reminderList.projected', { date: formatDate(reminder.projected_usage_date) })}
                        </p>
                      )}
                      {anchor && <p className="text-xs text-text-mute mt-1">{anchor}</p>}
                      {reminder.source === 'low_tread' &&
                        reminder.tread_depth_mm != null &&
                        reminder.tread_threshold_mm != null && (
                          <p className="text-xs text-text-mute mt-1">
                            {t('reminderList.lowTreadLine', {
                              tread: u.tread.format(Number(reminder.tread_depth_mm)),
                              minimum: u.tread.format(Number(reminder.tread_threshold_mm)),
                            })}
                          </p>
                        )}
                      {windowOpensOn(reminder) && (
                        <p className="text-xs text-text-mute mt-1">{windowOpensOn(reminder)}</p>
                      )}
                      {reminder.notes && (
                        <p className="text-xs text-text-mute mt-1 truncate">{reminder.notes}</p>
                      )}
                      {reminder.line_item_id && !anchor && (
                        <p className="text-xs text-text-mute mt-1">{t('reminderList.linkedToService')}</p>
                      )}
                      {reminder.status === 'done' && reminder.completed_date && (
                        <p className="text-xs text-text-mute mt-1">
                          {t('reminderList.completedOn', { date: formatDate(reminder.completed_date) })}
                        </p>
                      )}
                      {reminder.superseded_by_id != null && (
                        <p className="text-xs text-text-mute mt-1">
                          {t('reminderList.supersededBy', { title: supersededBy?.title ?? `#${reminder.superseded_by_id}` })}
                        </p>
                      )}
                    </div>
                  </div>

                  {/* Actions */}
                  <div className="flex items-center gap-1 shrink-0">
                    {reminder.status === 'pending' && (
                      <>
                        <IconButton icon={Check} label={t('reminderList.markDone')} variant="ghost" size="sm" onClick={() => setCompleting(reminder)} />
                        <IconButton icon={Clock} label={isSnoozed(reminder) ? t('reminderList.editSnooze') : t('reminderList.snooze')} variant="ghost" size="sm" onClick={() => setSnoozing(reminder)} />
                        <IconButton icon={X} label={reminder.rule?.is_active ? t('reminderList.dismissStopsRepeat') : t('reminderList.dismiss')} variant="ghost" size="sm" onClick={() => handleDismiss(reminder.id)} />
                      </>
                    )}
                    <IconButton icon={Edit} label={t('common:edit')} variant="ghost" size="sm" onClick={() => handleEdit(reminder)} />
                    <IconButton icon={Trash2} label={t('common:delete')} variant="danger" size="sm" onClick={() => handleDelete(reminder.id)} />
                  </div>
                </div>
              </Card>
            )
          })}
        </div>
      )}

      {/* Form modal */}
      {showForm && (
        <ReminderForm
          vin={vin}
          reminder={editingReminder}
          currentMileage={currentMileage}
          currentHours={currentHours}
          onClose={handleFormClose}
          onSuccess={handleFormClose}
        />
      )}

      {completing && (
        <CompleteReminderDialog
          vin={vin}
          reminder={completing}
          currentMileage={currentMileage}
          currentHours={currentHours}
          tracksDistance={tracksDistance}
          tracksHours={tracksHours}
          onClose={() => setCompleting(undefined)}
          onSuccess={() => setCompleting(undefined)}
        />
      )}

      {snoozing && (
        <SnoozeReminderDialog
          vin={vin}
          reminder={snoozing}
          onClose={() => setSnoozing(undefined)}
          onSuccess={() => setSnoozing(undefined)}
        />
      )}

      {savingPack && (
        <SavePackDialog
          vin={vin}
          vehicleType={vehicle.vehicle_type}
          existingPack={savingPack === true ? undefined : savingPack}
          onClose={() => setSavingPack(false)}
          onSaved={() => setSavingPack(false)}
        />
      )}

      {renamingPack && (
        <RenamePackDialog
          packId={renamingPack.id}
          currentName={renamingPack.name}
          onClose={() => setRenamingPack(undefined)}
          onRenamed={() => setRenamingPack(undefined)}
        />
      )}

      {previewingPack && (
        <ApplyPackDialog
          vin={vin}
          packId={previewingPack.id}
          packName={previewingPack.name}
          onClose={() => setPreviewingPack(undefined)}
          onApplied={() => { setPreviewingPack(undefined); setSelectedPack('') }}
        />
      )}

      {reviewingGroup && (
        <ReconcileDuplicatesDialog
          vin={vin}
          group={reviewingGroup}
          onClose={() => setReviewingGroup(undefined)}
          onDone={() => setReviewingGroup(undefined)}
        />
      )}
    </div>
  )
}
