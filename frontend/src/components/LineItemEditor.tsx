import { useEffect, useMemo, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Trash2, ChevronDown, ChevronUp, Clipboard, Wrench, Bell, History } from 'lucide-react'
import type { ServiceVisitFormLineItem } from '../types/serviceVisit'
import type { RecurrenceDraft, ReminderDraft, ReminderDraftMode } from '../types/reminder'
import type { Supply } from '../types/supplies'
import type { SupplyUnit } from '../utils/supplyUnits'
import InspectionResult from './InspectionResult'
import CurrencyInput from './common/CurrencyInput'
import SupplyUsedPicker from './SupplyUsedPicker'
import MaintenanceTypeSelect from './MaintenanceTypeSelect'
import RecurrenceFields from './RecurrenceFields'
import { Badge, Chip, Select, useCombobox, type SelectOption } from './ui'
import { useCurrencyPreference } from '../hooks/useCurrencyPreference'
import { useCurrencyDigits } from '../hooks/useCurrencyDigits'
import { readTextWith, readTypedNumber, toPaddedInputText } from '../utils/decimalInput'
import { useMarkCarry } from '@/hooks/useMarkCarry'

// Service suggestions per category. Module scope can't reach `t`, so these are
// translation-key suffixes under `lineItemEditor.misc.suggestions.*`, resolved
// at render. The record keys are service-category IDs — never translate those.
const SERVICE_SUGGESTION_KEYS: Record<string, string[]> = {
  Maintenance: ['oilChange', 'tireRotation', 'tireReplacement', 'airFilter', 'cabinAirFilter', 'brakePadReplacement', 'brakeRotorReplacement', 'sparkPlugReplacement', 'batteryReplacement', 'alternatorReplacement', 'starterReplacement', 'coolantFlush', 'transmissionFluidChange', 'differentialFluidChange', 'fuelFilterReplacement', 'serpentineBelt', 'timingBeltChain', 'powerSteeringFlush', 'wheelAlignment', 'wheelBalancing', 'tpmsReset', 'wiperBlades', 'thermostatReplacement', 'oxygenSensor', 'pcvValve', 'hoseReplacement', 'fluidTopOff'],
  Inspection: ['multiPointInspection', 'safetyInspection', 'emissionsTest', 'stateAnnualInspection', 'prePurchaseInspection', 'preTripInspection', 'brakeInspection', 'tireTreadCheck', 'suspensionInspection', 'exhaustInspection', 'fluidLevelCheck', 'batteryChargingSystemTest', 'alignmentCheck', 'fourWdAwdSystemCheck'],
  Collision: ['paintlessDentRepairPdr', 'paintRepair', 'bodyPanelReplacement', 'bumperReplacement', 'fenderReplacement', 'hoodReplacement', 'doorPanelReplacement', 'windshieldReplacement', 'sideWindowReplacement', 'rearGlassReplacement', 'structuralFrameRepair', 'airbagReplacement', 'radiatorReplacement', 'headlightReplacement', 'taillightReplacement'],
  Upgrades: ['aftermarketExhaust', 'coldAirIntake', 'performanceTuneEcuFlash', 'suspensionLiftKit', 'loweringKit', 'wheelsAndTires', 'windowTint', 'audioUpgrade', 'remoteStart', 'dashCam', 'runningBoards', 'bedLiner', 'trailerHitch', 'roofRack', 'ledLighting', 'interiorUpholstery'],
  Detailing: ['fullDetail', 'interiorDetail', 'exteriorDetail', 'handWashAndWax', 'paintCorrection', 'ceramicCoating', 'paintProtectionFilmPpf', 'upholsteryCleaning', 'odorElimination', 'engineBayCleaning'],
}

// One fold for the dedupe and the filter, so the row the dedupe keeps is always one the
// filter can find. The backend merges with the same one (fold in service_descriptions.py):
// NFKC so a PDF's "ﬁ" or a decomposed é match what you type, and ß as ss so "stoß" and
// "STOSS" find the one row.
const matchKey = (text: string): string =>
  text.normalize('NFKC').replace(/\s+/g, ' ').trim().toLowerCase().replace(/ß/g, 'ss')

interface DescriptionRow {
  text: string
  /** Typed on a past visit, not one of the built-ins. */
  remembered: boolean
}

