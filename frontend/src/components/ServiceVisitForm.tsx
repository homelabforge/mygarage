import { useState, useMemo, useRef, useEffect, type SyntheticEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { Save, Plus, AlertTriangle, Paperclip } from 'lucide-react'
import FormModalWrapper from './FormModalWrapper'
import { toast } from 'sonner'
import type { ServiceVisit, ServiceLineItem, ServiceVisitCreate, ServiceVisitUpdate, ServiceVisitFormData, ServiceVisitFormLineItem, ServiceLineItemCreate, ServiceLineItemUpdate, ServiceCategory, SupplyUsedEntry } from '../types/serviceVisit'
import { reminderDraftToCreate } from '../types/reminder'
import type { Vehicle, VehicleType } from '../types/vehicle'
import { NON_MOTORIZED_TYPES } from '../schemas/vehicle'
import type { Supply } from '../types/supplies'
import type { Recall } from '../types/recall'
import type { WarrantyRecord } from '../types/warranty'
import { SERVICE_CATEGORIES } from '../schemas/serviceVisit'
import { MONEY_MAX } from '../schemas/shared'
import VendorSearch from './VendorSearch'
import LineItemEditor from './LineItemEditor'
import RecordAttachmentUpload from './RecordAttachmentUpload'
import RecordAttachmentList from './RecordAttachmentList'
import PendingAttachments from './PendingAttachments'
import { uploadPendingAttachments, type PendingFile } from '../utils/attachmentFile'
import ServiceInvoiceReader from './ServiceInvoiceReader'
import type { ServiceInvoiceReadResponse } from '../services/serviceInvoiceService'
import { useAiDocumentReading } from '../hooks/queries/useAiDocumentReading'
import { useCreateServiceVisit, useServiceDescriptions, useUpdateServiceVisit } from '../hooks/queries/useServiceVisits'
import { useSupplies } from '../hooks/queries/useSupplies'
import { useRecallRecords } from '../hooks/queries/useRecallRecords'
import { useWarrantyRecords } from '../hooks/queries/useWarrantyRecords'
import { useUnitPreference } from '../hooks/useUnitPreference'
import { useUnitFormat } from '../hooks/useUnitFormat'
import { useLatestMileage } from '../hooks/useLatestMileage'
import { canonicalFromTypedUnitField, seedUnitField, type UnitFieldOrigin } from '../utils/unitFormat'
import { readTextWith, readTypedNumber, toInputText, toPaddedInputText } from '../utils/decimalInput'
import { movedTexts, useMarkCarry } from '@/hooks/useMarkCarry'
import { readNumber } from '../utils/decimalSafe'
import { supplyDisplayUnit, toCanonical, toDisplay, type SupplyUnit } from '../utils/supplyUnits'
import { estimateUsageCost } from '../utils/supplyUsageCost'
import { getUsageTracking } from '../utils/usageTracking'
import api from '../services/api'
import { actionErrorMessage, getActionErrorMessage } from '../utils/httpErrorHandler'
import { applyControlledFieldErrors, withoutFieldError } from '../utils/apiFormErrors'
import { Badge, Button, Chip, Field, Input, NumberInput, Textarea, Mono, type SelectOption } from './ui'
import CurrencyInput from './common/CurrencyInput'
import { formatCurrency, formatCurrencyZero } from '../utils/formatUtils'
import { useCurrencyPreference } from '../hooks/useCurrencyPreference'
import { useCurrencyDigits } from '../hooks/useCurrencyDigits'
import { formatDateForInput } from '@/utils/dateUtils'
import { withUnitSession } from '../contexts/UnitSession'

// Shared by the edit-hydration effect (canonical -> display, via toDisplay),
// the parts estimate and mapSuppliesUsedForSubmit (display -> canonical, via
// toCanonical): same shape, same "drop what can't be resolved" fallback. The
// map comes from the unfiltered list (archived and every vehicle's), so a repin
// can't cause a miss: a miss is a supply missing from that list, like one
// hard-deleted (delete_supply only allows that with zero usage history).
// Dropping it quietly beats a units helper that also owns user-facing warnings.
function convertSupplyUsages(
  usages: { supply_id: number; quantity: number | string }[],
  unitsBySupplyId: Map<number, SupplyUnit>,
  convert: (value: number, unit: SupplyUnit) => number,
): SupplyUsedEntry[] {
  return usages.reduce<SupplyUsedEntry[]>((acc, usage) => {
    const unit = unitsBySupplyId.get(usage.supply_id)
    if (unit === undefined) return acc
    acc.push({ supply_id: usage.supply_id, quantity: convert(Number(usage.quantity), unit) })
    return acc
  }, [])
}

interface ServiceVisitFormProps {
  vin: string
  /** Null is a stored type the app doesn't know; it counts as motorized. */
  vehicleType?: VehicleType | null
  visit?: ServiceVisit
  onClose: () => void
  onSuccess: () => void
}

// The caller picks the category: Maintenance for a new visit's first line, the one above's for an
// added line, blank for an invoice's lines so they follow the visit. Saved lines skip this and keep theirs.
const createEmptyLineItem = (
  tempId: number,
  category: ServiceVisitFormLineItem['category']
): ServiceVisitFormLineItem => ({
  tempId,
  description: '',
  category,
  maintenance_type: undefined,
  cost: undefined,
  notes: '',
  is_inspection: false,
  inspection_result: '',
  inspection_severity: '',
  triggered_by_inspection_id: undefined,
  is_recall: false,
  recall_id: null,
  is_warranty: false,
  warranty_id: null,
  supplies_used: [],
})

const NON_MOTORIZED: readonly string[] = NON_MOTORIZED_TYPES

/** The visit's own number boxes, each held as typed text. */
type NumericVisitField = 'odometer_km' | 'engine_hours' | 'tax_amount' | 'shop_supplies' | 'misc_fees'

/** The visit's paperwork refs. Each one sits behind a chip, off until it has a value. */
type RefField = 'insurance_claim_number' | 'invoice_number' | 'po_number' | 'work_order_number'

/** The visit fields a read invoice can fill. */
type ReadField = 'date' | 'vendor_id' | 'odometer_km' | 'engine_hours' | 'tax_amount' | 'misc_fees' | 'invoice_number' | 'notes'

/**
 * What one read invoice changed, so the next read can replace it: the line
 * items it added, and each field it set with what that field held before.
 */
interface InvoiceRead {
  tempIds: Set<number | undefined>
  before: Partial<Pick<ServiceVisitFormData, ReadField>>
  /** The number boxes' text before it, for the boxes it set. */
  text: Partial<Record<NumericVisitField, string>>
  /** The odometer's origin before it, when it set the odometer. */
  origin?: UnitFieldOrigin
  /** Whether the invoice number's chip was on before it, when it filled the number. */
  invoiceRefOn?: boolean
  file: File
}

/** Chip order, and the id each ref's input keeps for tests and labels. */
const REF_FIELDS: readonly { field: RefField; id: string }[] = [
  { field: 'insurance_claim_number', id: 'insurance-claim' },
  { field: 'invoice_number', id: 'invoice-number' },
  { field: 'po_number', id: 'po-number' },
  { field: 'work_order_number', id: 'work-order-number' },
]

/** The API's cap. It strips first, so padding doesn't count. */
const REF_MAX_LENGTH = 50

const isRefField = (field: string): field is RefField => REF_FIELDS.some((ref) => ref.field === field)

/**
 * Whether a line on this visit may link the recall. An open or hand-resolved
 * recall nobody links is free, and so is one a line of this same visit holds,
 * so a link can move between lines in one save. One fixed on another visit isn't.
 */
const recallIsFree = (recall: Recall, visitId: number | undefined): boolean =>
  recall.linked_visit == null || recall.linked_visit.visit_id === visitId

/**
 * A seeded number as box text, the reader's way. It's only parsed once the user edits it; until then formData keeps the number.
 * Money passes its currency's digits and gets padded to them.
 */
const textOf = (value: number | undefined, digits?: number): string =>
  value == null ? '' : digits === undefined ? toInputText(value) : toPaddedInputText(value, digits)

function ServiceVisitForm({
  vin,
  vehicleType,
  visit,
  onClose,
  onSuccess,
}: ServiceVisitFormProps) {
  const { t } = useTranslation('forms')
  const moneyDigits = useCurrencyDigits()
  const isEdit = !!visit
  // `system` only feeds the supply unit pin below, and only matters there for a
  // supply with no stored unit yet (supplyDisplayUnit's legacy qt/L pick). The
  // odometer reads `u.distance`.
  const { system } = useUnitPreference()
  const u = useUnitFormat()
  const { currencyCode, locale } = useCurrencyPreference()
  const createMutation = useCreateServiceVisit(vin)
  const updateMutation = useUpdateServiceVisit(vin)
  // What the household typed before, per category. Until it lands, or if it
  // fails, each line offers the built-ins only.
  const { data: rememberedDescriptions } = useServiceDescriptions()
  const isMotorized = !vehicleType || !NON_MOTORIZED.includes(vehicleType)
  const { data: currentMileage } = useLatestMileage(vin)
  // Which usage dimension(s) this vehicle tracks, driving the
  // odometer vs. engine-hours field visibility below. Defaults mirror
  // getUsageTracking's own distance-primary default so the form doesn't
  // flash the wrong field before the vehicle fetch resolves. `vehicleType`
  // arrives as a prop (ServiceTab already fetches the vehicle), but
  // usage_unit/secondary_usage_enabled don't. Mirrors FuelRecordForm's own
  // independent `/vehicles/{vin}` fetch rather than threading a
  // new prop through ServiceTab.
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
  const { tracksDistance, tracksHours } = getUsageTracking({
    usage_unit: vehicleUsageUnit,
    secondary_usage_enabled: vehicleSecondaryUsageEnabled,
  })
  const showsOdometer = isMotorized && tracksDistance
  const showsHours = isMotorized && tracksHours
  // UNFILTERED (include archived, NO vin scope): this lookup backs cost-breakdown,
  // edit-hydration and the submit map, all of which must resolve EVERY consumed
  // supply, including one later archived OR repinned to a different vehicle. A
  // vin-scoped fetch here would drop such a usage on hydrate/submit, and the
  // backend's wholesale-replace would then silently delete the historical row.
  // The picker (SupplyUsedPicker) re-applies the vin scope for its ADDABLE options,
  // so only shared/this-vehicle supplies can be newly added.
  const { data: suppliesData, isSuccess: suppliesLoaded, isError: suppliesError } =
    useSupplies(true)
  const supplies = useMemo(() => suppliesData?.supplies ?? [], [suppliesData])
  const suppliesById = useMemo(() => {
    const map = new Map<number, Supply>()
    for (const s of supplies) map.set(s.id, s)
    return map
  }, [supplies])
  // Each supply's unit is pinned the first time this form sees it, so a unit
  // change from another tab can't relabel what's typed. New ids still get in, or
  // a supply created mid-edit drops on submit. It grows during render, as a
  // copy so memos notice, so hydration never reads it empty.
  const [unitsBySupplyId, setUnitsBySupplyId] = useState(() => new Map<number, SupplyUnit>())
  const unseen = supplies.filter((s) => !unitsBySupplyId.has(s.id))
  if (unseen.length > 0) {
    const grown = new Map(unitsBySupplyId)
    for (const s of unseen) grown.set(s.id, supplyDisplayUnit(s, system))
    setUnitsBySupplyId(grown)
  }
  // Every recall (open and resolved) and warranty, for the line items' pickers.
  // Same cache entries as the Recalls and Warranties tabs.
  const { data: recallData } = useRecallRecords(vin)
  const { data: warrantyData } = useWarrantyRecords(vin)
  const recalls = useMemo(() => recallData?.recalls ?? [], [recallData])
  const warranties = useMemo<WarrantyRecord[]>(() => warrantyData ?? [], [warrantyData])
  const [error, setError] = useState<string | null>(null)
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({})
  const [submitting, setSubmitting] = useState(false)
  const [attachmentRefreshKey, setAttachmentRefreshKey] = useState(0)
  const { enabled: aiReadingEnabled } = useAiDocumentReading()
  // Files to attach on save: the invoices the form was read from, in the order
  // read, and any picked on a new visit.
  const [invoiceFiles, setInvoiceFiles] = useState<PendingFile[]>([])
  const [invoiceSummary, setInvoiceSummary] = useState<
    {
      lines: number
      source: string
      total: number | null
      vendorUnknown: string | null
      feeLines: string[]
      fees: number | null
      warnings: string[]
    } | null
  >(null)
  // What the last read changed, so the next one can replace it rather than double the visit.
  const lastReadRef = useRef<InvoiceRead | null>(null)
  // A read after an earlier one waits for "replace" or "add".
  const [pendingRead, setPendingRead] = useState<{ result: ServiceInvoiceReadResponse; file: File } | null>(null)
  // A new visit's first item takes -1 in the initializer below, so the counter
  // starts past it. The initializer can't call assignTempId: that's a ref write in render.
  const nextTempIdRef = useRef(visit ? -1 : -2)

  const assignTempId = () => {
    const id = nextTempIdRef.current
    nextTempIdRef.current--
    return id
  }

  /**
   * The canonical origin of the odometer reading, seeded once.
   *
   * The reading used to be read and written on `useUnitPreference().system`,
   * which follows the VOLUME preference: a `{volume: 'L', distance: 'mi'}`
   * account typed miles into a field labelled `km` and stored them verbatim.
   *
   * The origin is what stops an untouched save from rewriting it: 72420.5 km
   * displays as 45000 mi and 45000 mi converts back to 72420.3 km. Seeded
   * through a lazy `useState` for the same reason `formData` is, and before it,
   * because the form's initial odometer is read out of this origin's display.
   */
  const [odometerOrigin, setOdometerOrigin] = useState<UnitFieldOrigin>(() =>
    seedUnitField(readNumber(visit?.odometer_km), u.distance)
  )

  // Form state
  const [formData, setFormData] = useState<ServiceVisitFormData>(() => {
    const dateStr = formatDateForInput()

    if (visit) {
      return {
        vendor_id: visit.vendor_id ?? undefined,
        date: visit.date.split('T')[0],
        odometer_km: readNumber(odometerOrigin.display),
        // Dimensionless engine-hours reading. NO unit conversion
        // regardless of system, unlike odometer_km above.
        engine_hours: visit.engine_hours != null ? Number(visit.engine_hours) : undefined,
        notes: visit.notes || '',
        insurance_claim_number: visit.insurance_claim_number || '',
        invoice_number: visit.invoice_number || '',
        po_number: visit.po_number || '',
        work_order_number: visit.work_order_number || '',
        tax_amount: visit.tax_amount !== undefined && visit.tax_amount !== null ? Number(visit.tax_amount) : undefined,
        shop_supplies: visit.shop_supplies !== undefined && visit.shop_supplies !== null ? Number(visit.shop_supplies) : undefined,
        misc_fees: visit.misc_fees !== undefined && visit.misc_fees !== null ? Number(visit.misc_fees) : undefined,
        line_items: visit.line_items.map((item) => ({
          id: item.id,
          tempId: undefined,
          description: item.description,
          category: (item.category as ServiceCategory) || '',
          cost: item.cost !== undefined && item.cost !== null ? Number(item.cost) : undefined,
          maintenance_type: item.maintenance_type ?? undefined,
          notes: item.notes || '',
          is_inspection: item.is_inspection,
          inspection_result: item.inspection_result || '',
          inspection_severity: item.inspection_severity || '',
          triggered_by_inspection_id: item.triggered_by_inspection_id ?? undefined,
          is_recall: item.is_recall,
          recall_id: item.recall_id ?? null,
          is_warranty: item.is_warranty,
          warranty_id: item.warranty_id ?? null,
          // Hydrated from visit.line_items[*].supply_usages once the supplies
          // list loads (see the hydration effect below). supply_usages carries
          // canonical quantities and needs each supply's pinned unit to convert.
          supplies_used: [],
        })),
      }
    }

    const initialLineItem = createEmptyLineItem(-1, 'Maintenance')

    return {
      vendor_id: undefined,
      date: dateStr,
      odometer_km: undefined,
      engine_hours: undefined,
      notes: '',
      insurance_claim_number: '',
      invoice_number: '',
      po_number: '',
      work_order_number: '',
      tax_amount: undefined,
      shop_supplies: undefined,
      misc_fees: undefined,
      line_items: [initialLineItem],
    }
  })

  // What the user typed in each number box. formData holds the number it reads
  // as (NaN when it doesn't), which validateFields refuses on the field.
  const [numberText, setNumberText] = useState<Record<NumericVisitField, string>>(() => ({
    odometer_km: odometerOrigin.display,
    engine_hours: textOf(formData.engine_hours),
    tax_amount: textOf(formData.tax_amount, moneyDigits),
    shop_supplies: textOf(formData.shop_supplies, moneyDigits),
    misc_fees: textOf(formData.misc_fees, moneyDigits),
  }))

  // A ref's chip starts on when there's something stored. `refsTouched` marks a
  // chip the user flipped, so an edit only sends refs it showed at some point.
  const [refsOn, setRefsOn] = useState<Record<RefField, boolean>>(() => ({
    insurance_claim_number: !!formData.insurance_claim_number,
    invoice_number: !!formData.invoice_number,
    po_number: !!formData.po_number,
    work_order_number: !!formData.work_order_number,
  }))
  const [refsTouched, setRefsTouched] = useState<Partial<Record<RefField, true>>>({})

  const refText: Record<RefField, { label: string; placeholder: string; tooLong: string }> = {
    insurance_claim_number: {
      label: t('service.refs.insuranceClaim'),
      placeholder: t('service.refs.insuranceClaimPlaceholder'),
      tooLong: t('common:validation.serviceVisit.insuranceClaimNumberTooLong'),
    },
    invoice_number: {
      label: t('service.refs.invoice'),
      placeholder: t('service.refs.invoicePlaceholder'),
      tooLong: t('common:validation.serviceVisit.invoiceNumberTooLong'),
    },
    po_number: {
      label: t('service.refs.po'),
      placeholder: t('service.refs.poPlaceholder'),
      tooLong: t('common:validation.serviceVisit.poNumberTooLong'),
    },
    work_order_number: {
      label: t('service.refs.workOrder'),
      placeholder: t('service.refs.workOrderPlaceholder'),
      tooLong: t('common:validation.serviceVisit.workOrderNumberTooLong'),
    },
  }

  const toggleRef = (field: RefField): void => {
    setRefsOn((prev) => ({ ...prev, [field]: !prev[field] }))
    setRefsTouched((prev) => ({ ...prev, [field]: true }))
    setFieldErrors((prev) => withoutFieldError(prev, field))
  }

  // Its text while the chip is on; turning the chip off clears it.
  const refValue = (field: RefField): string | null => (refsOn[field] ? formData[field] || null : null)

  // Hydrate supplies_used from visit.line_items[*].supply_usages once the
  // supplies list has loaded. This can't happen in the formData initializer
  // above because useSupplies() resolves asynchronously and supply_usages
  // carries canonical quantities. Converting to display needs each supply's
  // pinned unit, which only exists once the loaded list has filled the pin.
  //
  // MANDATORY: the backend replaces a line item's usages with whatever
  // supplies_used is submitted (diffed by supply_id). If this hydration is
  // skipped, editing any field on an existing visit silently wipes its
  // logged supply usages on save.
  const suppliesHydratedRef = useRef(false)
  const [editHydrated, setEditHydrated] = useState(false)
  useEffect(() => {
    if (!isEdit || !visit || suppliesHydratedRef.current || !suppliesLoaded) return
    suppliesHydratedRef.current = true
    setFormData((prev) => ({
      ...prev,
      line_items: prev.line_items.map((item) => {
        const responseItem = visit.line_items.find((li) => li.id === item.id)
        const usages = responseItem?.supply_usages
        if (!usages || usages.length === 0) return item
        return { ...item, supplies_used: convertSupplyUsages(usages, unitsBySupplyId, toDisplay) }
      }),
    }))
    setEditHydrated(true)
  }, [isEdit, visit, suppliesLoaded, unitsBySupplyId])

  // Calculate subtotal and total cost
  const subtotal = useMemo(() => {
    return formData.line_items.reduce((sum, item) => sum + (item.cost || 0), 0)
  }, [formData.line_items])

  // A date change can re-price any saved usage, frozen ones too (#307), so
  // while it differs from the stored date every saved usage is an estimate.
  const dateChanged = visit != null && formData.date !== visit.date.split('T')[0]

  // What each item's supplies will cost once saved, priced the way the server
  // prices them: a saved usage keeps its stored cost, and only one with no
  // cost yet takes the current average (#301). Backfills are kept apart: the
  // server drops them all when they'd take the total past the money column.
  // The server prices as of the visit date, so what it may still move is
  // marked estimated (#307).
  const partsEstimate = useMemo(() => {
    let unpriced = false
    let hasBackfill = false
    const items: { edit: number; backfill: number; editEstimated: boolean; backfillEstimated: boolean }[] = []
    for (const item of formData.line_items) {
      const saved = item.id != null
        ? visit?.line_items.find((li) => li.id === item.id)?.supply_usages ?? []
        : []
      let edit = 0
      let backfill = 0
      let editEstimated = false
      let backfillEstimated = false
      // Same conversion as submit, so the estimate prices exactly what gets sent.
      for (const usage of convertSupplyUsages(item.supplies_used ?? [], unitsBySupplyId, toCanonical)) {
        const estimate = estimateUsageCost(
          usage.quantity,
          saved.find((u) => u.supply_id === usage.supply_id),
          suppliesById.get(usage.supply_id)?.avg_unit_cost,
          { dateChanged },
        )
        if (estimate.backfill) {
          backfill += estimate.cost
          backfillEstimated ||= estimate.estimated
          hasBackfill = true
        } else {
          edit += estimate.cost
          editEstimated ||= estimate.estimated
        }
        unpriced ||= estimate.unpriced
      }
      items.push({ edit, backfill, editEstimated, backfillEstimated })
    }
    return { items, unpriced, hasBackfill }
  }, [formData.line_items, suppliesById, unitsBySupplyId, visit, dateChanged])

  const { partsByItem, partsEstimatedByItem, partsSupplies, partsUnpriced, partsEstimated, totalCost } = useMemo(() => {
    const fees = (formData.tax_amount || 0) + (formData.shop_supplies || 0) + (formData.misc_fees || 0)
    const edited = subtotal + fees + partsEstimate.items.reduce((sum, i) => sum + i.edit, 0)
    const backfills = partsEstimate.items.reduce((sum, i) => sum + i.backfill, 0)
    // Past the column the save keeps the edit and leaves every backfill unpriced.
    const fits = edited + backfills <= MONEY_MAX
    const partsByItem = partsEstimate.items.map((i) => i.edit + (fits ? i.backfill : 0))
    // Only what's in the total counts; a dropped backfill is unpriced instead.
    const partsEstimatedByItem = partsEstimate.items.map((i) => i.editEstimated || (fits && i.backfillEstimated))
    return {
      partsByItem,
      partsEstimatedByItem,
      partsSupplies: partsByItem.reduce((sum, cost) => sum + cost, 0),
      partsUnpriced: partsEstimate.unpriced || (!fits && partsEstimate.hasBackfill),
      partsEstimated: partsEstimatedByItem.some(Boolean),
      totalCost: edited + (fits ? backfills : 0),
    }
  }, [subtotal, formData.tax_amount, formData.shop_supplies, formData.misc_fees, partsEstimate])

  // Get failed inspections from current line items (for linking repairs)
  // Use tempId or id as the identifier, NOT array index
  const failedInspections = useMemo(() => {
    return formData.line_items
      .map((item) => ({
        refId: item.id ?? item.tempId ?? 0,
        description: item.description,
        failed: item.is_inspection && (item.inspection_result === 'failed' || item.inspection_result === 'needs_attention'),
      }))
      .filter((item) => item.failed)
  }, [formData.line_items])

  const recallLabel = (campaign: string | null | undefined, component: string | null | undefined): string =>
    [campaign, component].filter(Boolean).join(' · ') || t('vehicles:recallList.unnamed')
  const warrantyLabel = (type: string, provider: string | null | undefined): string =>
    provider ? `${type} (${provider})` : type

  // The stored line this form line edits, for its saved recall and warranty summaries.
  const storedItem = (index: number): ServiceLineItem | undefined => {
    const id = formData.line_items[index]?.id
    return id == null ? undefined : visit?.line_items.find((li) => li.id === id)
  }

  // A recall can only be on one line, so each line's list leaves out the
  // ones the other lines picked, but always keeps its own. While the list is
  // loading (or failed) the stored link comes from the visit's own summary, so
  // the select never reads "No specific recall" over a link it still sends.
  const recallOptionsFor = (index: number): SelectOption[] => {
    const own = formData.line_items[index]?.recall_id ?? null
    const taken = new Set(
      formData.line_items
        .filter((other, i) => i !== index && other.is_recall && other.recall_id != null)
        .map((other) => other.recall_id),
    )
    const options = recalls
      .filter((r) => r.id === own || (!taken.has(r.id) && recallIsFree(r, visit?.id)))
      .map((r) => ({ value: String(r.id), label: recallLabel(r.nhtsa_campaign_number || r.external_id, r.component) }))
    const summary = storedItem(index)?.recall_summary
    if (own != null && summary?.id === own && !options.some((o) => o.value === String(own))) {
      options.unshift({ value: String(own), label: recallLabel(summary.campaign, summary.component) })
    }
    return options
  }

  // Same for warranties: every one is offered, plus the stored link if the list lacks it.
  const warrantyOptionsFor = (index: number): SelectOption[] => {
    const own = formData.line_items[index]?.warranty_id ?? null
    const options = warranties.map((w) => ({ value: String(w.id), label: warrantyLabel(w.warranty_type, w.provider) }))
    const summary = storedItem(index)?.warranty_summary
    if (own != null && summary?.id === own && !options.some((o) => o.value === String(own))) {
      options.unshift({ value: String(own), label: warrantyLabel(summary.warranty_type, summary.provider) })
    }
    return options
  }

  const handleFieldChange = (field: keyof ServiceVisitFormData, value: unknown): void => {
    setFormData((prev) => ({ ...prev, [field]: value }))
    // Form keys and error keys share names, so this clears just the field being edited.
    setFieldErrors((prev) => withoutFieldError(prev, field))
  }

  const handleNumberChange = (field: NumericVisitField, text: string): void => {
    setNumberText((prev) => ({ ...prev, [field]: text }))
    handleFieldChange(field, readTypedNumber(text))
  }

  // A vehicle type that isn't motorized, or one that stops tracking distance or
  // hours, hides the odometer and hour meter but keeps their text here. So every
  // box's text moves to the new mark, and a number that reads differently now gets
  // read again, like a box on screen. The last invoice read holds the text and
  // number from before it for Replace to put back, so those move the same way.
  useMarkCarry((move, mark, before) => {
    setNumberText((prev) => movedTexts(prev, move))
    for (const field of Object.keys(numberText) as NumericVisitField[]) {
      const moved = move(numberText[field])
      if (!Object.is(readTextWith(moved, mark), readTextWith(numberText[field], before))) {
        handleFieldChange(field, readTextWith(moved, mark))
      }
    }
    const last = lastReadRef.current
    if (!last) return
    const numbers = { ...last.before }
    for (const [field, text] of Object.entries(last.text) as [NumericVisitField & ReadField, string][]) {
      const moved = move(text)
      if (!Object.is(readTextWith(moved, mark), readTextWith(text, before))) numbers[field] = readTextWith(moved, mark)
    }
    lastReadRef.current = { ...last, before: numbers, text: movedTexts(last.text, move) }
  })

  // A repair can only link to an inspection, so links to `ref` go with it.
  const withoutLinksTo = (items: ServiceVisitFormLineItem[], ref: number | undefined): ServiceVisitFormLineItem[] =>
    ref === undefined
      ? items
      : items.map((item) =>
        item.triggered_by_inspection_id === ref ? { ...item, triggered_by_inspection_id: undefined } : item
      )

  const handleLineItemChange = (index: number, field: keyof ServiceVisitFormLineItem, value: unknown): void => {
    setFormData((prev) => {
      const changed = prev.line_items.map((item, i) => (i === index ? { ...item, [field]: value } : item))
      const target = prev.line_items[index]
      // Unticked, it's not an inspection any more, so its repairs lose the link.
      const unticked = field === 'is_inspection' && !value
      return {
        ...prev,
        line_items: unticked ? withoutLinksTo(changed, target.id ?? target.tempId) : changed,
      }
    })
  }

  const handleAddLineItem = () => {
    const tempId = assignTempId()
    setFormData((prev) => {
      // Copies the last line, blank too. A saved visit can load with no lines; then it's blank and follows the visit.
      const above = prev.line_items.at(-1)
      return {
        ...prev,
        line_items: [...prev.line_items, createEmptyLineItem(tempId, above ? above.category : '')],
      }
    })
  }

  const handleRemoveLineItem = (index: number) => {
    if (formData.line_items.length <= 1) {
      toast.error(t('service.atLeastOneLineItem'))
      return
    }
    // Links to a removed item go too, or a save sends a temp id that names nothing.
    setFormData((prev) => {
      const removed = prev.line_items[index]
      return {
        ...prev,
        line_items: withoutLinksTo(
          prev.line_items.filter((_, i) => i !== index),
          removed.id ?? removed.tempId
        ),
      }
    })
  }

  const handleAddRepairFromInspection = (inspectionIndex: number) => {
    const inspection = formData.line_items[inspectionIndex]
    const tempId = assignTempId()
    const repairItem = createEmptyLineItem(tempId, inspection.category)
    repairItem.description = `Repair: ${inspection.description}`
    // Reference by id if saved, tempId if unsaved
    repairItem.triggered_by_inspection_id = inspection.id ?? inspection.tempId
    setFormData((prev) => ({
      ...prev,
      line_items: [...prev.line_items, repairItem],
    }))
  }

  /**
   * A read invoice arrived. After an earlier read, the person says whether
   * this one replaces it (a better read of the same invoice) or adds to it
   * (the next page); the first read just fills the form.
   */
  const invoiceNotAttachable = (name: string): string => t('service.invoiceNotAttachable', { name })

  const handleInvoiceRead = (result: ServiceInvoiceReadResponse, file: File): void => {
    if (lastReadRef.current) {
      setPendingRead({ result, file })
    } else {
      applyInvoice(result, file, false)
    }
  }

  const answerPendingRead = (replace: boolean): void => {
    if (pendingRead) applyInvoice(pendingRead.result, pendingRead.file, replace)
    setPendingRead(null)
  }

  /**
   * Fill the form from a read invoice. Lines nobody has typed into are
   * replaced; lines that hold something are kept and the invoice's follow.
   * Onto lines already there (an earlier page, a saved visit), the invoice's
   * tax and fees add to the form's; onto none, they take the form's place.
   * Visit fields are filled where the invoice has a value; notes append; the
   * invoice number only fills an empty box. ``replace`` first undoes the last
   * read: its lines go, every field it set is back to what it held before it
   * (whatever was typed over it since), and its file is no longer attached.
   */
  const applyInvoice = (result: ServiceInvoiceReadResponse, file: File, replace: boolean): void => {
    const { draft } = result
    const num = (v: unknown): number | undefined => {
      const n = readNumber(v as string | number | null | undefined)
      return n == null || Number.isNaN(n) ? undefined : n
    }
    const last = replace ? lastReadRef.current : null
    // The form as it was before the read this one replaces.
    const base: ServiceVisitFormData = { ...formData, ...last?.before }
    const baseText = { ...numberText, ...last?.text }
    const baseOrigin = last?.origin ?? odometerOrigin
    const baseRefOn = last?.invoiceRefOn ?? refsOn.invoice_number
    const read = (draft.line_items ?? []).map((line) => ({
      ...createEmptyLineItem(assignTempId(), ''),
      description: line.description,
      cost: num(line.cost),
      notes: line.notes ?? '',
    }))
    const kept = formData.line_items.filter(
      (item) =>
        !last?.tempIds.has(item.tempId) &&
        (item.id !== undefined || item.description.trim() !== '' || item.cost != null)
    )
    // A visit keeps one line item. On a new visit that's the starting line again, so Maintenance.
    // On an edit it's blank, so it follows the visit's stored category.
    const lineItems =
      kept.length + read.length > 0
        ? [...kept, ...read]
        : [createEmptyLineItem(assignTempId(), isEdit ? '' : 'Maintenance')]
    // Added to what the form has when it has lines, to the cent; else the invoice's own.
    const combine = (before: number | undefined, added: number): number =>
      kept.length > 0 ? Math.round(((num(before) ?? 0) + added) * 100) / 100 : added

    // Only a form that shows the odometer or the hour meter takes the reading.
    const odometerKm = showsOdometer ? num(draft.odometer_km) : undefined
    const hours = showsHours ? num(draft.engine_hours) : undefined
    const tax = num(draft.tax_amount)
    const fees = num(draft.misc_fees)
    // Seeded from the canonical km, so an untouched save stores it exactly.
    const origin = odometerKm !== undefined ? seedUnitField(odometerKm, u.distance) : undefined
    const invoiceNumber = draft.invoice_number?.slice(0, 50)
    // What this read sets, and what each field (and number box) held before it.
    const set: InvoiceRead['before'] = {}
    const before: InvoiceRead['before'] = {}
    const text: InvoiceRead['text'] = {}
    const textBefore: InvoiceRead['text'] = {}
    const put = <K extends ReadField>(key: K, value: ServiceVisitFormData[K]): void => {
      set[key] = value
      before[key] = base[key]
    }
    const putNumber = (key: ReadField & NumericVisitField, value: number | undefined, shown = textOf(value)): void => {
      put(key, value)
      text[key] = shown
      textBefore[key] = baseText[key]
    }
    const putMoney = (key: 'tax_amount' | 'misc_fees', value: number): void => putNumber(key, value, textOf(value, moneyDigits))
    if (draft.date) put('date', draft.date)
    if (draft.vendor_id != null) put('vendor_id', draft.vendor_id)
    if (origin) putNumber('odometer_km', readTypedNumber(origin.display), origin.display)
    if (hours !== undefined) putNumber('engine_hours', hours)
    if (tax !== undefined) putMoney('tax_amount', combine(base.tax_amount, tax))
    if (fees !== undefined) putMoney('misc_fees', combine(base.misc_fees, fees))
    if (invoiceNumber && !base.invoice_number) put('invoice_number', invoiceNumber)
    if (draft.notes && !base.notes.includes(draft.notes)) {
      put('notes', [base.notes.trim(), draft.notes].filter(Boolean).join('\n'))
    }

    setFormData((prev) => ({ ...prev, ...last?.before, ...set, line_items: lineItems }))
    setNumberText((prev) => ({ ...prev, ...last?.text, ...text }))
    const nextOrigin = origin ?? last?.origin
    if (nextOrigin) setOdometerOrigin(nextOrigin)
    const restoreRefOn = last?.invoiceRefOn
    if (set.invoice_number) {
      setRefsOn((prev) => ({ ...prev, invoice_number: true }))
      setRefsTouched((prev) => ({ ...prev, invoice_number: true }))
    } else if (restoreRefOn !== undefined) {
      setRefsOn((prev) => ({ ...prev, invoice_number: restoreRefOn }))
    }
    const attachable = result.attachable ?? false
    setInvoiceFiles((prev) => [
      ...prev.filter((entry) => entry.file !== last?.file),
      { file, attachable, attach: true },
    ])
    // The row says so too, but it can sit out of sight on a phone.
    if (!attachable) toast.warning(invoiceNotAttachable(file.name))

    lastReadRef.current = {
      tempIds: new Set(read.map((item) => item.tempId)),
      before,
      text: textBefore,
      origin: origin ? baseOrigin : undefined,
      invoiceRefOn: set.invoice_number ? baseRefOn : undefined,
      file,
    }

    setFieldErrors({})
    setError(null)
    setInvoiceSummary({
      lines: read.length,
      source: t(
        result.source === 'text'
          ? 'service.invoiceSourceText'
          : result.source === 'ocr'
            ? 'service.invoiceSourceOcr'
            : 'service.invoiceSourceVision'
      ),
      total: num(draft.total) ?? null,
      vendorUnknown: draft.vendor_id == null && draft.vendor_name ? draft.vendor_name : null,
      feeLines: (draft.fee_lines ?? []).map((line) => line.description),
      fees: fees ?? null,
      warnings: result.warnings ?? [],
    })
  }

  // What this same line item has saved for this supply, if it's been saved.
  const savedUsage = (item: ServiceVisitFormLineItem, supplyId: number) =>
    item.id == null
      ? undefined
      : visit?.line_items.find((li) => li.id === item.id)?.supply_usages?.find((su) => su.supply_id === supplyId)

  // A count still at its saved number, the one case the API doesn't recheck.
  const isUnchangedCount = (item: ServiceVisitFormLineItem, supplyId: number, quantity: number): boolean => {
    const saved = savedUsage(item, supplyId)
    return unitsBySupplyId.get(supplyId) === 'count' && saved !== undefined && Number(saved.quantity) === quantity
  }

  // Display -> canonical for the wire payload. An untouched count goes back as
  // the saved string: a JS number drops the last digit of a big 13-place count,
  // and the API would read that as a new fraction.
  const mapSuppliesUsedForSubmit = (item: ServiceVisitFormLineItem): { supply_id: number; quantity: number | string }[] =>
    convertSupplyUsages(item.supplies_used ?? [], unitsBySupplyId, toCanonical).map((u) =>
      isUnchangedCount(item, u.supply_id, u.quantity) ? { ...u, quantity: savedUsage(item, u.supply_id)!.quantity } : u
    )

  /**
   * The replacement for the form's native constraints.
   *
   * `noValidate` on the form means the browser no longer enforces `required`,
   * `min` or `step`, so each has an equivalent here. This is not optional
   * belt-and-braces: without the date check, `noValidate` would let a blank
   * date reach the API, turning a silent no-op into a silent bad write.
   *
   * Returns a field-keyed map so errors render inline on the offending
   * control via `<Field error=...>`, rather than as one banner that does not
   * say which input is wrong.
   */
  const validateFields = (): Record<string, string> => {
    const errors: Record<string, string> = {}
    // A meter the form doesn't show can't show its error either, so it isn't checked (or sent).
    const shown = (field: keyof ServiceVisitFormData): boolean =>
      (field !== 'odometer_km' || showsOdometer) && (field !== 'engine_hours' || showsHours)

    if (!formData.date) {
      errors.date = t('common:required')
    }

    // `min="0"` equivalents. Checked with `< 0` rather than `!(x >= 0)` so an
    // empty optional field stays valid. The three amounts also get the API's
    // money cap, the same one the zod forms use.
    const nonNegative: [keyof ServiceVisitFormData, string][] = [
      ['odometer_km', 'odometer_km'],
      ['engine_hours', 'engine_hours'],
      ['tax_amount', 'tax_amount'],
      ['shop_supplies', 'shop_supplies'],
      ['misc_fees', 'misc_fees'],
    ]
    const money = new Set<keyof ServiceVisitFormData>(['tax_amount', 'shop_supplies', 'misc_fees'])
    for (const [field, key] of nonNegative) {
      if (!shown(field)) continue
      const raw = formData[field]
      if (raw === undefined || raw === null || raw === '') continue
      const value = typeof raw === 'string' ? parseFloat(raw) : (raw as number)
      if (Number.isNaN(value)) {
        errors[key] = t('common:mustBeANumber')
      } else if (value < 0) {
        errors[key] = t('common:mustNotBeNegative')
      } else if (money.has(field) && value > MONEY_MAX) {
        errors[key] = t('common:validation.amount.tooLarge')
      }
    }

    // `step` equivalents. The browser rejected a value that was not a whole
    // multiple of the step; the user-visible meaning is a decimal-place limit,
    // so that is what the message says.
    const decimals: [keyof ServiceVisitFormData, string, number][] = [
      ['odometer_km', 'odometer_km', 1],
      ['engine_hours', 'engine_hours', 1],
      ['tax_amount', 'tax_amount', 2],
      ['shop_supplies', 'shop_supplies', 2],
      ['misc_fees', 'misc_fees', 2],
    ]
    for (const [field, key, places] of decimals) {
      if (errors[key] || !shown(field)) continue
      const raw = formData[field]
      if (raw === undefined || raw === null || raw === '') continue
      const text = String(raw)
      const fraction = text.includes('.') ? text.split('.')[1].length : 0
      if (fraction > places) {
        errors[key] = t('common:tooManyDecimals', { count: places })
      }
    }

    for (const { field } of REF_FIELDS) {
      if (refsOn[field] && formData[field].trim().length > REF_MAX_LENGTH) {
        errors[field] = refText[field].tooLong
      }
    }

    return errors
  }

  /**
   * The nested components' native constraints, enforced here.
   *
   * `LineItemEditor` and `SupplyUsedPicker` render INSIDE this form, so their
   * `min`/`step` attributes abort ITS submit -- and they sit in per-line-item
   * sections that may be collapsed or scrolled away, which is precisely where
   * the browser cannot focus the offending control and the failure is silent.
   * They are also the fields a user is most likely to fumble.
   *
   * Their data lives in this component's `formData.line_items`, so the check
   * belongs here rather than in components that have no error-display path.
   * Reported through `setError` as a banner, matching how the existing
   * description and inspection checks already report per-line-item problems.
   */
  const validateLineItems = (): string | null => {
    for (const [i, item] of formData.line_items.entries()) {
      const n = i + 1
      if (item.cost !== undefined && item.cost !== null) {
        if (Number.isNaN(item.cost)) return t('service.lineItemCostInvalid', { number: n })
        if (item.cost < 0) return t('service.lineItemCostNegative', { number: n })
        if (item.cost > MONEY_MAX) return t('service.lineItemCostTooLarge', { number: n })
        const text = String(item.cost)
        if (text.includes('.') && text.split('.')[1].length > 2) {
          return t('service.lineItemCostDecimals', { number: n })
        }
      }
      // The replaced `min="1"` sat on the DISPLAY value, while
      // `interval_km` is canonical km (RecurrenceFields converts on change).
      // Comparing canonical km against a bare 1 would silently loosen the
      // floor for an imperial account from 1 mi to 1 km, so the threshold is
      // converted into the same space the constraint was written in.
      const draft = item.reminderDraft
      if (draft?.enabled) {
        if (draft.mode === 'once' && !draft.due_date) {
          return t('service.reminderDateRequired', { number: n })
        }
        if (draft.mode === 'recurring') {
          const { interval_km: km, interval_months: months, interval_hours: hours } = draft.recurrence
          const minimumKm = u.distance.toCanonical(1) ?? 1
          if (km != null && !Number.isNaN(Number(km)) && Number(km) < minimumKm) {
            return t('service.reminderIntervalTooSmall', { number: n })
          }
          if (km == null && months == null && hours == null) {
            return t('service.reminderIntervalRequired', { number: n })
          }
          if (km != null && hours != null) {
            return t('service.reminderDistanceOrHours', { number: n })
          }
        }
      }
      for (const usage of item.supplies_used ?? []) {
        if (Number.isNaN(usage.quantity) || usage.quantity < 0) {
          return t('service.supplyQuantityInvalid', { number: n })
        }
        const unit = unitsBySupplyId.get(usage.supply_id)
        // No "2.5 oil filters". The API refuses it too, this just says so sooner.
        // An old visit saved with 2.5 before that still saves when edited for
        // something else: only a number that differs from what's saved on this
        // same line item and supply gets checked, same as the API.
        if (unit === 'count' && !Number.isInteger(usage.quantity) && !isUnchangedCount(item, usage.supply_id, usage.quantity)) {
          return t('service.supplyQuantityWholeNumber', { number: n })
        }
        // The API takes nothing under 1 mL, the smallest amount the ledger tracks.
        if (unit !== undefined && unit !== 'count' && toCanonical(usage.quantity, unit) < 0.001) {
          return t('service.supplyQuantityTooSmall', { number: n })
        }
      }
    }
    return null
  }

  // The visit is saved by now: a failed upload is a warning, never a lost visit.
  const attachInvoicesTo = (visitId: number): Promise<void> =>
    uploadPendingAttachments(invoiceFiles, `/service-visits/${visitId}/attachments`, (file, err) => {
      toast.error(
        t('service.visitAttachFailed', {
          name: file.name,
          message: getActionErrorMessage(err, t('vehicles:serviceVisitAttachmentUpload.uploadAction')),
        })
      )
    })

  const handleSubmit = async (e: SyntheticEvent<HTMLFormElement>) => {
    e.preventDefault()
    setError(null)
    setFieldErrors({})

    // On edit, refuse to submit until the supplies list has loaded and hydrated.
    // Otherwise supplies_used is still [] and the backend (which replaces a line
    // item's usages from the submitted list) would silently delete every logged
    // usage on this visit: the wipe-on-edit failure via a slow/failed fetch.
    if (isEdit && !editHydrated) {
      setError(suppliesError ? t('service.suppliesLoadFailed') : t('service.suppliesLoading'))
      return
    }

    // Validate. Field-level constraints first: these replace the native
    // `required`/`min`/`step` attributes the form no longer carries, and they
    // render inline on the control rather than as a banner.
    const fieldLevel = validateFields()
    if (Object.keys(fieldLevel).length > 0) {
      setFieldErrors(fieldLevel)
      return
    }

    const lineItemProblem = validateLineItems()
    if (lineItemProblem) {
      setError(lineItemProblem)
      return
    }

    const emptyDescriptions = formData.line_items.some((item) => !item.description.trim())
    if (emptyDescriptions) {
      setError(t('service.allLineItemsNeedDescription'))
      return
    }

    const inspectionsMissingResult = formData.line_items.some(
      (item) => item.is_inspection && !item.inspection_result
    )
    if (inspectionsMissingResult) {
      setError(t('service.allInspectionsNeedResult'))
      return
    }

    setSubmitting(true)
    try {
      // Back through `units.distance`, and an untouched field returns the
      // canonical value it was seeded from rather than a re-conversion of a
      // rounded display.
      const odometerKm =
        canonicalFromTypedUnitField(numberText.odometer_km, odometerOrigin, u.distance) ?? undefined

      // A line item's reminder is anchored by the BACKEND on this visit's own
      // date and odometer (v3.5.0). The form never adds an interval to the
      // vehicle's latest reading any more: that is what put a reminder 185 km
      // below the service it followed.

      if (isEdit && visit) {
        // Diff-based update: include id for existing items, temp_id for new.
        // Null, not undefined, for a blank field: an existing line item keeps
        // any field the request leaves out, so a cleared one is sent as null.
        const updateLineItems: ServiceLineItemUpdate[] = formData.line_items.map((item) => ({
          id: item.id,
          temp_id: item.id ? undefined : item.tempId,
          description: item.description,
          category: (item.category as ServiceCategory) || null,
          // Sent even when blank (null): the backend keeps a blank as
          // "classify from the description" only for a NEW item; for an
          // existing item an explicit value, blank included, is the edit.
          maintenance_type: item.maintenance_type || null,
          cost: item.cost ?? null,
          notes: item.notes || null,
          is_inspection: item.is_inspection,
          inspection_result: item.inspection_result || null,
          inspection_severity: item.inspection_severity || null,
          triggered_by_inspection_id: item.triggered_by_inspection_id ?? null,
          is_recall: item.is_recall,
          recall_id: item.recall_id,
          is_warranty: item.is_warranty,
          warranty_id: item.warranty_id,
          // Always sent, even []: that's how a supply the user removed gets
          // cleared. Leaving the field out would keep the item's old usages.
          supplies_used: mapSuppliesUsedForSubmit(item),
          // Reminder only for new items (no id) that have an enabled draft
          reminder: !item.id && item.reminderDraft?.enabled
            ? reminderDraftToCreate(item.reminderDraft)
            : undefined,
        }))

        // A ref the form never showed stays out of the PUT, so it can't wipe
        // a stored value. Shown or turned off, it goes out like any field.
        const updateRefs: Pick<ServiceVisitUpdate, RefField> = {}
        for (const { field } of REF_FIELDS) {
          if (refsOn[field] || refsTouched[field]) updateRefs[field] = refValue(field)
        }

        // Null, not undefined, for anything left empty: the update route
        // skips keys that aren't sent, so a cleared field kept its old value.
        await updateMutation.mutateAsync({
          id: visit.id,
          vendor_id: formData.vendor_id ?? null,
          date: formData.date,
          // A meter the form doesn't show stays out, so the visit keeps its stored reading.
          ...(showsOdometer ? { odometer_km: odometerKm ?? null } : {}),
          // Dimensionless: submitted verbatim, no canonical conversion
          // (mirrors FuelRecordForm's engine_hours submit).
          ...(showsHours ? { engine_hours: formData.engine_hours ?? null } : {}),
          notes: formData.notes || null,
          ...updateRefs,
          tax_amount: formData.tax_amount ?? null,
          shop_supplies: formData.shop_supplies ?? null,
          misc_fees: formData.misc_fees ?? null,
          line_items: updateLineItems,
        })
        await attachInvoicesTo(visit.id)
        toast.success(t('service.visitUpdated'))
      } else {
        // Create: map to ServiceLineItemCreate with temp_id + reminder
        const createLineItems: ServiceLineItemCreate[] = formData.line_items.map((item) => ({
          description: item.description,
          category: (item.category as ServiceCategory) || undefined,
          maintenance_type: item.maintenance_type || undefined,
          cost: item.cost,
          notes: item.notes || undefined,
          is_inspection: item.is_inspection,
          inspection_result: item.inspection_result || undefined,
          inspection_severity: item.inspection_severity || undefined,
          triggered_by_inspection_id: item.triggered_by_inspection_id,
          is_recall: item.is_recall,
          recall_id: item.recall_id,
          is_warranty: item.is_warranty,
          warranty_id: item.warranty_id,
          temp_id: item.tempId,
          supplies_used: mapSuppliesUsedForSubmit(item),
          reminder: item.reminderDraft?.enabled
            ? reminderDraftToCreate(item.reminderDraft)
            : undefined,
        }))

        const payload: ServiceVisitCreate = {
          vendor_id: formData.vendor_id,
          date: formData.date,
          odometer_km: showsOdometer ? odometerKm : undefined,
          // Dimensionless: submitted verbatim, no canonical conversion.
          engine_hours: showsHours ? formData.engine_hours : undefined,
          notes: formData.notes || undefined,
          insurance_claim_number: refValue('insurance_claim_number'),
          invoice_number: refValue('invoice_number'),
          po_number: refValue('po_number'),
          work_order_number: refValue('work_order_number'),
          tax_amount: formData.tax_amount,
          shop_supplies: formData.shop_supplies,
          misc_fees: formData.misc_fees,
          line_items: createLineItems,
        }

        const created: { id?: number } = await createMutation.mutateAsync(payload)
        if (created?.id != null) await attachInvoicesTo(created.id)
        toast.success(t('service.visitCreated'))
      }

      // Reset temp ID counter after successful submit
      nextTempIdRef.current = -1

      onSuccess()
      onClose()
    } catch (err) {
      // Render targets: date, odometer_km, engine_hours, the four refs, notes,
      // tax_amount, shop_supplies, misc_fees. vendor_id and line_items have no
      // fieldErrors-wired Field, so a problem addressed to either must fall
      // through to the banner below.
      const { parsed, attached, unhandled, errorsByField } = applyControlledFieldErrors(err, [
        'date',
        'odometer_km',
        'engine_hours',
        ...REF_FIELDS.map((ref) => ref.field),
        'notes',
        'tax_amount',
        'shop_supplies',
        'misc_fees',
      ], { odometer_km: u.distance })
      if (attached.length > 0) {
        setFieldErrors(errorsByField)
        // A ref's input only renders with its chip on, so the message needs it on.
        const refsHit = attached.map((p) => p.field).filter(isRefField)
        if (refsHit.length > 0) {
          setRefsOn((prev) => ({ ...prev, ...Object.fromEntries(refsHit.map((f) => [f, true])) }))
        }
      }
      if (attached.length === 0 || unhandled.length > 0) {
        setError(actionErrorMessage(parsed, t('service.saveAction')))
      }
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <FormModalWrapper
      title={isEdit ? t('service.editTitle') : t('service.createTitle')}
      onClose={onClose}
      width="lg"
      footer={
        <>
          <Button variant="secondary" onClick={onClose} disabled={submitting}>
            {t('common:cancel')}
          </Button>
          <Button
            type="submit"
            form="service-visit-form"
            variant="primary"
            icon={Save}
            loading={submitting}
            disabled={submitting || (isEdit && !editHydrated)}
          >
            {submitting ? t('common:saving') : isEdit ? t('common:update') : t('common:create')}
          </Button>
        </>
      }
    >
        <form
          id="service-visit-form"
          onSubmit={handleSubmit}
          // Native constraints abort submit and try to focus the offending
          // control. Inside a collapsed or scrolled-away section the browser
          // cannot focus it, so Save silently does nothing. Every constraint
          // that used to live on an input is enforced by validateForm below.
          noValidate
          className="space-y-6"
        >
          {error && (
            <div className="bg-danger/10 border border-danger rounded-lg p-3 flex items-center gap-2">
              <AlertTriangle aria-hidden="true" className="w-5 h-5 text-danger" />
              <p className="text-sm text-danger">{error}</p>
            </div>
          )}

          {/* Visit Details */}
          <div className="space-y-4">
            <h3 className="text-sm font-semibold text-text-mute uppercase tracking-wide">{t('service.visitDetails')}</h3>

            {aiReadingEnabled && (
              <ServiceInvoiceReader vin={vin} disabled={submitting || pendingRead !== null} onRead={handleInvoiceRead} />
            )}
            {pendingRead && (
              <div
                role="group"
                aria-label={t('service.readInvoice')}
                className="space-y-2 rounded-panel border border-warning/40 bg-warning/5 p-3 text-sm text-text"
                data-testid="invoice-read-again"
              >
                <p>{t('service.invoiceReadAgain')}</p>
                <div className="flex flex-wrap gap-2">
                  <Button type="button" size="sm" onClick={() => answerPendingRead(true)}>
                    {t('service.invoiceReplace')}
                  </Button>
                  <Button type="button" size="sm" variant="secondary" onClick={() => answerPendingRead(false)}>
                    {t('service.invoiceAdd')}
                  </Button>
                  <Button type="button" size="sm" variant="ghost" onClick={() => setPendingRead(null)}>
                    {t('common:cancel')}
                  </Button>
                </div>
              </div>
            )}
            {invoiceSummary && (
              <div className="space-y-1 rounded-panel border border-primary/30 bg-primary/5 p-3 text-sm text-text" data-testid="invoice-summary">
                <p>{t('service.invoiceRead', { count: invoiceSummary.lines, source: invoiceSummary.source })}</p>
                {invoiceSummary.lines === 0 && <p className="text-warning">{t('service.invoiceNoLines')}</p>}
                {invoiceSummary.total != null && (
                  <p className={Math.abs(invoiceSummary.total - totalCost) > 0.005 ? 'text-warning' : 'text-text-mute'}>
                    {t('service.invoiceTotals', {
                      invoice: formatCurrency(invoiceSummary.total, { currencyCode, locale }),
                      visit: formatCurrencyZero(totalCost, { currencyCode, locale }),
                    })}
                  </p>
                )}
                {invoiceSummary.vendorUnknown && (
                  <p className="text-text-mute">{t('service.invoiceVendorUnknown', { name: invoiceSummary.vendorUnknown })}</p>
                )}
                {invoiceSummary.fees != null && invoiceSummary.feeLines.length > 0 && (
                  <p className="text-text-mute" data-testid="invoice-fees">
                    {t('service.invoiceFees', {
                      count: invoiceSummary.feeLines.length,
                      amount: formatCurrency(invoiceSummary.fees, { currencyCode, locale }),
                      lines: invoiceSummary.feeLines.join(', '),
                    })}
                  </p>
                )}
                {invoiceSummary.warnings.map((w) => (
                  <p key={w} className="text-warning">{w}</p>
                ))}
              </div>
            )}

            <div className={`grid grid-cols-1 ${isMotorized ? 'md:grid-cols-2' : ''} gap-4`}>
              <Field id="service-date" label={t('common:date')} required error={fieldErrors.date}>
                <Input
                  type="date"
                  id="service-date"
                  value={formData.date}
                  onChange={(e) => handleFieldChange('date', e.target.value)}
                  disabled={submitting}
                />
              </Field>

              {showsOdometer && (
                <Field id="service-odometer" label={t('common:mileage')} unit={u.distance.label} error={fieldErrors.odometer_km}>
                  {/* No parsedOnChange: the save reads this text again, in the language of the save. */}
                  <NumberInput
                    id="service-odometer"
                    value={numberText.odometer_km}
                    onChange={(e) => handleNumberChange('odometer_km', e.target.value)}
                    /* One example reading (72420 km) rendered in the client's
                       own distance unit, rather than one of two literals chosen
                       by a collapsed system. It reproduces both shipped hints
                       exactly and needs no new branch for a distance token
                       added later. */
                    placeholder={u.distance.toInputValue(72420)}
                    disabled={submitting}
                  />
                </Field>
              )}
            </div>

            {/* Engine-hours reading (hour-metered vehicles). Dimensionless:
                NO unit conversion regardless of system, unlike odometer_km above. */}
            {showsHours && (
              <Field id="service-engine-hours" label={t('common:engineHours')} unit="hr" error={fieldErrors.engine_hours}>
                <NumberInput
                  id="service-engine-hours"
                  value={numberText.engine_hours}
                  onChange={(e) => handleNumberChange('engine_hours', e.target.value)}
                  placeholder="812.4"
                  disabled={submitting}
                  parsedOnChange
                />
              </Field>
            )}

            <div className="mb-4">
              <label htmlFor="service-vendor" className="mb-1 block text-sm font-medium text-text">{t('service.vendorShop')}</label>
              <VendorSearch
                id="service-vendor"
                value={formData.vendor_id}
                onSelect={(vendor) => handleFieldChange('vendor_id', vendor?.id)}
                disabled={submitting}
              />
            </div>

            <div className="mb-4 space-y-3">
              <div role="group" aria-labelledby="service-refs-label" className="flex flex-wrap items-center gap-2">
                <span id="service-refs-label" className="text-sm font-medium text-text">{t('service.refs.toggleLabel')}</span>
                {REF_FIELDS.map(({ field }) => (
                  <Chip key={field} selected={refsOn[field]} disabled={submitting} onClick={() => toggleRef(field)}>
                    {refText[field].label}
                  </Chip>
                ))}
              </div>
              {REF_FIELDS.some(({ field }) => refsOn[field]) && (
                <div className="grid grid-cols-1 md:grid-cols-2 gap-x-4">
                  {REF_FIELDS.filter(({ field }) => refsOn[field]).map(({ field, id }) => (
                    <Field key={field} id={id} label={refText[field].label} error={fieldErrors[field]}>
                      <Input
                        type="text"
                        id={id}
                        value={formData[field]}
                        onChange={(e) => handleFieldChange(field, e.target.value)}
                        placeholder={refText[field].placeholder}
                        disabled={submitting}
                      />
                    </Field>
                  ))}
                </div>
              )}
            </div>

            <Field id="visit-notes" label={t('service.visitNotes')} error={fieldErrors.notes}>
              <Textarea
                id="visit-notes"
                rows={2}
                value={formData.notes}
                onChange={(e) => handleFieldChange('notes', e.target.value)}
                placeholder={t('service.visitNotesPlaceholder')}
                disabled={submitting}
              />
            </Field>
          </div>

          {/* Line Items */}
          <div className="space-y-4">
            <div className="flex items-center justify-between">
              <h3 className="text-sm font-semibold text-text-mute uppercase tracking-wide">{t('service.servicesPerformed')}</h3>
              <Button variant="ghost" size="sm" icon={Plus} onClick={handleAddLineItem} disabled={submitting}>
                {t('service.addItem')}
              </Button>
            </div>
            {/* Said once for the whole visit, so collapsing or deleting an item can't hide it. */}
            <p className="text-xs text-garage-text-muted">{t('service.suppliesOwnStockHint')}</p>

            <div className="space-y-3">
              {formData.line_items.map((item, index) => (
                <div key={item.id ?? item.tempId ?? index}>
                  <LineItemEditor
                    item={item}
                    index={index}
                    vin={vin}
                    supplies={supplies}
                    unitsBySupplyId={unitsBySupplyId}
                    partsCost={partsByItem[index] ?? 0}
                    partsEstimated={partsEstimatedByItem[index] ?? false}
                    failedInspections={failedInspections.filter((fi) => fi.refId !== (item.id ?? item.tempId ?? 0))}
                    onChange={handleLineItemChange}
                    onRemove={handleRemoveLineItem}
                    disabled={submitting}
                    categories={SERVICE_CATEGORIES as unknown as string[]}
                    isNewItem={!item.id}
                    currentMileage={currentMileage}
                    tracksHours={tracksHours}
                    recallOptions={recallOptionsFor(index)}
                    warrantyOptions={warrantyOptionsFor(index)}
                    rememberedDescriptions={rememberedDescriptions?.get(item.category)}
                  />
                  {/* Quick action to add repair from failed inspection */}
                  {item.is_inspection &&
                    (item.inspection_result === 'failed' || item.inspection_result === 'needs_attention') && (
                      <Button variant="ghost" size="sm" icon={Plus} onClick={() => handleAddRepairFromInspection(index)} className="mt-2 ml-4">
                        {t('service.addRepairForInspection')}
                      </Button>
                    )}
                </div>
              ))}
            </div>
          </div>

          {/* Tax & Fees */}
          <div className="space-y-4">
            <h3 className="text-sm font-semibold text-text-mute uppercase tracking-wide">{t('service.taxAndFees')}</h3>
            <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
              <Field id="tax-amount" label={t('service.tax')} error={fieldErrors.tax_amount}>
                <CurrencyInput
                  id="tax-amount"
                  value={numberText.tax_amount}
                  onChange={(e) => handleNumberChange('tax_amount', e.target.value)}
                  placeholder="0.00"
                  disabled={submitting}
                  parsedOnChange
                />
              </Field>
              <Field id="shop-supplies" label={t('service.shopSupplies')} error={fieldErrors.shop_supplies}>
                <CurrencyInput
                  id="shop-supplies"
                  value={numberText.shop_supplies}
                  onChange={(e) => handleNumberChange('shop_supplies', e.target.value)}
                  placeholder="0.00"
                  disabled={submitting}
                  parsedOnChange
                />
              </Field>
              <Field id="misc-fees" label={t('service.miscFees')} error={fieldErrors.misc_fees}>
                <CurrencyInput
                  id="misc-fees"
                  value={numberText.misc_fees}
                  onChange={(e) => handleNumberChange('misc_fees', e.target.value)}
                  placeholder="0.00"
                  disabled={submitting}
                  parsedOnChange
                />
              </Field>
            </div>
          </div>

          {/* Total */}
          <div className="space-y-2 pt-4 border-t border-border">
            <div className="flex items-center justify-end gap-2 text-sm text-text-mute">
              <span>{t('service.subtotal')}:</span>
              <Mono>{formatCurrencyZero(subtotal, { currencyCode, locale })}</Mono>
            </div>
            {(formData.tax_amount || formData.shop_supplies || formData.misc_fees || partsSupplies > 0) && (
              <>
                {/* `!!` so an amount that isn't a number (NaN) doesn't print "NaN". */}
                {!!formData.tax_amount && (
                  <div className="flex items-center justify-end gap-2 text-sm text-text-mute">
                    <span>{t('service.tax')}:</span>
                    <Mono>{formatCurrency(formData.tax_amount, { currencyCode, locale })}</Mono>
                  </div>
                )}
                {!!formData.shop_supplies && (
                  <div className="flex items-center justify-end gap-2 text-sm text-text-mute">
                    <span>{t('service.shopSupplies')}:</span>
                    <Mono>{formatCurrency(formData.shop_supplies, { currencyCode, locale })}</Mono>
                  </div>
                )}
                {!!formData.misc_fees && (
                  <div className="flex items-center justify-end gap-2 text-sm text-text-mute">
                    <span>{t('service.miscFees')}:</span>
                    <Mono>{formatCurrency(formData.misc_fees, { currencyCode, locale })}</Mono>
                  </div>
                )}
                {partsSupplies > 0 && (
                  <div className="flex items-center justify-end gap-2 text-sm text-text-mute">
                    <span>{t('service.suppliesTotal')}:</span>
                    <Mono>{formatCurrency(partsSupplies, { currencyCode, locale })}</Mono>
                    {partsEstimated && <Badge tone="muted">{t('common:supplies.estimated')}</Badge>}
                  </div>
                )}
              </>
            )}
            <div className="flex items-center justify-end gap-2">
              <span className="text-sm text-text-mute">{t('common:totalCost')}:</span>
              <Mono size="lg" weight="bold">{formatCurrencyZero(totalCost, { currencyCode, locale })}</Mono>
            </div>
            {partsUnpriced && (
              <p className="text-right text-xs text-text-mute">{t('service.partsUnpriced')}</p>
            )}
            {partsEstimated && partsSupplies > 0 && (
              <p className="text-right text-xs text-text-mute">{t('service.partsEstimated', { label: t('common:supplies.estimated') })}</p>
            )}
          </div>

          {/* Attachments. A new visit holds its files until it's saved; an edit
              uploads straight to the visit, and only shows the read invoices' rows. */}
          <div className="space-y-4 pt-4 border-t border-border">
            <div className="flex items-center gap-2">
              <Paperclip aria-hidden="true" className="w-4 h-4 text-text-mute" />
              <h3 className="text-sm font-semibold text-text-mute uppercase tracking-wide">{t('service.attachments')}</h3>
            </div>
            <PendingAttachments
              files={invoiceFiles}
              onChange={setInvoiceFiles}
              disabled={submitting}
              showPicker={!isEdit}
              attachLabel={(name) => t('service.attachInvoice', { name })}
              notAttachableLabel={invoiceNotAttachable}
            />
            {isEdit && visit && (
              <>
                <RecordAttachmentList listUrl={`/service-visits/${visit.id}/attachments`} refreshTrigger={attachmentRefreshKey} />
                <RecordAttachmentUpload
                  uploadUrl={`/service-visits/${visit.id}/attachments`}
                  onUploadSuccess={() => setAttachmentRefreshKey((k) => k + 1)}
                />
              </>
            )}
          </div>
          {isEdit && !editHydrated && (
            <p className="text-sm text-text-mute">
              {suppliesError ? t('service.suppliesLoadFailed') : t('service.suppliesLoading')}
            </p>
          )}
        </form>
    </FormModalWrapper>
  )
}

// Pins its units for as long as it is open.
export default withUnitSession(ServiceVisitForm)