const NO_DESCRIPTIONS: string[] = []

interface LineItemEditorProps {
  item: ServiceVisitFormLineItem
  index: number
  // The visit's vehicle VIN — scopes SupplyUsedPicker's ADDABLE options to
  // shared + this-vehicle supplies.
  vin: string
  // Full (active + archived, UNFILTERED by vin) supplies list, resolved once by
  // ServiceVisitForm and threaded through — see SupplyUsedPicker for why this
  // isn't fetched here. Unfiltered so existing usages of an archived/repinned
  // supply still resolve their name.
  supplies: Supply[]
  /** ServiceVisitForm's pinned unit per supply, passed straight to the picker. */
  unitsBySupplyId: Map<number, SupplyUnit>
  failedInspections: { refId: number; description: string }[]
  // Estimated cost of the supplies on this line; informational, the server snapshots the real figure.
  partsCost?: number
  /** The save may price those supplies differently (#307). */
  partsEstimated?: boolean
  onChange: (index: number, field: keyof ServiceVisitFormLineItem, value: unknown) => void
  onRemove: (index: number) => void
  disabled?: boolean
  categories?: string[]
  isNewItem?: boolean
  currentMileage?: number | null
  /** Whether the vehicle tracks engine hours (offers an hours interval). */
  tracksHours?: boolean
  // The recalls this line can link. ServiceVisitForm builds them, since it
  // knows which ones the other lines already hold.
  recallOptions?: SelectOption[]
  warrantyOptions?: SelectOption[]
  /** What the household typed on past lines in this line's category, most used first (#320). */
  rememberedDescriptions?: string[]
}

export default function LineItemEditor({
  item,
  index,
  vin,
  supplies,
  unitsBySupplyId,
  partsCost = 0,
  partsEstimated = false,
  failedInspections,
  onChange,
  onRemove,
  disabled = false,
  categories = [],
  isNewItem = true,
  tracksHours = false,
  recallOptions = [],
  warrantyOptions = [],
  rememberedDescriptions = NO_DESCRIPTIONS,
}: LineItemEditorProps) {
  const { t } = useTranslation('vehicles')
  const { formatCurrency } = useCurrencyPreference()
  const moneyDigits = useCurrencyDigits()
  // The cost as typed. The item holds the number it reads as (NaN when it
  // doesn't), and ServiceVisitForm's line-item check says so on save. A seeded
  // cost shows the currency's digits.
  const [costText, setCostText] = useState(() => (item.cost == null ? '' : toPaddedInputText(item.cost, moneyDigits)))
  // Collapsing the line hides the box while its text stays here. Text the old mark
  // read as grouping reads the new way after a switch, and the cost has to follow.
  useMarkCarry((move, mark, before) => {
    const next = move(costText)
    setCostText(next)
    const cost = readTextWith(next, mark)
    if (!Object.is(cost, readTextWith(costText, before))) onChange(index, 'cost', cost)
  })
  const [expanded, setExpanded] = useState(true)
  const [showSuggestions, setShowSuggestions] = useState(false)
  const descriptionWrapRef = useRef<HTMLDivElement>(null)
  // ★ The reminder draft's `interval_km` is canonical kilometres, converted
  // by RecurrenceFields through `units.distance` (a litres-and-miles account
  // typing 500 stores 804.672, not 500). The backend anchors the reminder on
  // THIS visit's date and odometer, so no "current mileage" is added here.

  // What you typed before comes first, then the built-ins you haven't already typed
  // some way. No row cap: the list scrolls, so every built-in is still down there.
  const suggestions = useMemo((): DescriptionRow[] => {
    const builtIns = (SERVICE_SUGGESTION_KEYS[item.category] ?? []).map((key) =>
      t(`lineItemEditor.misc.suggestions.${key}`)
    )
    const seen = new Set<string>()
    const rows: DescriptionRow[] = []
    const add = (text: string, remembered: boolean): void => {
      const key = matchKey(text)
      if (!key || seen.has(key)) return
      seen.add(key)
      rows.push({ text, remembered })
    }
    rememberedDescriptions.forEach((text) => add(text, true))
    builtIns.forEach((text) => add(text, false))
    return rows
  }, [item.category, rememberedDescriptions, t])
  const typed = matchKey(item.description)
  const visibleSuggestions = suggestions.filter((row) => matchKey(row.text).includes(typed))
  const suggestionsOpen =
    showSuggestions && !!item.category && visibleSuggestions.length > 0 && item.description.length < 50
  const descriptionBox = useCombobox({
    id: `line-item-${index}-description`,
    inputValue: item.description,
    optionsKey: visibleSuggestions.map((row) => row.text).join('\n'),
    open: suggestionsOpen,
    count: visibleSuggestions.length,
    onSelect: (i) => {
      onChange(index, 'description', visibleSuggestions[i].text)
      setShowSuggestions(false)
    },
    onClose: () => setShowSuggestions(false),
    onOpen: () => setShowSuggestions(true),
  })

  // A press anywhere else closes the suggestions. A tap on one can blur the box
  // before its click lands, so the blur itself only closes when focus went elsewhere.
  useEffect(() => {
    if (!showSuggestions) return
    const handlePointerDown = (event: PointerEvent): void => {
      if (!descriptionWrapRef.current?.contains(event.target as Node)) setShowSuggestions(false)
    }
    document.addEventListener('pointerdown', handlePointerDown)
    return () => document.removeEventListener('pointerdown', handlePointerDown)
  }, [showSuggestions])

  const handleReminderToggle = (enabled: boolean) => {
    if (enabled) {
      const draft: ReminderDraft = {
        enabled: true,
        mode: 'recurring',
        title: item.description || t('lineItemEditor.misc.defaultReminderTitle'),
        due_date: undefined,
        recurrence: {},
        notes: undefined,
      }
      onChange(index, 'reminderDraft', draft)
    } else {
      onChange(index, 'reminderDraft', undefined)
    }
  }

  const handleReminderFieldChange = (field: keyof ReminderDraft, value: unknown) => {
    if (!item.reminderDraft) return
    onChange(index, 'reminderDraft', { ...item.reminderDraft, [field]: value })
  }

  const handleRecurrenceChange = (next: RecurrenceDraft) => {
    if (!item.reminderDraft) return
    onChange(index, 'reminderDraft', { ...item.reminderDraft, recurrence: next })
  }

  return (
    <div className="border border-garage-border rounded-lg bg-garage-surface">
      {/* Header */}
      <div className="flex items-center gap-2 px-4 py-3 border-b border-garage-border">
        <button
          type="button"
          onClick={() => setExpanded(!expanded)}
          className="p-1 text-garage-text-muted hover:text-garage-text"
        >
          {expanded ? <ChevronUp className="w-4 h-4" /> : <ChevronDown className="w-4 h-4" />}
        </button>

        <div className="flex-1 flex items-center gap-2">
          {item.is_inspection ? (
            <Clipboard className="w-4 h-4 text-(--accent-fg)" />
          ) : (
            <Wrench className="w-4 h-4 text-garage-text-muted" />
          )}
          <span className="text-sm text-garage-text font-medium truncate">
            {item.description || t('lineItemEditor.misc.lineItem', { number: index + 1 })}
          </span>
          {item.is_inspection && (
            <span className="px-2 py-0.5 text-xs bg-primary/20 text-(--accent-fg) rounded">{t('lineItemEditor.misc.inspectionBadge')}</span>
          )}
          {item.category && (
            <span className="px-2 py-0.5 text-xs bg-garage-bg text-garage-text-muted rounded">{item.category}</span>
          )}
        </div>

        {(item.cost ?? 0) + partsCost > 0 && (
          <span className="text-sm text-garage-text-muted">{formatCurrency((item.cost ?? 0) + partsCost)}</span>
        )}

        <button
          type="button"
          onClick={() => onRemove(index)}
          disabled={disabled}
          className="p-1 text-danger hover:bg-danger/10 rounded disabled:opacity-50"
          title={t('lineItemEditor.misc.removeLineItem')}
        >
          <Trash2 className="w-4 h-4" />
        </button>
      </div>

      {/* Content */}
      {expanded && (
        <div className="p-4 space-y-4">
          {/* Category and Description */}
          <div className="grid grid-cols-1 md:grid-cols-4 gap-4">
            <div>
              <label className="block text-sm font-medium text-garage-text mb-1">
                {t('lineItemEditor.misc.categoryLabel')}
              </label>
              <Select
                value={item.category}
                onChange={(e) => onChange(index, 'category', e.target.value)}
                disabled={disabled}
                placeholder={t('lineItemEditor.misc.selectPlaceholder')}
                options={categories.map((cat) => ({ value: cat, label: cat }))}
              />
            </div>

            <div ref={descriptionWrapRef} className="md:col-span-2 relative">
              <label htmlFor={`line-item-${index}-description`} className="block text-sm font-medium text-garage-text mb-1">
                {t('lineItemEditor.misc.descriptionLabel')} <span className="text-danger">*</span>
              </label>
              <input
                type="text"
                {...descriptionBox.inputProps}
                value={item.description}
                onChange={(e) => {
                  onChange(index, 'description', e.target.value)
                  setShowSuggestions(true)
                }}
                onFocus={() => setShowSuggestions(true)}
                // Tab to another field closes it now (a delay here ate the next Tab). A blur
                // to nowhere, like a tap that lost its mousedown guard, waits for the click.
                onBlur={(e) => {
                  const next = e.relatedTarget
                  if (next instanceof Node && !descriptionWrapRef.current?.contains(next)) setShowSuggestions(false)
                }}
                placeholder={
                  item.category
                    ? t('lineItemEditor.misc.typeOrSelect')
                    : t('lineItemEditor.misc.selectCategoryFirst')
                }
                disabled={disabled}
                autoComplete="off"
                className="w-full px-3 py-2 border border-garage-border rounded-md focus:outline-none focus:ring-2 focus:ring-primary bg-garage-bg text-garage-text"
              />
              {/* Service suggestions dropdown */}
              {descriptionBox.expanded && (
                <div
                  {...descriptionBox.listProps}
                  className="absolute z-10 w-full mt-1 bg-garage-surface border border-garage-border rounded-md shadow-lg max-h-48 overflow-y-auto"
                >
                  {visibleSuggestions.map((suggestion, i) => (
                    <div
                      key={suggestion.text}
                      {...descriptionBox.optionProps(i)}
                      className={`w-full flex items-center gap-2 text-left px-3 py-2 text-sm text-garage-text cursor-pointer hover:bg-primary/10 transition-colors ${
                        i === descriptionBox.activeIndex ? 'bg-primary/10' : ''
                      }`}
                    >
                      {/* Says why your own text is in the list. Decorative, the row reads the same. */}
                      {suggestion.remembered && (
                        <History className="w-3.5 h-3.5 shrink-0 text-garage-text-muted" aria-hidden="true" />
                      )}
                      {suggestion.text}
                    </div>
                  ))}
                </div>
              )}
              <div role="status" className="sr-only">
                {descriptionBox.expanded ? t('common:combobox.results', { count: visibleSuggestions.length }) : ''}
              </div>
            </div>

            <div>
              <label htmlFor={`line-item-${index}-cost`} className="block text-sm font-medium text-garage-text mb-1">
                {t('lineItemEditor.costPartsLabor')}
              </label>
              <CurrencyInput
                id={`line-item-${index}-cost`}
                value={costText}
                onChange={(e) => {
                  setCostText(e.target.value)
                  onChange(index, 'cost', readTypedNumber(e.target.value))
                }}
                placeholder="0.00"
                disabled={disabled}
                parsedOnChange
              />
              {partsCost > 0 && (
                <p className="text-xs text-garage-text-muted mt-1">
                  {t('lineItemEditor.suppliesCost', { amount: formatCurrency(partsCost) })}
                  {partsEstimated && <Badge tone="muted" className="ml-2">{t('common:supplies.estimated')}</Badge>}
                </p>
              )}
            </div>
          </div>

          {/* Inspection, recall and warranty are independent flags (D14). Turning one
              off drops what hangs off it: the result, or the link (D8, D2). */}
          <div role="group" aria-labelledby={`item-kind-label-${index}`} className="flex flex-wrap items-center gap-2">
            <span id={`item-kind-label-${index}`} className="text-sm font-medium text-garage-text">
              {t('lineItemEditor.misc.markAs')}
            </span>
            <Chip
              id={`inspection-${index}`}
              selected={item.is_inspection}
              disabled={disabled}
              onClick={() => {
                onChange(index, 'is_inspection', !item.is_inspection)
                if (item.is_inspection) {
                  onChange(index, 'inspection_result', '')
                  onChange(index, 'inspection_severity', '')
                }
              }}
            >
              {t('lineItemEditor.misc.inspectionChip')}
            </Chip>
            <Chip
              id={`recall-${index}`}
              selected={item.is_recall}
              disabled={disabled}
              onClick={() => {
                onChange(index, 'is_recall', !item.is_recall)
                if (item.is_recall) onChange(index, 'recall_id', null)
              }}
            >
              {t('lineItemEditor.misc.recallChip')}
            </Chip>
            <Chip
              id={`warranty-${index}`}
              selected={item.is_warranty}
              disabled={disabled}
              onClick={() => {
                onChange(index, 'is_warranty', !item.is_warranty)
                if (item.is_warranty) onChange(index, 'warranty_id', null)
              }}
            >
              {t('lineItemEditor.misc.warrantyChip')}
            </Chip>
          </div>

          {/* Inspection result (if inspection) */}
          {item.is_inspection && (
            <InspectionResult
              result={item.inspection_result}
              severity={item.inspection_severity}
              onResultChange={(val) => onChange(index, 'inspection_result', val)}
              onSeverityChange={(val) => onChange(index, 'inspection_severity', val)}
              disabled={disabled}
            />
          )}

          {item.is_recall && (
            <div>
              <label htmlFor={`recall-pick-${index}`} className="block text-sm font-medium text-garage-text mb-1">
                {t('lineItemEditor.misc.pickRecall')}
              </label>
              <Select
                id={`recall-pick-${index}`}
                value={item.recall_id == null ? '' : String(item.recall_id)}
                onChange={(e) => onChange(index, 'recall_id', e.target.value ? Number(e.target.value) : null)}
                disabled={disabled}
                placeholder={t('lineItemEditor.misc.noSpecificRecall')}
                options={recallOptions}
              />
            </div>
          )}

          {item.is_warranty && (
            <div>
              <label htmlFor={`warranty-pick-${index}`} className="block text-sm font-medium text-garage-text mb-1">
                {t('lineItemEditor.misc.pickWarranty')}
              </label>
              <Select
                id={`warranty-pick-${index}`}
                value={item.warranty_id == null ? '' : String(item.warranty_id)}
                onChange={(e) => onChange(index, 'warranty_id', e.target.value ? Number(e.target.value) : null)}
                disabled={disabled}
                placeholder={t('lineItemEditor.misc.noSpecificWarranty')}
                options={warrantyOptions}
              />
            </div>
          )}

          {/* Triggered by inspection (for repair items) — uses refId instead of array index */}
          {!item.is_inspection && failedInspections.length > 0 && (
            <div>
              <label className="block text-sm font-medium text-garage-text mb-1">
                {t('lineItemEditor.misc.triggeredByFailedInspection')}
              </label>
              <Select
                value={item.triggered_by_inspection_id ?? ''}
                onChange={(e) =>
                  onChange(index, 'triggered_by_inspection_id', e.target.value ? parseInt(e.target.value) : undefined)
                }
                disabled={disabled}
                placeholder={t('lineItemEditor.misc.notTriggeredByInspection')}
                options={failedInspections.map((inspection) => ({
                  value: String(inspection.refId),
                  label: inspection.description,
                }))}
              />
            </div>
          )}

          {/* Notes */}
          <div>
            <label className="block text-sm font-medium text-garage-text mb-1">{t('lineItemEditor.notes')}</label>
            <textarea
              value={item.notes}
              onChange={(e) => onChange(index, 'notes', e.target.value)}
              placeholder={t('lineItemEditor.misc.notesPlaceholder')}
              rows={2}
              disabled={disabled}
              className="w-full px-3 py-2 border border-garage-border rounded-md focus:outline-none focus:ring-2 focus:ring-primary bg-garage-bg text-garage-text"
            />
          </div>

          {/* Supplies used — consume-picker so supply cost rolls into this repair */}
          <div className="border-t border-garage-border pt-4">
            <SupplyUsedPicker
              vin={vin}
              supplies={supplies}
              unitsBySupplyId={unitsBySupplyId}
              value={item.supplies_used ?? []}
              onChange={(next) => onChange(index, 'supplies_used', next)}
              disabled={disabled}
            />
          </div>

          {/* Maintenance type: what this work IS, so it matches the vehicle's
              maintenance rules by code rather than by wording. Blank lets the
              backend classify the description (conservatively). */}
          <div className="border-t border-garage-border pt-4">
            <label htmlFor={`maintenance-type-${index}`} className="block text-xs font-medium text-garage-text mb-1">
              {t('lineItemEditor.misc.maintenanceType')}
            </label>
            <MaintenanceTypeSelect
              id={`maintenance-type-${index}`}
              value={item.maintenance_type}
              onChange={(code) => onChange(index, 'maintenance_type', code)}
              disabled={disabled}
            />
          </div>

          {/* Reminder toggle — only for new items */}
          {isNewItem ? (
            <div className="border-t border-garage-border pt-4">
              <div className="flex items-center gap-2">
                <input
                  type="checkbox"
                  id={`reminder-${index}`}
                  checked={item.reminderDraft?.enabled ?? false}
                  onChange={(e) => handleReminderToggle(e.target.checked)}
                  disabled={disabled}
                  className="w-4 h-4 accent-(--accent-solid) focus:ring-2 focus:ring-primary border-garage-border rounded"
                />
                <Bell className="w-4 h-4 text-garage-text-muted" />
                <label htmlFor={`reminder-${index}`} className="text-sm text-garage-text">
                  {t('lineItemEditor.misc.setReminder')}
                </label>
              </div>

              {item.reminderDraft?.enabled && (
                <div className="mt-3 ml-6 space-y-3 p-3 bg-garage-bg rounded-md border border-garage-border">
                  <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                    <div>
                      <label htmlFor={`reminder-title-${index}`} className="block text-xs font-medium text-garage-text mb-1">
                        {t('lineItemEditor.misc.reminderTitle')}
                      </label>
                      <input
                        id={`reminder-title-${index}`}
                        type="text"
                        value={item.reminderDraft.title}
                        onChange={(e) => handleReminderFieldChange('title', e.target.value)}
                        disabled={disabled}
                        className="w-full px-2 py-1.5 text-sm border border-garage-border rounded-md focus:outline-none focus:ring-2 focus:ring-primary bg-garage-surface text-garage-text"
                      />
                    </div>
                    <div>
                      <label htmlFor={`reminder-mode-${index}`} className="block text-xs font-medium text-garage-text mb-1">
                        {t('lineItemEditor.misc.reminderMode')}
                      </label>
                      <Select
                        id={`reminder-mode-${index}`}
                        value={item.reminderDraft.mode}
                        onChange={(e) => handleReminderFieldChange('mode', e.target.value as ReminderDraftMode)}
                        disabled={disabled}
                        options={[
                          { value: 'recurring', label: t('lineItemEditor.misc.reminderModeRecurring') },
                          { value: 'once', label: t('lineItemEditor.misc.reminderModeOnce') },
                        ]}
                      />
                    </div>
                  </div>
                  {item.reminderDraft.mode === 'once' ? (
                    <div>
                      <label htmlFor={`reminder-date-${index}`} className="block text-xs font-medium text-garage-text mb-1">
                        {t('lineItemEditor.misc.dueDate')}
                      </label>
                      <input
                        id={`reminder-date-${index}`}
                        type="date"
                        value={item.reminderDraft.due_date ?? ''}
                        onChange={(e) => handleReminderFieldChange('due_date', e.target.value || undefined)}
                        disabled={disabled}
                        className="w-full px-2 py-1.5 text-sm border border-garage-border rounded-md focus:outline-none focus:ring-2 focus:ring-primary bg-garage-surface text-garage-text"
                      />
                    </div>
                  ) : (
                    <>
                      <RecurrenceFields
                        idPrefix={`line-item-${index}`}
                        value={item.reminderDraft.recurrence}
                        onChange={handleRecurrenceChange}
                        tracksDistance
                        tracksHours={tracksHours}
                        disabled={disabled}
                      />
                      <p className="text-xs text-garage-text-muted">
                        {t('lineItemEditor.misc.reminderRecurringHelp')}
                      </p>
                    </>
                  )}
                </div>
              )}
            </div>
          ) : (
            <p className="text-xs text-garage-text-muted border-t border-garage-border pt-3">
              {t('lineItemEditor.misc.manageRemindersHint')}
            </p>
          )}
        </div>
      )}
    </div>
  )
}
