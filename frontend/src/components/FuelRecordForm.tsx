import { useCallback, useMemo, useState, useEffect, useRef } from 'react'
import { useTranslation } from 'react-i18next'
import { useForm, type Resolver } from 'react-hook-form'
import { zodResolver } from '@hookform/resolvers/zod'
import { Save, ChevronDown, ChevronUp, Sparkles, Paperclip } from 'lucide-react'
import { toast } from 'sonner'
import FormModalWrapper from './FormModalWrapper'
import AddressBookAutocomplete from './AddressBookAutocomplete'
import AddressBookQuickAddModal from './AddressBookQuickAddModal'
import type { FuelRecord, FuelRecordCreate, FuelRecordUpdate, TankEthanolReading } from '../types/fuel'
import type { Vehicle } from '../types/vehicle'
import type { UnitSet } from '../types/units'
import type { AddressBookEntry } from '../types/addressBook'
import type { CountryProfile } from '../types/countryProfile'
import { FUEL_LINE_TYPES, isOctaneScale, makeFuelRecordSchema, OBC_TRIP_SECONDS, type FuelLineState, type FuelRecordFormData, type KeptVolume } from '../schemas/fuel'
import {
  FUEL_TYPE_VALUES,
  PAYMENT_METHOD_VALUES,
  TRIP_TYPE_VALUES,
  gradesForFuelType,
  isDieselFuelType,
  isFuelGrade,
  isFuelType,
  type FuelGrade,
} from '../constants/fuel'
import { useResolvedCountry } from '../hooks/useResolvedCountry'
import { useCountryProfile } from '../hooks/queries/useCountryProfile'
import { useFuelPrices, type FuelPrice } from '../hooks/queries/useFuelPrices'
import FuelPriceHint from './FuelPriceHint'
import FuelLinesEditor, {
  AddFuelLineButton,
  EMPTY_FUEL_LINE,
  EMPTY_LINE_ORIGINS,
  fuelLinesChanged,
  isLineFuel,
  NO_NUMBER,
  NO_PICK,
  PumpedBlendHint,
  seedFuelLines,
  useFuelLines,
} from './FuelLinesEditor'
import { FormError } from './FormError'
import PendingAttachments from './PendingAttachments'
import RecordAttachmentList from './RecordAttachmentList'
import RecordAttachmentUpload from './RecordAttachmentUpload'
import { normalizedAttachment, uploadPendingAttachments, type PendingFile } from '../utils/attachmentFile'
import api from '../services/api'
import { isSettingOn } from '../utils/settingSwitch'
import type { PublicSetting } from '../utils/publicUnitDefaults'
import { usePublicSettingsQuery } from '../hooks/queries/usePublicSettings'
import {
  useCreateFuelRecord,
  useUpdateFuelRecord,
  useParseFuelReceipt,
  useRefreshFuelRecords,
  type FuelReceiptDraft,
} from '../hooks/queries/useFuelRecords'
import { useUnitPreference } from '../hooks/useUnitPreference'
import { useCurrencyDigits } from '../hooks/useCurrencyDigits'
import { useAuth } from '../contexts/AuthContext'
import { UnitFormatter } from '../utils/units'
import {
  canonicalFromPriceField,
  LITERS_WIRE_DECIMALS,
  priceBoxDigits,
  readNumber,
  seedPriceField,
  storedPriceBasis,
  toLitersWirePrecision,
  type PriceFieldOrigin,
} from '../utils/decimalSafe'
import { useUnitFormat } from '../hooks/useUnitFormat'
import {
  canonicalFromTypedUnitField,
  canonicalFromUnitField,
  seedUnitField,
  unitFieldUnchanged,
  NOT_AVAILABLE,
  type QuantityFormat,
  type UnitFieldOrigin,
} from '../utils/unitFormat'
import { grossFromNet, lineGross, netFromGross, pumpTotal, sumCents } from '../utils/fuelLineMoney'
import { useOnUserEdit } from '../hooks/useOnUserEdit'
import { getUsageTracking } from '../utils/usageTracking'
import CurrencyInput from './common/CurrencyInput'
import { Button, Field, Input, NumberInput, Select, Textarea, Checkbox, registerDecimal } from './ui'
import { formatDateForInput } from '../utils/dateUtils'
import { formatCurrency } from '../utils/formatUtils'
import { formatDateTime, formatTime } from '../utils/parseAPITimestamp'
import { tankGapText } from '../utils/tankEthanolGap'
import { useTankEthanolSuggestion } from '../hooks/useTankEthanolSuggestion'
import TimeInput24, { normalizeTime, formatTimeForInput } from './common/TimeInput24'
import { useTimeFormat } from '../hooks/useTimeFormat'
import { useLanguageLocale } from '../hooks/useLanguageLocale'
import { applyServerErrors, editableAt } from '../utils/apiFormErrors'
import { actionErrorMessage, detailOr, getActionErrorMessage, isPhotoTooLarge, isReadTimedOut } from '../utils/httpErrorHandler'
import { withUnitSession } from '../contexts/UnitSession'
import { getActiveDecimalMark, getHouseholdTimeZone } from '../constants/i18n'
import { parseDecimalInput, readTextWith, toDisplayText, toReadersNotation } from '../utils/decimalInput'
import { INVALID_NUMBER } from '../schemas/shared'
import { useMarkCarry } from '@/hooks/useMarkCarry'

const MORE_DETAILS_KEY = 'fuel_form:more_details_expanded'
// The form fields inside More details. Closed, the panel unmounts them, so an
// error on one opens it or the message lands on nothing.
const MORE_DETAILS_FIELDS: ReadonlySet<string> = new Set([
  'station_name_freetext',
  'station_address_book_id',
  'one_time_visit',
  'driver_name_freetext',
  'payment_method',
  'trip_type',
  'outside_temp_c',
  'obc_l_per_100km',
  'obc_avg_speed_kmh',
  'obc_trip_duration_s',
])

/**
 * The volume and price EXAMPLES each volume token gets, as ONE physical fill.
 *
 * ★ Keyed by the resolved token rather than branched on `units.volume === 'L'`,
 * which is the correction ruling R4 hands this task along with the two fields'
 * round trip. The branch named the right QUANTITY and still could not name the
 * right UNIT: `gal_uk` took the else arm, so a UK account read a US-gallon
 * example (12.500 gal at $3.499) beside a field labelled with its own gallon,
 * which is 20 percent larger. `Record` over the token means a volume unit added
 * later cannot compile without its own example.
 *
 * All three describe the same 47.318 L at $0.924/L, each to within a thousandth:
 * 47.318 / 3.785411784 = 12.5001 US gallons at 0.924 x 3.785411784 = $3.4977, and
 * / 4.54609 = 10.4085 imperial gallons at 0.924 x 4.54609 = $4.2006. They are
 * placeholders, not converted quantities (ruling R5's exempt class), which is
 * why they are written out rather than computed. PropaneRecordForm and
 * VehicleEditDrawer carry sibling tables for their own examples; one shared
 * table would have to describe a fuel fill, a propane bottle and a DEF tank at
 * once.
 */
const VOLUME_EXAMPLES: Readonly<Record<UnitSet['volume'], { volume: string; price: string }>> = {
  L: { volume: '47.318', price: '0.924' },
  gal_us: { volume: '12.500', price: '3.498' },
  gal_uk: { volume: '10.409', price: '4.200' },
}

/** The four top boxes a kept gross was kept beside. */
interface TopBoxes {
  liters: number | undefined
  price: number | undefined
  basis: string | undefined
  cost: number | undefined
}

/** The top volume, price, basis and total as they read now. */
function topBoxes(values: FuelRecordFormData): TopBoxes {
  return {
    liters: readNumber(values.liters),
    price: readNumber(values.price_per_unit),
    basis: values.price_basis || undefined,
    cost: readNumber(values.cost),
  }
}

/** Whether all four top boxes read the same. */
function sameTopBoxes(a: TopBoxes, b: TopBoxes): boolean {
  return a.liters === b.liters && a.price === b.price && a.basis === b.basis && a.cost === b.cost
}

/** The stored canonical value while its box still reads what it was seeded with. */
function storedWhileUnchanged(value: unknown, origin: UnitFieldOrigin | undefined): number | undefined {
  if (origin?.canonical == null || (typeof value !== 'number' && typeof value !== 'string')) return undefined
  return unitFieldUnchanged(value, origin) ? origin.canonical : undefined
}

/** An amount counts only in a box the vehicle shows, and only above 0. */
function shownAmount(shown: boolean, value: unknown): number | undefined {
  const amount = shown ? readNumber(value) : undefined
  return amount !== undefined && amount > 0 ? amount : undefined
}

/**
 * The basis a new record's fill points at: litres or propane mean per volume, kWh alone
 * means per kWh, and with nothing filled yet an EV starts on per kWh and the rest on per volume.
 */
function basisFromFill(volume: number | undefined, energy: number | undefined, isElectric: boolean): 'per_volume' | 'per_kwh' {
  if (volume !== undefined) return 'per_volume'
  return energy !== undefined || isElectric ? 'per_kwh' : 'per_volume'
}

const CHARGE_FIELDS = ['kwh', 'soc_start_pct', 'soc_end_pct', 'charge_level', 'charge_location', 'battery_soh_pct'] as const
type ChargeSigns = Partial<Record<(typeof CHARGE_FIELDS)[number] | 'liters' | 'fuel_type_used' | 'price_basis', number | string | null>>

/**
 * Whether the server reads a fill-up as a charge (`is_non_liquid_fill` less propane): no
 * litres, and a charging field, electric or a per-kWh price. The economy goes by it (#337).
 * Propane and the tank pair are left out on purpose: a bottle refill isn't motor fuel under
 * either missed box, and the server keeps it out of the economy either way.
 */
function readsAsCharge(fill: ChargeSigns): boolean {
  if (readNumber(fill.liters)) return false
  return CHARGE_FIELDS.some((field) => fill[field] != null) || fill.fuel_type_used === 'electric' || fill.price_basis === 'per_kwh'
}

type NonLiquidSigns = ChargeSigns & Partial<Record<'propane_liters' | 'tank_size_kg' | 'tank_quantity', number | string | null>>

/**
 * The server's `is_non_liquid_fill`: no litres, and a charge or a propane bottle (by volume or
 * a tank pair). The distance walk skips those, so nothing reads their tank ethanol figure.
 */
function readsAsNonLiquid(fill: NonLiquidSigns): boolean {
  if (readNumber(fill.liters)) return false
  return readsAsCharge(fill) || (readNumber(fill.propane_liters) ?? 0) > 0 || (fill.tank_size_kg != null && fill.tank_quantity != null)
}

/** The form holds 2 or 3 fuel lines (#344). */
const holdsLines = (values: Pick<FuelRecordFormData, 'lines'>): boolean => (values.lines?.length ?? 0) >= 2

// What lines mode doesn't render and the resolver skips: the lines stand in for the
// amounts, and they refuse a charge, propane or another basis anyway.
const NOT_IN_LINES_MODE = {
  liters: undefined,
  price_per_unit: undefined,
  cost: undefined,
  price_basis: undefined,
  kwh: undefined,
  propane_liters: undefined,
  soc_start_pct: undefined,
  soc_end_pct: undefined,
  battery_soh_pct: undefined,
  charge_level: undefined,
  charge_location: undefined,
  fuel_type_used: undefined,
  octane: undefined,
  octane_scale: undefined,
  diesel_grade: undefined,
  fuel_grade: undefined,
} as const

// What the server works out from the lines (fuel_lines.DERIVED_FIELDS). In lines mode these
// keys stay out of the payload: on a save that keeps the lines, a null on one is a 422 (F4-1).
const DERIVED_FROM_LINES: ReadonlySet<string> = new Set([
  'liters',
  'price_per_unit',
  'cost',
  'price_basis',
  'fuel_type_used',
  'fuel_grade',
  'octane',
  'octane_scale',
  'diesel_grade',
])

/** Nothing typed: unset, null or an unpicked select. Unreadable text counts as typed. */
const isBlank = (value: unknown): boolean => value === undefined || value === null || value === ''

/** What the non-liquid check reads off the form. */
type EntryFields = Pick<
  FuelRecordFormData,
  | 'liters' | 'propane_liters' | 'kwh' | 'soc_start_pct' | 'soc_end_pct' | 'battery_soh_pct'
  | 'charge_level' | 'charge_location' | 'missed_fillup' | 'fuel_type_used' | 'price_basis'
>

/**
 * The form's entry through `readsAsNonLiquid`, as the save sends it: a missed one goes out as
 * its box says, and an unpicked select's '' is none. A tank pair only comes from the record.
 */
function entryIsNonLiquid(entry: EntryFields, missedAs: 'fuel' | 'charge', record: FuelRecord | undefined): boolean {
  return readsAsNonLiquid({
    liters: readNumber(entry.liters),
    propane_liters: readNumber(entry.propane_liters),
    kwh: readNumber(entry.kwh),
    soc_start_pct: readNumber(entry.soc_start_pct),
    soc_end_pct: readNumber(entry.soc_end_pct),
    battery_soh_pct: readNumber(entry.battery_soh_pct),
    charge_level: entry.charge_level || undefined,
    charge_location: entry.charge_location || undefined,
    ...(entry.missed_fillup
      ? { fuel_type_used: missedAs === 'charge' ? 'electric' : undefined }
      : { fuel_type_used: entry.fuel_type_used, price_basis: entry.price_basis }),
    tank_size_kg: record?.tank_size_kg,
    tank_quantity: record?.tank_quantity,
  })
}

/**
 * Which grade boxes a fuel shows (#164, #211): octane for petrol and E85, the clear-vs-dyed
 * diesel grade unless the profile says it isn't a thing there, and the EN 16942 label where a
 * profile applies and the fuel carries one. The form draws from it, and a new one's save leaves
 * out the rest.
 */
function gradeBoxes(fuel: string, profile: CountryProfile | null | undefined): { octane: boolean; diesel: boolean; label: boolean } {
  const lower = fuel.toLowerCase()
  return {
    octane: lower.includes('gasoline') || lower === 'e85',
    diesel: isDieselFuelType(fuel) && profile?.fuel?.diesel_dyed_distinction !== false,
    label: !!profile && gradesForFuelType(fuel).length > 0,
  }
}

/** Split a "YYYY-MM-DDTHH:mm" (or naive ISO) value into date + 24h time parts. */
export function splitFilledAt(val: string | null | undefined): { date: string; time: string } {
  if (!val) return { date: '', time: '' }
  const trimmed = val.slice(0, 16) // drop seconds/offset
  const [date = '', time = ''] = trimmed.split('T')
  return { date, time: time.slice(0, 5) }
}

/** Recombine date + 24h time into the submit string; empty unless both present. */
export function joinFilledAt(date: string, time: string): string {
  if (!date || !time) return ''
  return `${date}T${time}`
}

/**
 * The fields this form CONSUMES from `/fuel/obc-suggestion`, not the wire shape.
 *
 * `distance_km` was declared here and never read; the response still carries it
 * and `ObcSuggestionResponse` in the generated types is where the wire contract
 * lives. A field nothing reads is a claim that something does.
 */
function selectReceiptParseEnabled(rows: PublicSetting[]): boolean {
  return isSettingOn(rows.find((row) => row.key === 'llm_receipt_parse_enabled')?.value)
}

interface ObcSuggestion {
  session_id: number
  ended_at: string
  obc_l_per_100km: number | string | null
  obc_avg_speed_kmh: number | string | null
  obc_trip_duration_s: number | null
}

interface FuelRecordFormProps {
  vin: string
  record?: FuelRecord
  onClose: () => void
  onSuccess: () => void
}

function FuelRecordForm({ vin, record, onClose, onSuccess }: FuelRecordFormProps) {
  const { t } = useTranslation('forms')
  const isEdit = !!record
  const [error, setError] = useState<string | null>(null)
  const createMutation = useCreateFuelRecord(vin)
  const updateMutation = useUpdateFuelRecord(vin)
  const parseReceiptMutation = useParseFuelReceipt(vin)
  const [vehicleFuelType, setVehicleFuelType] = useState<string>('')
  const [vehicleFuelTypeSecondary, setVehicleFuelTypeSecondary] = useState<string>('')
  // The server's flex answer (either fuel is E85). Off until the vehicle says so, and when it doesn't.
  const [isFlexFuel, setIsFlexFuel] = useState(false)
  // Until the vehicle GET settles the boxes on screen are a guess (litres for everyone).
  // A failed GET settles it too, so the default layout stands.
  const [vehicleLoaded, setVehicleLoaded] = useState(false)
  // A failed GET leaves an edit to price its stored amounts, since the layout can't say which show.
  const [vehicleFailed, setVehicleFailed] = useState(false)
  // #211 — the country whose pump names and octane scale apply: the
  // vehicle's registration country first, then the person's, then the
  // instance's. No country, or a country without a profile, means the
  // form stays exactly as it was (octane as AKI or RON, US diesel grades).
  const [vehicleRegistrationCountry, setVehicleRegistrationCountry] = useState<string | null>(null)
  const country = useResolvedCountry({ registration_country: vehicleRegistrationCountry })
  const { data: countryProfile } = useCountryProfile(country)
  // Task 13 — which usage dimension(s) this vehicle tracks, driving the
  // odometer vs. engine-hours field visibility below. Defaults mirror
  // getUsageTracking's own distance-primary default so the form doesn't
  // flash the wrong field before the vehicle fetch resolves.
  const [vehicleUsageUnit, setVehicleUsageUnit] = useState<string>('distance')
  const [vehicleSecondaryUsageEnabled, setVehicleSecondaryUsageEnabled] = useState<boolean>(false)
  const { units } = useUnitPreference()
  const moneyDigits = useCurrencyDigits()
  const locale = useLanguageLocale()
  // Per-quantity adapters. The binary `system` is D8-collapsed from VOLUME, so
  // it cannot answer for the odometer or the outside temperature: a client
  // resolving `{volume: 'L', distance: 'mi'}` reads 'metric' out of it for a
  // distance they chose in miles, and the field beside their litres was then
  // seeded, labelled and STORED as kilometres.
  const u = useUnitFormat()
  const { timeFormat } = useTimeFormat()
  const { user } = useAuth()

  // Initial render of the "More details" panel state — sticky per-user via
  // localStorage so users who use it always get it expanded.
  const [moreDetailsOpen, setMoreDetailsOpen] = useState<boolean>(() => {
    if (typeof window === 'undefined') return false
    try {
      return window.localStorage.getItem(MORE_DETAILS_KEY) === '1'
    } catch {
      return false
    }
  })

  const toggleMoreDetails = () => {
    setMoreDetailsOpen((prev) => {
      const next = !prev
      try {
        window.localStorage.setItem(MORE_DETAILS_KEY, next ? '1' : '0')
      } catch {
        // ignore
      }
      return next
    })
  }

  // Opened for an error, not by the user, so the saved preference stays as it was.
  const openMoreDetailsFor = (fields: readonly string[]): void => {
    if (fields.some((field) => MORE_DETAILS_FIELDS.has(field))) setMoreDetailsOpen(true)
  }

  // OBC suggestion state — populated when the user clicks "Auto-fill from
  // last drive" and an OBC value can be matched to filled_at.
  const [obcSuggestion, setObcSuggestion] = useState<ObcSuggestion | null>(null)
  const [obcLoading, setObcLoading] = useState(false)
  const [obcMessage, setObcMessage] = useState<string | null>(null)
  const [hasLinkedTrailers, setHasLinkedTrailers] = useState(false)
  const [receiptDraft, setReceiptDraft] = useState<FuelReceiptDraft | null>(null)
  const [receiptMessage, setReceiptMessage] = useState<string | null>(null)
  const [receiptText, setReceiptText] = useState('')
  // An accepted receipt's odometer and amounts, waiting to land in the boxes the vehicle shows.
  const [pendingReceipt, setPendingReceipt] = useState<FuelReceiptDraft | null>(null)
  const receiptFileRef = useRef<HTMLInputElement>(null)
  // Receipts picked or read on a new fill-up, uploaded once it's saved.
  const [receiptFiles, setReceiptFiles] = useState<PendingFile[]>([])
  const [attachmentRefreshKey, setAttachmentRefreshKey] = useState(0)
  // The list rows carry attachment counts, so every upload or delete refreshes them.
  const refreshFuelRecords = useRefreshFuelRecords(vin)

  useEffect(() => {
    if (record) return
    let cancelled = false
    void import('../services/vehicleService').then(({ default: vehicleService }) =>
      vehicleService
        .listTowedTrailers(vin)
        .then((list) => {
          if (!cancelled) setHasLinkedTrailers(list.length > 0)
        })
        .catch(() => {
          if (!cancelled) setHasLinkedTrailers(false)
        }),
    )
    return () => {
      cancelled = true
    }
  }, [vin, record])

  // /settings is admin-only, so reading the flag from there hid the receipt
  // panel from every non-admin. The key is on the public whitelist instead.
  // Off while loading and after a failed read. An edit never shows the panel,
  // so it doesn't ask.
  const llmReceiptEnabled =
    usePublicSettingsQuery(selectReceiptParseEnabled, { enabled: !record }).data === true

  // `labelKey` is translated at render time; the fraction labels are numerals
  // and stay as-is (they are not prose).
  const FILL_LEVEL_PRESETS = [
    { label: null, labelKey: 'fuelRecordForm.fillLevelFull', value: 100 },
    { label: '3/4', labelKey: null, value: 75 },
    { label: '1/2', labelKey: null, value: 50 },
    { label: '1/4', labelKey: null, value: 25 },
  ] as const

  // Zod bakes its messages in at construction, so the schema is rebuilt when
  // the language changes. Only the resolver depends on it — no fetch, no
  // reset() — so a rebuild can't discard what the user typed. `units` is in
  // there too: the price cap converts the typed price to $/L or $/kg first.
  // The temperature formatter lets the outside temp's range read in the user's unit.
  // The lines' state comes from further down the form, so the schema reads it when it runs.
  const lineStateRef = useRef<FuelLineState>({ editable: true, keptLitres: () => undefined })
  const keptVolumeRef = useRef<KeptVolume>(() => undefined)
  const schema = useMemo(
    () => makeFuelRecordSchema(t, units, u.temperature, u.distance, () => lineStateRef.current, () => keptVolumeRef.current),
    [t, units, u.temperature, u.distance],
  )

  // Conditional field visibility based on fuel_type
  const isElectric = vehicleFuelType?.toLowerCase().includes('electric')
  const isPropane = vehicleFuelType?.toLowerCase().includes('propane')

  const isDiesel = isDieselFuelType(vehicleFuelType)
  // Litres and kWh follow both fuels, so a range-extender EV (electric + petrol) gets
  // a litres box and a petrol + electric plug-in gets a kWh one. The rest stays on the primary.
  const fuels = [vehicleFuelType.toLowerCase(), ...(vehicleFuelTypeSecondary ? [vehicleFuelTypeSecondary.toLowerCase()] : [])]
  const showGallons = fuels.some((fuel) => !fuel.includes('electric') || fuel.includes('hybrid'))
  const showKwh = fuels.some((fuel) => fuel.includes('electric') || fuel.includes('hybrid'))
  const showPropane = isPropane
  // The economy reads a missed entry the way the server does, so a car that takes fuel and
  // plugs in asks which one was missed, and the save is shaped to match (#337). A plain
  // hybrid can't plug in, even one the decoder gave an electric second fuel.
  const takesBoth = showGallons && fuels[0] !== 'hybrid' && fuels.some((fuel) => fuel.includes('electric') || fuel === 'plugin_hybrid')
  // A new one starts on the fill-up. An edit starts where the server reads it, and says so
  // before the vehicle loads too. After that a car with one box misses its own energy.
  const [missedKind, setMissedKind] = useState<'fuel' | 'charge'>(() => (record && readsAsCharge(record) ? 'charge' : 'fuel'))
  const shownKind: 'fuel' | 'charge' = takesBoth || !vehicleLoaded ? missedKind : isElectric ? 'charge' : 'fuel'
  // The tank's ethanol box shows on a flex vehicle's fill-ups, or wherever a figure is already
  // stored so it stays visible and clearable (0 counts). Not on a charge or a propane bottle.
  // In lines mode the hidden top boxes aren't the entry, and lines are liquid by construction (R22).
  const tankBoxShows = useCallback((entry: EntryFields, lined: boolean): boolean =>
    (isFlexFuel && (lined || !entryIsNonLiquid(entry, shownKind, record))) || record?.tank_ethanol_pct != null, [isFlexFuel, shownKind, record])
  // Set once someone picks the fuel by hand or a receipt does; until then a new one follows the boxes.
  const fuelPickedRef = useRef(false)
  // Once the vehicle loads, a basis is offered where its amount box shows (a propane vehicle
  // always shows litres too), per tank and per weight always, and an edit keeps its stored one.
  // Before that every basis is, since the boxes are only a guess.
  const basisOffered = useCallback((basis: unknown): boolean =>
    !vehicleLoaded || basis === 'per_tank' || basis === 'per_weight' || (record != null && basis === record.price_basis) ||
    (basis === 'per_volume' ? showGallons : basis === 'per_kwh' && showKwh), [vehicleLoaded, record, showGallons, showKwh])
  // Wherever the litres box shows, so a range-extender EV can mark a partial too.
  const showFullTankCheckbox = showGallons
  const showHaulingCheckbox = !isElectric
  const showDefLevel = isDiesel

  // On a new record a box the vehicle doesn't show is left out before validation, so a bad
  // number left in it can't block the save with nothing on screen, and it never posts or
  // counts as the amount. An edit checks and sends what it loaded.
  const resolver = useMemo<Resolver<FuelRecordFormData>>(() => {
    const zod = zodResolver(schema) as Resolver<FuelRecordFormData>
    // A charge hides the petrol grades (a missed one, or one whose fuel is electric), so
    // whatever's left in them isn't checked. They go back in as they were: a missed charge's
    // save drops them, an untouched edit keeps what's stored.
    const validate: Resolver<FuelRecordFormData> = async (values, context, options) => {
      const charge = (takesBoth && values.missed_fillup && missedKind === 'charge') || values.fuel_type_used === 'electric'
      if (!charge) return zod(values, context, options)
      // An empty select reads as none, as the schema would have it.
      const kept = <T,>(value: T | ''): T | undefined => (value === '' ? undefined : value)
      const grades = { octane: values.octane, octane_scale: kept(values.octane_scale), diesel_grade: kept(values.diesel_grade), fuel_grade: kept(values.fuel_grade) }
      const result = await zod({ ...values, octane: undefined, octane_scale: undefined, diesel_grade: undefined, fuel_grade: undefined }, context, options)
      return Object.keys(result.errors).length ? result : { values: { ...(result.values as FuelRecordFormData), ...grades }, errors: {} }
    }
    const checked: Resolver<FuelRecordFormData> = record ? validate : (values, context, options) => {
      // Same for a grade box the fuel doesn't show: one kept while a plug-in's fuel follows the
      // boxes, or the last fill-up's octane on a fuel without one, isn't checked or sent. Before
      // the vehicle loads, or after it failed to, every grade counts, as every amount does there.
      const known = vehicleLoaded && !vehicleFailed
      const boxes = known ? gradeBoxes(values.fuel_type_used || vehicleFuelType, countryProfile) : { octane: true, diesel: true, label: true }
      return validate(
        {
          ...values,
          liters: showGallons ? values.liters : undefined,
          // Only litres can hold a value while hidden (the pre-load layout); kWh and propane match for symmetry.
          kwh: showKwh ? values.kwh : undefined,
          propane_liters: showPropane ? values.propane_liters : undefined,
          octane: boxes.octane ? values.octane : undefined,
          octane_scale: boxes.octane ? values.octane_scale : undefined,
          diesel_grade: boxes.diesel ? values.diesel_grade : undefined,
          fuel_grade: boxes.label ? values.fuel_grade : undefined,
        },
        context,
        options
      )
    }
    // A hidden tank box isn't checked, on an edit too: a bad number left in it would block a
    // charge's save with nothing on screen to fix. The save leaves its key out.
    // Lines mode skips what it doesn't render, like a hidden box.
    return (values, context, options) => {
      const lined = holdsLines(values)
      const shown = lined ? { ...values, ...NOT_IN_LINES_MODE } : values
      return checked(tankBoxShows(values, lined) ? shown : { ...shown, tank_ethanol_pct: undefined }, context, options)
    }
  }, [schema, record, showGallons, showKwh, showPropane, takesBoth, missedKind, vehicleLoaded, vehicleFailed, vehicleFuelType, countryProfile, tankBoxShows])

  /**
   * The canonical origin of each unit-bearing field this form seeds.
   *
   * A display unit that only formats corrupts data (binding decision D2): a
   * stored 72420.3 km reads as 45000 mi, and 45000 mi converts back to
   * 72420.3 km only by luck of the rounding. `seedUnitField` records what each
   * field was populated from so `canonicalFromUnitField` can hand that value
   * straight back when the field still reads what it was seeded with, and a
   * user who opens a record to change the notes does not rewrite the odometer.
   *
   * Seeded through a lazy `useState` for the same reason `defaultValues` is
   * computed once: an origin that moved on re-render would stop being an
   * origin.
   *
   * ★ VOLUME IS HERE NOW, and the comment it replaces said the two were
   * "deliberately NOT here; they are react-hook-form number fields whose own
   * round trip Task 2 already made exact". It was not exact. Task 2 put both
   * on the resolved `UnitSet`, which settled WHICH gallon they convert
   * through and left the round trip reconverting a rounded display: a stored
   * 37.9 L seeded a US-gallon field as 10.01 and came back 37.892 on a save
   * that touched nothing. Ruling R4 gives that shift to plan 3b task 7.
   * PRICE is one field over, in `priceOrigin`, because a price origin also
   * carries the basis its number was read under and this record's shape
   * cannot express that.
   *
   * ★ The setter has two callers. `acceptUnitField` is where a canonical value
   * arriving after mount gets seeded; see its docstring for why that is a second
   * seed rather than an edit. `removeFuelLine` hands the last fuel line's litres
   * origin back to `liters` (#344), which moves an origin with its value rather
   * than seeding one. Nothing else moves an origin, so the six still change only
   * when the value behind them does.
   *
   * ★ The spelling gap this used to rest a precision pin on is now closed in
   * the helper. `canonicalFromUnitField` decided "the user did not touch this"
   * by string comparison against `toInputValue`, i.e. `toFixed(precision)`.
   * The temperature field HOLDS that string; the odometer is a
   * react-hook-form NUMBER, so its submit could only offer `String(number)`, and
   * the two spellings agreed only because `mi` and `km` carry no decimals.
   * Phase 3b task 3 hit the same gap on propane's two-decimal mass field,
   * where the sidestep does not reach, and made the helper compare the
   * QUANTITY instead. The `UNIT_ADAPTERS.mi.precision` pin in
   * FuelRecordForm.mixedUnits.test.tsx is kept as documentation of the
   * displayed precision, not as the thing holding this together.
   */
  const [unitOrigins, setUnitOrigins] = useState<{
    odometer_km: UnitFieldOrigin
    outside_temp_c: UnitFieldOrigin
    obc_l_per_100km: UnitFieldOrigin
    obc_avg_speed_kmh: UnitFieldOrigin
    liters: UnitFieldOrigin
    propane_liters: UnitFieldOrigin
  }>(() => ({
    odometer_km: seedUnitField(readNumber(record?.odometer_km), u.distance),
    outside_temp_c: seedUnitField(readNumber(record?.outside_temp_c), u.temperature),
    obc_l_per_100km: seedUnitField(readNumber(record?.obc_l_per_100km), u.consumption),
    obc_avg_speed_kmh: seedUnitField(readNumber(record?.obc_avg_speed_kmh), u.speed),
    liters: seedUnitField(readNumber(record?.liters), u.volume),
    propane_liters: seedUnitField(readNumber(record?.propane_liters), u.volume),
  }))

  // A price with no basis opens on migration 084's reading: per litre beside litres or propane, per kWh
  // beside kWh alone. Seeded raw, it opened per volume, and a gallon save divided it by the gallon.
  const seededBasis = storedPriceBasis(record ?? {})
  /**
   * The price field's canonical origin, and the basis its number was read as.
   *
   * ★ SEPARATE FROM `unitOrigins` BECAUSE A PRICE ORIGIN IS NOT A QUANTITY
   * ORIGIN. `price_basis` is a `<select>` on this very form, so a user can move
   * the denominator from `per_volume` to `per_weight` without touching the
   * number, and the same characters then mean a different quantity.
   * `canonicalFromPriceField` compares the basis as well as the value, which is
   * what stops an untouched-looking field from storing a $/gal figure as $/lb.
   */
  const [priceOrigin, setPriceOrigin] = useState<PriceFieldOrigin>(() =>
    seedPriceField(record?.price_per_unit, units, seededBasis)
  )
  // Set once the basis is picked by the user or by a price that arrives with one, so the
  // fill rule and a late vehicle can't overwrite it.
  const basisChosenRef = useRef(false)
  // Set when the user picks one in the select, which a vehicle loading later may not offer.
  const basisPickedRef = useRef(false)
  // The basis an accepted receipt or station price is quoted per, until the price is retyped.
  const acceptedPriceBasisRef = useRef<string | null>(null)
  // A lined record's fuels, each seeded with its own origins (#344). Older cached records have no lines.
  const [seededLines] = useState(() => seedFuelLines(record?.lines, units, u.volume))

  const {
    register,
    control,
    handleSubmit,
    formState: { errors, isSubmitting },
    setValue,
    watch,
    getValues,
    subscribe,
    unregister,
    setError: setFieldError,
    clearErrors,
  } = useForm<FuelRecordFormData>({
    resolver,
    defaultValues: {
      date: formatDateForInput(record?.date),
      // Immediately overwritten by the sub-field mirror effect below once
      // filledTime seeds on mount — this is just the RHF key placeholder.
      filled_at: '',
      // Seeded in `units.distance`, and the submit converts back through the
      // SAME adapter. `readNumber('')` is undefined, which is the empty field.
      odometer_km: readNumber(unitOrigins.odometer_km.display),
      // Engine hours are dimensionless — no unit conversion regardless of system.
      engine_hours: readNumber(record?.engine_hours),
      // Seeded in `units.volume`, and the submit reads both back through the
      // SAME origins: a seed on one gallon and a submit on another rewrites a
      // record the user only opened (defect L1), and a submit that reconverts
      // its own seed's rounding does it again by a smaller amount (R4).
      liters: readNumber(unitOrigins.liters.display),
      propane_liters: readNumber(unitOrigins.propane_liters.display),
      kwh: readNumber(record?.kwh),
      soc_start_pct: readNumber((record as { soc_start_pct?: number | string | null })?.soc_start_pct),
      soc_end_pct: readNumber((record as { soc_end_pct?: number | string | null })?.soc_end_pct),
      charge_level: (record as { charge_level?: 'L1' | 'L2' | 'DCFC' | null })?.charge_level ?? undefined,
      charge_location: (record as { charge_location?: 'home' | 'public' | null })?.charge_location ?? undefined,
      battery_soh_pct: readNumber((record as { battery_soh_pct?: number | string | null })?.battery_soh_pct),
      price_per_unit: readNumber(priceOrigin.display),
      price_basis: (seededBasis as 'per_volume' | 'per_weight' | 'per_kwh' | 'per_tank' | null) ?? undefined,
      cost: readNumber(record?.cost),
      rebate: readNumber(record?.rebate),
      fuel_type_used: record?.fuel_type_used as FuelRecordFormData['fuel_type_used'] ?? undefined,
      // #164 — octane is dimensionless; the grade is an enum. Create-mode
      // prefill from the last fill-up happens in an effect below.
      octane: readNumber((record as { octane?: number | null })?.octane),
      // B4 — an edit keeps the stored pair; a legacy null stays null until the
      // person picks a scale. A new fill-up gets the profile's in an effect.
      octane_scale: isOctaneScale(record?.octane_scale) ? record.octane_scale : undefined,
      tank_ethanol_pct: readNumber(record?.tank_ethanol_pct),
      diesel_grade: (record as { diesel_grade?: 'onroad' | 'offroad' | null })?.diesel_grade ?? undefined,
      // #211 — only a label the vocabulary knows; anything else is left
      // blank rather than failing validation on a field the user never saw.
      fuel_grade: isFuelGrade(record?.fuel_grade) ? record.fuel_grade : undefined,
      is_full_tank: record?.is_full_tank ?? true,
      missed_fillup: record?.missed_fillup ?? false,
      is_hauling: record?.is_hauling ?? false,
      notes: record?.notes || '',
      // Issue #69 — pre-fill from user defaults on create only
      payment_method: record
        ? (record.payment_method as FuelRecordFormData['payment_method'] ?? undefined)
        : (user?.default_payment_method as FuelRecordFormData['payment_method'] ?? undefined),
      trip_type: record
        ? (record.trip_type as FuelRecordFormData['trip_type'] ?? undefined)
        : (user?.default_trip_type as FuelRecordFormData['trip_type'] ?? undefined),
      station_address_book_id: readNumber(record?.station_address_book_id),
      station_name_freetext: record?.station_name_freetext || '',
      // A station with freetext and no FK IS a one-time visit — the flag isn't
      // stored, it's implied by that shape. Seeding a flat `false` left the box
      // unchecked on such a record, so editing it promoted a stop the user had
      // deliberately kept out of the address book (issue #108).
      one_time_visit: !record?.station_address_book_id && !!record?.station_name_freetext,
      driver_user_id: readNumber(record?.driver_user_id),
      driver_name_freetext: record?.driver_name_freetext || '',
      outside_temp_c: unitOrigins.outside_temp_c.canonical ?? undefined,
      // Seeded in `units.consumption` and `units.speed`, and the submit
      // converts back through the SAME adapters. Storage is L/100km and km/h;
      // an MPH client reading 100 km/h as 60 and having 60 stored back was a
      // 38% error in a field nothing on this screen even hinted was metric.
      obc_l_per_100km: readNumber(unitOrigins.obc_l_per_100km.display),
      obc_avg_speed_kmh: readNumber(unitOrigins.obc_avg_speed_kmh.display),
      // Phase 3.7 — field accepts HH:MM or HH:MM:SS strings as well as
      // raw seconds; default to the stored canonical seconds as a
      // string so users can either edit verbatim or paste a fresh
      // OBC reading. Empty string for new records.
      obc_trip_duration_s:
        record?.obc_trip_duration_s != null
          ? String(record.obc_trip_duration_s)
          : '',
      lines: seededLines.values,
    },
  })

  const fuelLines = useFuelLines({ control, subscribe, setValue, seeded: seededLines.origins, units, volume: u.volume })
  // Lines mode: the form holds 2 or 3 fuels, and they stand in for the amount boxes.
  const linesMode = fuelLines.fields.length >= 2
  // The lines are only the user's to fix on a flex car, as the editor shows them. A volume still
  // as seeded is checked at its stored litres, since a tiny one shows as 0 in gallons.
  const lineOrigins = fuelLines.origins
  useEffect(() => {
    lineStateRef.current = {
      editable: isFlexFuel,
      keptLitres: (index, liters) => storedWhileUnchanged(liters, lineOrigins[index]?.liters),
    }
  }, [isFlexFuel, lineOrigins])
  // The top volume reads as stored while it holds its seed too, so 9999.998 L shown as 10000 still saves.
  useEffect(() => {
    keptVolumeRef.current = (liters) => storedWhileUnchanged(liters, unitOrigins.liters)
  }, [unitOrigins.liters])

  // Fill-up time is entered as a time-of-day; the date comes from the record's
  // own `date` field (issue #109 follow-up). Seed the display string from the
  // stored canonical time, in the user's format.
  const [filledTime, setFilledTime] = useState(() =>
    formatTimeForInput(splitFilledAt(record?.filled_at).time, timeFormat),
  )
  const recordDate = watch('date')

  // Mirror the recombined value into RHF so watchers (e.g. OBC suggestion) see
  // it live. NOT the source of truth for submission — onSubmit recomputes.
  useEffect(() => {
    setValue('filled_at', joinFilledAt(recordDate, normalizeTime(filledTime, timeFormat)), {
      shouldValidate: false,
    })
  }, [recordDate, filledTime, timeFormat, setValue])

  // Fetch vehicle data to get fuel_type
  useEffect(() => {
    const fetchVehicle = async () => {
      try {
        // A GET that never answers would hold an edit's Update for good, so it times out as a failure.
        const response = await api.get(`/vehicles/${vin}`, { timeout: 15_000 })
        const vehicleData: Vehicle & { fuel_type_secondary?: string | null } = response.data

        // Store fuel_type for conditional rendering
        setVehicleFuelType(vehicleData.fuel_type || '')
        setVehicleFuelTypeSecondary(vehicleData.fuel_type_secondary || '')
        setIsFlexFuel(vehicleData.is_flex_fuel === true)
        setVehicleRegistrationCountry(vehicleData.registration_country ?? null)
        // Task 13 — usage-dimension fields, for odometer/engine-hours field visibility.
        setVehicleUsageUnit(vehicleData.usage_unit || 'distance')
        setVehicleSecondaryUsageEnabled(!!vehicleData.secondary_usage_enabled)

        // Auto-populate the fuel dispensed from the vehicle's primary fuel
        // when creating. The select below is only rendered for multi-fuel
        // vehicles, so for everyone else this is what puts a fuel type on the
        // record at all. Guarded on the enum: a vehicle carrying a legacy
        // off-vocabulary value would otherwise fail the form's own validation.
        // A fuel type already there came from a receipt accepted before load, so it stays.
        if (!record && vehicleData.fuel_type && !getValues('fuel_type_used')) {
          const primary = vehicleData.fuel_type as FuelRecordFormData['fuel_type_used']
          if (FUEL_TYPE_VALUES.includes(primary as (typeof FUEL_TYPE_VALUES)[number])) {
            setValue('fuel_type_used', primary)
          }
        }
      } catch {
        // Silent fail - non-critical auto-populate
        setVehicleFailed(true)
      } finally {
        setVehicleLoaded(true)
      }
    }
    fetchVehicle()
  }, [vin, record, setValue, getValues])

  // #164 — create-mode prefill: people buy the same fuel at the same pump,
  // so seed octane / diesel grade from the newest fill-up (client-side, the
  // existing list endpoint). A field the user has TOUCHED is never seeded —
  // "currently empty" is not enough, because typing and then clearing before
  // the fetch resolves is a deliberate clear the prefill must not undo
  // (codex code review R1-M4). The subscription marks any octane/diesel_grade
  // change, including the form's own setValue calls, which is fine: those all
  // happen after (prefill itself, and the hidden-field clears below).
  const gradeTouchedRef = useRef({ octane: false, diesel_grade: false, fuel_grade: false })
  // B4 — set only by the person picking a scale, never by the form's own
  // seeding, so the profile default and the last fill-up's pair can still
  // fill an untouched scale whichever of the two arrives first.
  const scaleChosenRef = useRef(false)
  useEffect(() => {
    const subscription = watch((_, { name }) => {
      if (name === 'octane') gradeTouchedRef.current.octane = true
      if (name === 'diesel_grade') gradeTouchedRef.current.diesel_grade = true
      if (name === 'fuel_grade') gradeTouchedRef.current.fuel_grade = true
    })
    return () => subscription.unsubscribe()
  }, [watch])

  useEffect(() => {
    if (record) return
    let cancelled = false
    void api
      .get(`/vehicles/${vin}/fuel`)
      .then((res) => {
        if (cancelled) return
        const last = (res.data?.records ?? [])[0] as
          | {
              octane?: number | null
              octane_scale?: string | null
              diesel_grade?: 'onroad' | 'offroad' | null
              fuel_grade?: string | null
            }
          | undefined
        if (!last) return
        if (last.octane != null && !gradeTouchedRef.current.octane && getValues('octane') == null) {
          setValue('octane', last.octane)
          // B4 — the number and its scale travel together.
          if (isOctaneScale(last.octane_scale) && !scaleChosenRef.current) {
            setValue('octane_scale', last.octane_scale)
          }
        }
        if (
          last.diesel_grade != null &&
          !gradeTouchedRef.current.diesel_grade &&
          !getValues('diesel_grade')
        ) {
          setValue('diesel_grade', last.diesel_grade)
        }
        // #211 — same pump, same label.
        if (
          isFuelGrade(last.fuel_grade) &&
          !gradeTouchedRef.current.fuel_grade &&
          !getValues('fuel_grade')
        ) {
          setValue('fuel_grade', last.fuel_grade)
        }
      })
      .catch(() => {
        // Silent fail — prefill is a convenience, never a blocker.
      })
    return () => {
      cancelled = true
    }
  }, [vin, record, setValue, getValues, watch])

  // Station autocomplete state — drives both the textbox and the FK pick.
  // Seed from the resolved `station_name`, not the freetext: picking an
  // address-book station stores the FK and leaves freetext null, so seeding
  // from freetext showed a blank box on edit and looked like the station had
  // never saved (issue #108). `station_name` covers both storage shapes.
  const [stationText, setStationText] = useState<string>(record?.station_name || '')
  // The saved station this fill-up points at — from the record, or picked this
  // session. It is the baseline the typed text is compared against, so it holds
  // steady while the text diverges; `station_address_book_id` in form state is
  // the live answer to "still linked?" and is what actually gets submitted.
  const [linkedStation, setLinkedStation] = useState<{ id: number; name: string } | null>(
    record?.station_address_book_id && record?.station_name
      ? { id: record.station_address_book_id, name: record.station_name }
      : null,
  )
  const hasLinkedStation = !!watch('station_address_book_id')
  const linkedStationId = watch('station_address_book_id')
  // #211 — the pump prices at the linked station, where the country profile
  // names a source (France today). Asked only with a station and a source.
  const fuelPriceSource = countryProfile?.data_sources?.fuel_prices ?? null
  const fuelPrices = useFuelPrices(
    typeof linkedStationId === 'number' ? linkedStationId : null,
    country,
    !!fuelPriceSource && hasLinkedStation
  )
  // Phase 3.4 quick-add modal — opened from the autocomplete's "+ Add"
  // footer when the user types a station name not in the address book.
  const [quickAddOpen, setQuickAddOpen] = useState(false)
  const [quickAddName, setQuickAddName] = useState('')

  // Outside temperature display state. The backend stores canonical Celsius
  // (`outside_temp_c`) and the form's own field holds that canonical value;
  // this string is what the user reads and types, in `units.temperature`.
  // Fahrenheit is the one AFFINE token in the set, so its conversion is the
  // adapter's business and never a local `9/5 + 32`. It lives up here, not in
  // More details, so unreadable text is still there when that section reopens.
  const [outsideTempDisplay, setOutsideTempDisplay] = useState<string>(
    () => toReadersNotation(unitOrigins.outside_temp_c.display)
  )
  const changeOutsideTemp = (raw: string): void => {
    setOutsideTempDisplay(raw)
    // A lone sign is a negative on its way, so no error yet. It's
    // still not a number, so a save with it left there is refused.
    if (/^\s*[+-]\s*$/.test(raw)) {
      clearErrors('outside_temp_c')
      setValue('outside_temp_c', INVALID_NUMBER as unknown as number)
      return
    }
    // Re-typing the seeded reading isn't an edit of the quantity,
    // so it hands back the stored Celsius, not a round trip.
    const next =
      parseDecimalInput(raw, getActiveDecimalMark()).kind === 'invalid'
        ? INVALID_NUMBER
        : (canonicalFromTypedUnitField(raw, unitOrigins.outside_temp_c, u.temperature) ?? undefined)
    setValue('outside_temp_c', next as unknown as number, { shouldValidate: true })
  }
  // Closing More details hides the box while its text stays here. Text the old mark
  // read as grouping reads the new way after a switch, and the reading has to follow.
  useMarkCarry((move, mark, before) => {
    const next = move(outsideTempDisplay)
    if (Object.is(readTextWith(next, mark), readTextWith(outsideTempDisplay, before))) setOutsideTempDisplay(next)
    else changeOutsideTemp(next)
  })
  const filledAt = watch('filled_at')
  const isMultiFuel = !!vehicleFuelTypeSecondary
  const obcAvailable = !!filledAt && filledAt.length > 0

  const handleStationSelect = (entry: AddressBookEntry | null) => {
    setLinkedStation(entry ? { id: entry.id, name: entry.business_name || '' } : null)
    if (entry) {
      setValue('station_address_book_id', entry.id, { shouldValidate: true })
      setValue('station_name_freetext', '', { shouldValidate: true })
      setValue('one_time_visit', false, { shouldValidate: true })
    }
  }

  const handleStationTextChange = (value: string) => {
    setStationText(value)
    // Text matching the linked station keeps (or restores) the link; anything
    // else means the user retyped over it, so the FK has to go or the record
    // keeps pointing at the old station (issue #108). Restoring matters as much
    // as clearing: typing a character and deleting it would otherwise leave the
    // link dropped and silently re-create the station on save.
    if (linkedStation && value === linkedStation.name) {
      setValue('station_address_book_id', linkedStation.id, { shouldValidate: true })
    } else {
      setValue('station_address_book_id', undefined, { shouldValidate: true })
    }
    setValue('station_name_freetext', value, { shouldValidate: true })
  }

  const fetchObcSuggestion = async () => {
    setObcMessage(null)
    setObcSuggestion(null)
    const at = getValues('filled_at')
    if (!at) return
    setObcLoading(true)
    try {
      const response = await api.get(
        `/vehicles/${vin}/fuel/obc-suggestion`,
        { params: { at } },
      )
      setObcSuggestion(response.data as ObcSuggestion)
    } catch (e: unknown) {
      // 404 = no matching session, surface a friendly message
      const err = e as { response?: { status?: number } }
      if (err?.response?.status === 404) {
        setObcMessage(t('fuel.obcNoSession'))
      } else {
        setObcMessage(t('common:error'))
      }
    } finally {
      setObcLoading(false)
    }
  }

  /**
   * Seed one unit-bearing react-hook-form field from a canonical value that
   * arrived AFTER mount, recording where it came from.
   *
   * ★ THE WHOLE POINT IS THAT THE TWO WRITES ARE ONE ACT. A value handed to
   * the form by the API (an OBC suggestion, a parsed receipt) is canonical, so
   * landing it is a second SEED and not a user edit: it needs the same
   * conversion the load-time seed does AND a fresh origin. Leave the load-time
   * origin in place and the next submit reads the rounded display as a change
   * and converts it back, so an accepted 8 L/100km is stored as 8.00047619048
   * for an MPG client. Setting the value without the origin is therefore not a
   * smaller version of this, it is the defect; there is no call site where one
   * without the other is right, which is why they live in one function rather
   * than in a convention.
   *
   * ★ It covers EVERY react-hook-form quantity origin, not just the two the
   * task that wrote it added. The receipt path used to inline the value half
   * and skip the origin half, so a draft odometer between two whole miles came
   * back rounded; that was one unguarded seed sitting beside a guarded one,
   * which is how the next unit-bearing field would have learned the wrong
   * idiom. Task 7 added `liters`, which the receipt path was landing the same
   * unguarded way, and `propane_liters` for symmetry: a name in this union with
   * no caller is cheaper than the next accepted draft reaching for `setValue`.
   * `outside_temp_c` is the one origin it cannot take: that field holds its
   * canonical value in react-hook-form and its display in a separate string
   * state, so it is written through `setOutsideTempDisplay` instead. See the
   * deferral note on that field's `<Field>` below. PRICE cannot use it either,
   * for a different reason: its origin carries a basis, so it has its own
   * `acceptPriceField` below.
   *
   * An absent value writes nothing rather than clearing the field, and that
   * covers two cases in one: a `null` from the API, and a quantity with no
   * finite display for the value (`mpg` is reciprocal, so a canonical zero
   * gives `toInputValue` nothing to return).
   *
   * @param name The form field to seed.
   * @param canonical The value in canonical units, or undefined for none.
   * @param quantity The formatter for that field's quantity.
   */
  const acceptUnitField = useCallback((
    name: 'odometer_km' | 'obc_l_per_100km' | 'obc_avg_speed_kmh' | 'liters' | 'propane_liters',
    canonical: number | undefined,
    quantity: QuantityFormat
  ) => {
    const origin = seedUnitField(canonical, quantity)
    const display = readNumber(origin.display)
    if (display === undefined) return
    setValue(name, display, { shouldValidate: true })
    setUnitOrigins((prev) => ({ ...prev, [name]: origin }))
  }, [setValue])

  /**
   * Seed the price field from a canonical price that arrived after mount.
   *
   * The price mirror of `acceptUnitField`, and it exists for the identical
   * reason: the parsed receipt used to `setValue` the converted price and leave
   * the load-time origin in place, so the next submit read the rounded display
   * as an edit and reconverted it. Its basis is `per_volume` because that is
   * what the parser reports; passing it explicitly is what makes the origin
   * comparable against whatever basis the user submits under.
   *
   * @param canonical The price in canonical $/L, or undefined for none.
   */
  const acceptPriceField = (canonical: number | undefined, basis: 'per_volume' | 'per_kwh' = 'per_volume') => {
    const origin = seedPriceField(canonical, units, basis)
    const display = readNumber(origin.display)
    if (display === undefined) return
    // The basis says what the price is per. Left on an EV's per kWh, the submit would
    // read a per-gallon number as a per-kWh price.
    basisChosenRef.current = true
    acceptedPriceBasisRef.current = basis
    setValue('price_basis', basis, { shouldValidate: true })
    setValue('price_per_unit', display, { shouldValidate: true })
    setPriceOrigin(origin)
  }

  /** A pump price from the station's own report: per litre, in the
   *  provider's currency, which is the household's in the country it serves. */
  const acceptStationPrice = (price: FuelPrice) => {
    const amount = Number(price.price)
    if (!Number.isFinite(amount)) return
    acceptPriceField(amount)
  }

  /** A station price as money per the household's volume unit: the same
   *  conversion the price field itself goes through, so a gallon account
   *  reads a per-gallon figure beside its per-gallon field. */
  const formatStationPrice = (price: FuelPrice) => {
    const perLitre = Number(price.price)
    const display = readNumber(seedPriceField(perLitre, units, 'per_volume').display) ?? perLitre
    const money = formatCurrency(display, {
      currencyCode: fuelPrices.data?.currency ?? 'EUR',
      locale,
      fractionDigits: 3,
      zeroIsValid: true,
    })
    return `${money} / ${UnitFormatter.getVolumeUnit(units)}`
  }

  const acceptObcSuggestion = () => {
    if (!obcSuggestion) return
    // The suggestion is canonical by contract: `routes/fuel.py` derives
    // L/100km from the drive session's own litres and kilometres and reads its
    // km/h average.
    acceptUnitField('obc_l_per_100km', readNumber(obcSuggestion.obc_l_per_100km), u.consumption)
    acceptUnitField('obc_avg_speed_kmh', readNumber(obcSuggestion.obc_avg_speed_kmh), u.speed)
    if (obcSuggestion.obc_trip_duration_s != null) {
      // Field is now a string (Phase 3.7); coerce the suggested seconds.
      setValue('obc_trip_duration_s', String(obcSuggestion.obc_trip_duration_s))
    }
    setObcSuggestion(null)
  }

  const receiptNotAttachable = (name: string): string => t('fuel.receiptNotAttachable', { name })

  const parseReceipt = async (file?: File | null) => {
    setReceiptMessage(null)
    setReceiptDraft(null)
    if (!receiptText.trim() && !file) {
      setReceiptMessage(t('fuel.receiptNeedInput'))
      return
    }
    // Typed before the read too, or the server reads an empty type as octet-stream and calls it unattachable.
    const sent = file ? normalizedAttachment(file) : null
    const formData = new FormData()
    if (receiptText.trim()) formData.append('text', receiptText.trim())
    if (sent) formData.append('file', sent)
    try {
      const result = await parseReceiptMutation.mutateAsync(formData)
      setReceiptDraft(result.draft)
      // The file read goes on the list to attach, once: reading it again replaces its row.
      if (sent) {
        const attachable = result.attachable === true
        setReceiptFiles((prev) => [
          ...prev.filter((entry) => entry.file !== sent),
          { file: sent, attachable, attach: true },
        ])
        // The row says so too, but it can sit out of sight on a phone.
        if (!attachable) toast.warning(receiptNotAttachable(sent.name))
      }
    } catch (e: unknown) {
      const err = e as { response?: { status?: number } }
      if (err?.response?.status === 403) {
        setReceiptMessage(t('fuel.receiptDisabled'))
      } else if (isPhotoTooLarge(e)) {
        setReceiptMessage(t('fuel.receiptPhotoTooLarge'))
      } else if (isReadTimedOut(e)) {
        setReceiptMessage(t('common:errors.readTimedOut'))
      } else {
        setReceiptMessage(detailOr(e, t('fuel.receiptParseError')))
      }
    } finally {
      if (receiptFileRef.current) receiptFileRef.current.value = ''
    }
  }

  // Boxes typed in after a receipt is accepted, which its held odometer and litres then leave
  // alone. The kWh box never shows before load, so it can't be typed in while one waits. The
  // price, rebate, basis and cost tell the held landing whether to total again: a cost typed
  // after them stays, and one typed before them doesn't stop the re-total.
  const typedSinceReceiptRef = useRef(new Set<string>())
  // Whether the top total is the form's own pump total, not one typed, kept from the record or
  // brought down from lines. A promote rebuilds that one from the pump, exactly.
  const autoTotalRef = useRef(false)
  // The gross a collapse or convert brought down, which volume times price can't rebuild, and the
  // top boxes as it left them. It only counts while all four still read that way, however they moved.
  const keptGrossRef = useRef<{ gross: number; boxes: TopBoxes } | undefined>(undefined)
  /** Remembers a gross beside the top boxes as they read now. */
  const keepGross = (gross: number | undefined): void => {
    keptGrossRef.current = gross === undefined ? undefined : { gross, boxes: topBoxes(getValues()) }
  }
  /** The kept gross while the top boxes still match it. Once one doesn't, it's gone. */
  const keptGross = (values: FuelRecordFormData): number | undefined => {
    const kept = keptGrossRef.current
    if (kept && sameTopBoxes(kept.boxes, topBoxes(values))) return kept.gross
    keptGrossRef.current = undefined
    return undefined
  }
  const writeAutoTotal = useCallback((total: number | undefined): void => {
    if (total === undefined) return
    autoTotalRef.current = true
    setValue('cost', total)
  }, [setValue])
  useOnUserEdit(subscribe, ['odometer_km', 'liters', 'price_per_unit', 'rebate', 'price_basis', 'cost'], (_values, name) => {
    // A price, rebate or basis typed after the cost gets to total again, so the cost mark goes.
    const typed = typedSinceReceiptRef.current
    if (name === 'price_per_unit' || name === 'rebate' || name === 'price_basis') typed.delete('cost')
    typed.add(name)
  })

  const acceptReceiptDraft = () => {
    if (!receiptDraft) return
    if (receiptDraft.date) setValue('date', receiptDraft.date, { shouldValidate: true })
    // The odometer and amounts go in once the vehicle has loaded (see the effect below).
    typedSinceReceiptRef.current.clear()
    setPendingReceipt(receiptDraft)
    if (receiptDraft.cost != null) {
      autoTotalRef.current = false
      setValue('cost', Number(receiptDraft.cost), { shouldValidate: true })
    }
    // A charge receipt's price is per kWh, and the rest are per litre. One the loaded vehicle has
    // no box for is dropped and the basis follows the fill rule; a held one is checked on load.
    const receiptBasis = receiptDraft.price_basis === 'per_kwh' ? 'per_kwh' : 'per_volume'
    if (basisOffered(receiptBasis)) acceptPriceField(readNumber(receiptDraft.price_per_unit), receiptBasis)
    if (isFuelType(receiptDraft.fuel_type_used)) {
      setValue('fuel_type_used', receiptDraft.fuel_type_used, { shouldValidate: true })
      fuelPickedRef.current = true
    }
    if (receiptDraft.notes) {
      setValue('notes', receiptDraft.notes, { shouldValidate: true })
    }
    if (receiptDraft.station_name) {
      setStationText(receiptDraft.station_name)
      setValue('station_name_freetext', receiptDraft.station_name, { shouldValidate: true })
      setValue('station_address_book_id', undefined, { shouldValidate: true })
    }
    setReceiptDraft(null)
    setReceiptText('')
  }

  // The box an edit's total is priced on for `basis`, read from the stored row so editing another
  // box can't move it: the basis's own stored amount, the other one it holds on a row saved on the
  // wrong basis, or its own box on a row that stored none. None per tank or weight. After a failed
  // GET every stored amount counts as shown.
  const editPricedBox = useCallback((basis: unknown, values: FuelRecordFormData): 'liters' | 'propane_liters' | 'kwh' | undefined => {
    if (!record || basis === 'per_tank' || basis === 'per_weight') return undefined
    const seen = (shown: boolean): boolean => shown || vehicleFailed
    const volumeBox = shownAmount(seen(showGallons), record.liters) !== undefined
      ? 'liters'
      : shownAmount(seen(showPropane), record.propane_liters) !== undefined ? 'propane_liters' : undefined
    const kwhBox = shownAmount(seen(showKwh), record.kwh) !== undefined ? 'kwh' : undefined
    const perKwh = basis === 'per_kwh'
    const own = perKwh ? kwhBox : volumeBox
    if (own) return own
    // A row saved on the wrong basis is priced on the other amount it holds, but only while the
    // basis it opened on is still on screen. After a switch it's the new one's box.
    const other = perKwh ? volumeBox : kwhBox
    if (other && (basis ?? 'per_volume') === (seededBasis ?? 'per_volume')) return other
    if (perKwh) return seen(showKwh) ? 'kwh' : undefined
    // Per volume's own box is the one a create prices: the litres when they hold an amount, else the propane.
    if (seen(showGallons) && shownAmount(true, values.liters) !== undefined) return 'liters'
    return seen(showPropane) ? 'propane_liters' : undefined
  }, [record, seededBasis, vehicleFailed, showGallons, showPropane, showKwh])

  // The auto total for these values, or undefined when there's none to work out.
  const totalFor = useCallback((values: FuelRecordFormData): number | undefined => {
    // Lines carry their own totals, and the summary takes the rebate off them.
    if (holdsLines(values)) return undefined
    let volumeNum: number | undefined
    if (record) {
      // A cleared or 0 priced box leaves the cost alone.
      const box = editPricedBox(values.price_basis, values)
      volumeNum = box ? shownAmount(true, values[box]) : undefined
    } else {
      // Same amounts the basis counts. A basis that still follows the fill is worked out here,
      // since the effect that moves it runs later.
      const volume = shownAmount(showGallons, values.liters) ?? shownAmount(showPropane, values.propane_liters)
      const energy = shownAmount(showKwh, values.kwh)
      const basis = basisChosenRef.current ? values.price_basis : basisFromFill(volume, energy, isElectric)
      // A price per tank or per lb isn't per the amount, so there's no total to work out. Nor is an
      // accepted price that hasn't been retyped once the basis is off the one it was quoted per.
      const accepted = acceptedPriceBasisRef.current
      if (basis === 'per_tank' || basis === 'per_weight' || (accepted !== null && basis !== accepted)) return undefined
      // Only the basis's own amount; with that box empty the submit says so instead.
      volumeNum = basis === 'per_kwh' ? energy : volume
    }
    const priceNum = readNumber(values.price_per_unit)
    if (volumeNum === undefined || priceNum === undefined) return undefined

    // Total Cost is the NET the driver actually paid: the pump's total less any rebate, in exact
    // cents and clamped at 0 so an over-large rebate can't go negative.
    return netFromGross(pumpTotal(volumeNum, priceNum), readNumber(values.rebate))
  }, [record, editPricedBox, showGallons, showPropane, showKwh, isElectric])

  // Total cost follows volume/energy, price and rebate on user edits only
  // (see useOnUserEdit). Reopening a record must leave its stored total
  // alone: a receipt is often not exactly volume by price, because a car
  // wash or a bag of ice rode along on the same swipe.
  // An edit made before the vehicle loads, kept with the values it left, since the priced box
  // depends on what the vehicle shows. Update waits until they've played out.
  const earlyEditsRef = useRef<Array<{ name: string; values: FuelRecordFormData }>>([])
  const editReadyRef = useRef(!record)
  const [editReady, setEditReady] = useState(!record)
  // A litres edit can move per volume's priced box between the litres and the propane, so an edit
  // totals when its box was the priced one before the change or is after it. Only the litres-first
  // leg reads the litres, and only on a row whose stored litres don't count, so it starts empty.
  const litresBeforeRef = useRef<FuelRecordFormData['liters']>(undefined)
  const editTotals = useCallback((name: string, values: FuelRecordFormData, before: FuelRecordFormData = values): boolean =>
    name === 'price_per_unit' || name === 'rebate' ||
    name === editPricedBox(values.price_basis, values) || name === editPricedBox(before.price_basis, before), [editPricedBox])
  useOnUserEdit(subscribe, ['liters', 'kwh', 'propane_liters', 'price_per_unit', 'price_basis', 'rebate', 'cost'], (values, name) => {
    // A retyped price is the user's, whatever basis it ends up under. Cleared here, before this
    // edit can total, since totalFor holds back an accepted price that's off its basis.
    if (name === 'price_per_unit') acceptedPriceBasisRef.current = null
    if (name === 'cost') autoTotalRef.current = false
    const kept = keptGross(values)
    const before = name === 'liters' ? { ...values, liters: litresBeforeRef.current } : values
    if (name === 'liters') litresBeforeRef.current = values.liters
    if (!editReadyRef.current) {
      earlyEditsRef.current.push({ name, values: { ...values } })
      return
    }
    if (name === 'rebate' && kept !== undefined) {
      setValue('cost', netFromGross(kept, readNumber(values.rebate)))
      // The new net is ours, so the kept boxes move with it.
      keepGross(kept)
      return
    }
    // An edit re-totals only on its priced box, the price and the rebate.
    if (name === 'cost' || (record && !editTotals(name, values, before))) return
    writeAutoTotal(totalFor(values))
  })

  // The basis message goes once there's a new answer to it: an amount, the missed box or the basis.
  useOnUserEdit(subscribe, ['liters', 'kwh', 'propane_liters', 'missed_fillup', 'price_basis'], () => clearErrors('price_basis'))

  const missed = watch('missed_fillup')
  // Until a missed box is touched here, an edit saves the record as it was stored.
  const missedTouchedRef = useRef(false)
  const liquidFuel = fuels.find((fuel) => isFuelType(fuel) && !fuel.includes('electric')) as FuelRecordFormData['fuel_type_used']
  const markMissed = (kind: 'fuel' | 'charge', checked: boolean): void => {
    setValue('missed_fillup', checked, { shouldDirty: true })
    if (checked) setMissedKind(kind)
    missedTouchedRef.current = true
    clearErrors('price_basis')
  }
  // The ticked box says which energy it was, so the fuel dispensed and a charge's petrol
  // grades hide rather than say another one. What they hold comes back on an untick.
  const showFuelUsed = isMultiFuel && !missed && !linesMode
  const gradesShown = !(missed && takesBoth && missedKind === 'charge') && !linesMode

  // The tank box, by the rule the resolver checks it by.
  const entry: EntryFields = {
    liters: watch('liters'),
    propane_liters: watch('propane_liters'),
    kwh: watch('kwh'),
    soc_start_pct: watch('soc_start_pct'),
    soc_end_pct: watch('soc_end_pct'),
    battery_soh_pct: watch('battery_soh_pct'),
    charge_level: watch('charge_level'),
    charge_location: watch('charge_location'),
    missed_fillup: missed,
    fuel_type_used: watch('fuel_type_used'),
    price_basis: watch('price_basis'),
  }
  const nonLiquidEntry = !linesMode && entryIsNonLiquid(entry, shownKind, record)
  const showTankEthanol = tankBoxShows(entry, linesMode)

  // Another fuel waits until nothing says charge, propane or missed, and the price is per volume.
  // A box the vehicle doesn't show can't be cleared, so it doesn't count; the save clears it.
  const addLineBlocked =
    !!missed ||
    (showKwh && [entry.kwh, entry.soc_start_pct, entry.soc_end_pct, entry.battery_soh_pct, entry.charge_level, entry.charge_location].some((value) => !isBlank(value))) ||
    (showPropane && !isBlank(entry.propane_liters)) ||
    (!isBlank(entry.price_basis) && entry.price_basis !== 'per_volume')

  /** The first press builds fuel 1 from the top boxes, origins and all, and adds an empty fuel 2. */
  const promoteToLines = (): void => {
    const values = getValues()
    const priceTyped = readNumber(values.price_per_unit)
    // A NULL basis with no litres stored still opens raw, so while the box holds it, it's read per litre here.
    const reseeded = priceOrigin.basis === null && priceOrigin.canonical !== null && unitFieldUnchanged(priceTyped ?? '', priceOrigin)
      ? seedPriceField(priceOrigin.canonical, units, 'per_volume')
      : undefined
    const litres = readNumber(values.liters)
    const price = reseeded ? readNumber(reseeded.display) : priceTyped
    const net = readNumber(values.cost)
    const rebate = readNumber(values.rebate)
    // A line's total is what the pump said, before the rebate. A gross a collapse kept is the real
    // one, so it goes first. Else a 0 total with a rebate might be the clamp hiding a rebate bigger
    // than the fill, so the pump total is the gross then, as it is when the form worked it out.
    const kept = keptGross(values)
    const clamped = net === 0 && (rebate ?? 0) > 0 && litres !== undefined && price !== undefined
    const auto = autoTotalRef.current && litres !== undefined && price !== undefined
    const gross = kept !== undefined
      ? kept
      : clamped || auto ? pumpTotal(litres, price) : net === undefined ? undefined : grossFromNet(net, rebate)
    const fuel = values.fuel_type_used
    fuelLines.appendLines(
      [
        {
          fuel_type: fuel === 'gasoline' || fuel === 'e85' ? fuel : NO_PICK,
          ethanol_pct: NO_NUMBER,
          liters: litres ?? NO_NUMBER,
          price_per_unit: price ?? NO_NUMBER,
          cost: gross ?? NO_NUMBER,
        },
        EMPTY_FUEL_LINE,
      ],
      [{ liters: unitOrigins.liters, price: reseeded ?? priceOrigin }, EMPTY_LINE_ORIGINS],
    )
    basisChosenRef.current = true
    setValue('price_basis', 'per_volume')
  }

  const addFuelLine = (): void => {
    if (linesMode) fuelLines.appendLines([EMPTY_FUEL_LINE], [EMPTY_LINE_ORIGINS])
    else promoteToLines()
  }

  /** Down to one fuel, the one left goes back in the top boxes with its origins, and the total is net again. */
  const removeFuelLine = (index: number): void => {
    if (fuelLines.fields.length > 2) {
      fuelLines.removeLine(index)
      return
    }
    const keep = index === 0 ? 1 : 0
    const line = getValues(`lines.${keep}`)
    const origins = fuelLines.origins[keep]
    const litres = readNumber(line?.liters)
    const price = readNumber(line?.price_per_unit)
    const gross = lineGross(line)
    // Blanks go up as blanks. A box shown again empty takes the form's first default, which on an
    // edit is the stored fill-up's, so these go unregistered first and lose it.
    unregister(['liters', 'price_per_unit', 'cost'])
    setValue('liters', litres)
    setUnitOrigins((prev) => ({ ...prev, liters: origins.liters }))
    // As acceptPriceField does, except the line's origin comes along instead of a new seed.
    basisChosenRef.current = true
    setValue('price_basis', 'per_volume')
    setValue('price_per_unit', price)
    setPriceOrigin(origins.price)
    // The line's fuel is a pick, so a plug-in's fill rule leaves it alone.
    fuelPickedRef.current = true
    setValue('fuel_type_used', line?.fuel_type)
    autoTotalRef.current = false
    setValue('cost', gross === undefined ? undefined : netFromGross(gross, readNumber(getValues('rebate'))))
    keepGross(gross)
    fuelLines.clearLines()
  }

  // Lines on a car that isn't flex any more stay as stored, with a way back to one fuel. Not
  // before the vehicle answers or when it fails, when isFlexFuel is only a default (F-3).
  const linesLocked = vehicleLoaded && !vehicleFailed && !isFlexFuel
  // The fill's own fuels, in the order they were pumped, are the honest choices, whatever the car
  // lists now. One the form can't name isn't offered.
  const convertFuels = [...new Set((record?.lines ?? []).map((line) => line.fuel_type))].filter(isLineFuel)

  /** Back to one fuel: the top boxes never left the stored fill-up, so only the total and the fuel move. */
  const convertToSingleFuel = (fuel: (typeof FUEL_LINE_TYPES)[number] | null): void => {
    // The stored fuels' gross less the rebate as it reads now, since that could be edited in lines mode.
    const gross = sumCents((record?.lines ?? []).map((line) => line.cost))
    setValue('cost', netFromGross(gross, readNumber(getValues('rebate'))))
    keepGross(gross)
    // Not sure goes out as null, so the stored blend label goes, even where the fuel box shows again.
    setValue('fuel_type_used', fuel ?? NO_PICK)
    fuelLines.clearLines()
  }
  // What LiveLink read after this fill-up, asked with what the save would send so the server
  // places the same fill: the time to the minute on the form's date, the odometer in canonical
  // km through the same origin, and the full-tank flag.
  const { suggestion: tankSuggestion, dismiss: dismissTankSuggestion } = useTankEthanolSuggestion({
    vin,
    // A stored figure on a charge shows to be cleared, never to be filled.
    enabled: showTankEthanol && !nonLiquidEntry,
    fillDate: recordDate,
    filledAt: joinFilledAt(recordDate, normalizeTime(filledTime, timeFormat)),
    odometerKm: canonicalFromUnitField(readNumber(watch('odometer_km')), unitOrigins.odometer_km, u.distance),
    isFullTank: watch('is_full_tank'),
    recordId: record?.id,
  })
  // Nothing to offer once the box already holds it.
  const tankEthanolTyped = readNumber(watch('tank_ethanol_pct'))
  const shownTankSuggestion =
    tankSuggestion != null && tankEthanolTyped !== tankSuggestion.ethanol_pct ? tankSuggestion : null

  /** The offer in words: a clock time on the fill's own day, the date too otherwise. */
  const tankSuggestionText = (reading: TankEthanolReading): string => {
    // The server's "same day" is the household's, so the clock and date read there too.
    const zoned = { timeZone: getHouseholdTimeZone() }
    const when = reading.same_day_as_fill
      ? formatTime(reading.first_read_at, timeFormat, zoned)
      : formatDateTime(reading.first_read_at, timeFormat, zoned)
    const minutes = reading.minutes_after_fill
    if (minutes == null) return t('fuel.tankEthanolSuggestionDateOnly', { pct: reading.ethanol_pct, when })
    return t('fuel.tankEthanolSuggestion', { pct: reading.ethanol_pct, when, gap: tankGapText(minutes, t) })
  }

  const takeTankSuggestion = (reading: TankEthanolReading): void => {
    setValue('tank_ethanol_pct', reading.ethanol_pct, { shouldDirty: true, shouldValidate: true })
  }

  // Once the vehicle loads, those early edits play out as they would have after it, and a
  // cost typed after the last one that totals stays.
  useEffect(() => {
    if (editReadyRef.current || !vehicleLoaded) return
    let total: number | undefined
    // Before load the propane box isn't shown, so a queued litres edit can't move the pricing.
    for (const { name, values } of earlyEditsRef.current) {
      if (name === 'cost') total = undefined
      else if (editTotals(name, values)) total = totalFor(values) ?? total
    }
    earlyEditsRef.current = []
    editReadyRef.current = true
    setEditReady(true)
    writeAutoTotal(total)
  }, [vehicleLoaded, editTotals, totalFor, writeAutoTotal])

  // The fill-up is saved by now: a failed upload is a warning per file, never a lost record.
  const attachReceiptsTo = async (recordId: number): Promise<void> => {
    if (!receiptFiles.some((entry) => entry.attachable && entry.attach)) return
    await uploadPendingAttachments(receiptFiles, `/vehicles/${vin}/fuel/${recordId}/attachments`, (file, err) => {
      toast.error(
        t('fuel.receiptAttachFailed', {
          name: file.name,
          message: getActionErrorMessage(err, t('vehicles:serviceVisitAttachmentUpload.uploadAction')),
        })
      )
    })
    // Whatever landed, the list's count says so.
    refreshFuelRecords()
  }

  // On create the resolver has already left out amount boxes the vehicle doesn't show.
  const onSubmit = async (data: FuelRecordFormData) => {
    // An edit saves only once its early edits have played out (the button waits too).
    if (!editReadyRef.current) return
    setError(null)
    const lined = holdsLines(data)
    // Authoritative recompute — independent of blur/Enter having fired (#109).
    const rawTime = filledTime.trim()
    const normTime = normalizeTime(filledTime, timeFormat)
    // A non-empty but INVALID/incomplete time must NOT be silently dropped to
    // null — block instead (Codex R1-H1). Empty is fine (means "no timestamp").
    if (rawTime !== '' && normTime === '') {
      setError(t('fuel.invalidFilledTime'))
      return
    }
    // The server's fill-up rule, said here before a new record is sent. An edit
    // leaves it to the server, which holds an older record to it only when the
    // reading, the amount or Full Tank changes.
    if (!isEdit) {
      const hasReading = readNumber(data.odometer_km) != null || readNumber(data.engine_hours) != null
      const hasLiquid = readNumber(data.liters) != null || readNumber(data.kwh) != null
      const hasPropane = readNumber(data.propane_liters) != null
      // A bottled propane refill has no odometer to give. Only a full tank needs
      // a reading; a partial's fuel counts toward the next full tank by date.
      const tankRefill = hasPropane && !hasLiquid && !data.missed_fillup
      if (!hasReading && !tankRefill && data.is_full_tank) {
        setError(t('fuel.needsReading'))
        return
      }
      // An amount counts above 0 here, as it does for the total.
      const litres = shownAmount(true, data.liters)
      const kwh = shownAmount(true, data.kwh)
      const propane = shownAmount(true, data.propane_liters)
      // Lines carry their own volumes, which the schema has already asked for.
      if (!lined && !data.missed_fillup && litres === undefined && kwh === undefined && propane === undefined) {
        // Names the box the user has to check, which reads differently on an EV.
        setError(t('fuel.needsAmount', { missed: shownKind === 'charge' ? t('fuel.missedChargingSession') : t('fuel.missedFillup') }))
        return
      }
      // A basis whose own box is empty would price the other amount, so say so under the basis.
      // A missed fill-up has nothing to price, and per tank or weight isn't per the amount.
      // Lines mode never gets here with a basis: the resolver skips it.
      if (!data.missed_fillup) {
        const basisNeeds =
          data.price_basis === 'per_kwh' && kwh === undefined
            ? t('fuel.priceBasisNeedsKwh')
            : data.price_basis === 'per_volume' && litres === undefined && propane === undefined
              ? t('fuel.priceBasisNeedsVolume', { unit: UnitFormatter.getVolumeUnit(units) })
              : undefined
        if (basisNeeds) {
          setFieldError('price_basis', { type: 'manual', message: basisNeeds })
          return
        }
      }
    }
    // filled_at = record date + entered time. Edit-safety (review R1-H2): if
    // neither the record date nor the time changed from the stored values,
    // resubmit the stored timestamp verbatim so an untouched record — including
    // a rare imported one whose date diverges from `date` — keeps its exact
    // filled_at. Otherwise recompute from the record's own date + the time.
    let filledAtValue: string | null
    if (isEdit && record?.filled_at) {
      const initialDate = formatDateForInput(record.date)
      const initialTime = splitFilledAt(record.filled_at).time
      const untouched = data.date === initialDate && normTime === initialTime
      filledAtValue = untouched
        ? record.filled_at
        : normTime
          ? joinFilledAt(data.date, normTime)
          : null
    } else {
      filledAtValue = normTime ? joinFilledAt(data.date, normTime) : null
    }

    // The three `registerDecimal` fields the origin arbitrates. `readNumber`
    // absorbs the INVALID_NUMBER symbol, which throws on implicit coercion.
    const odometerTyped = readNumber(data.odometer_km)
    const obcConsumptionTyped = readNumber(data.obc_l_per_100km)
    const obcSpeedTyped = readNumber(data.obc_avg_speed_kmh)
    const litersTyped = readNumber(data.liters)
    const propaneTyped = readNumber(data.propane_liters)
    const priceTyped = readNumber(data.price_per_unit)

    // What an empty field posts. The update route skips keys that aren't sent,
    // so on edit it must be null or a cleared field keeps its old value; create
    // leaves it out as before.
    const cleared = isEdit ? null : undefined

    // A missed entry goes out as its box says: a charge is electric with no petrol grades, a
    // fill-up the liquid fuel, and with no price the basis is only a label, so it follows too.
    // An edit whose missed boxes weren't touched keeps what it stored.
    const missedEnergy = data.missed_fillup ? shownKind : undefined
    const reshape = missedEnergy !== undefined && (!isEdit || missedTouchedRef.current)
    const fuelTypeUsed =
      !reshape ? data.fuel_type_used
        : missedEnergy === 'charge' ? 'electric'
          : data.fuel_type_used === 'electric' ? liquidFuel
            : data.fuel_type_used
    const priceBasis =
      reshape && priceTyped === undefined && (data.price_basis === 'per_volume' || data.price_basis === 'per_kwh')
        ? missedEnergy === 'charge' ? 'per_kwh' : 'per_volume'
        : data.price_basis
    // A missed charge has no grade, so it doesn't take the last fill-up's octane along.
    const dropGrades = reshape && missedEnergy === 'charge'
    // A box the vehicle can't show can't be cleared by hand, so what in it says the other
    // energy goes. Not after a failed load, when every box counts as shown.
    const dropChargeFields = reshape && missedEnergy === 'fuel' && !showKwh && !vehicleFailed
    const dropLiters = reshape && missedEnergy === 'charge' && !showGallons && !vehicleFailed

    try {
      // Convert user-entered values to canonical metric (SI) for the API.
      const single: FuelRecordCreate | FuelRecordUpdate = {
        vin,
        date: data.date,
        filled_at: filledAtValue,
        // Back through `units.distance`, and an untouched field returns the
        // canonical value it was seeded from rather than a re-conversion of a
        // rounded display. `readNumber` also absorbs `registerDecimal`'s
        // INVALID_NUMBER symbol, which throws on every implicit coercion.
        odometer_km:
          canonicalFromUnitField(
            odometerTyped,
            unitOrigins.odometer_km,
            u.distance
          ) ?? cleared,
        // Dimensionless — submitted verbatim, no canonical conversion.
        engine_hours: data.engine_hours ?? cleared,
        // ★ Volume and price convert through ONE resolved set. Splitting them
        // stores 10 gal as 37.85 L against an imperial-gallon price: one
        // payload, internally inconsistent, and worse than being uniformly
        // wrong. See utils/decimalSafe.ts. Both now go back through the origin
        // they were seeded from, so an untouched field returns its stored value
        // instead of a re-conversion of the rounding the seed applied.
        // `toLitersWirePrecision` is the API's declared 3 decimals, which the
        // protocol deliberately leaves to the caller: pydantic 422s a fourth.
        liters: dropLiters ? null :
          toLitersWirePrecision(
            canonicalFromUnitField(litersTyped, unitOrigins.liters, u.volume)
          ) ?? cleared,
        propane_liters:
          toLitersWirePrecision(
            canonicalFromUnitField(
              propaneTyped,
              unitOrigins.propane_liters,
              u.volume
            )
          ) ?? cleared,
        ...(dropChargeFields
          ? Object.fromEntries(CHARGE_FIELDS.map((field) => [field, null]))
          : {
              kwh: data.kwh ?? cleared,
              soc_start_pct: data.soc_start_pct ?? cleared,
              soc_end_pct: data.soc_end_pct ?? cleared,
              charge_level: data.charge_level ?? cleared,
              charge_location: data.charge_location ?? cleared,
              battery_soh_pct: data.battery_soh_pct ?? cleared,
            }),
        price_per_unit:
          canonicalFromPriceField(
            priceTyped,
            priceOrigin,
            units,
            priceBasis
          ) ?? cleared,
        price_basis: priceBasis,
        cost: data.cost ?? cleared,
        rebate: data.rebate ?? cleared,
        fuel_type_used: fuelTypeUsed ?? cleared,
        // #164 — null, not undefined, so a cleared value clears on update
        // (exclude_unset drops omitted keys; the issue-#108 convention).
        octane: dropGrades ? null : (data.octane ?? null),
        // B4 — the scale only beside its number; null clears it on update.
        octane_scale: !dropGrades && data.octane != null ? (data.octane_scale ?? null) : null,
        diesel_grade: dropGrades ? null : (data.diesel_grade ?? null),
        fuel_grade: dropGrades ? null : (data.fuel_grade ?? null),
        // Only while the box shows: hidden, the key stays out so an edit keeps what's stored.
        ...(showTankEthanol ? { tank_ethanol_pct: data.tank_ethanol_pct ?? cleared } : {}),
        is_full_tank: data.is_full_tank,
        missed_fillup: data.missed_fillup,
        is_hauling: data.is_hauling,
        notes: data.notes,
        // Left out when empty, even on edit: it isn't seeded from the record,
        // and a null deletes the fill-up's linked DEF record.
        def_fill_level: data.def_fill_level !== undefined
          ? data.def_fill_level / 100
          : undefined,
        // Issue #69 — extended fuel tracking.
        // Send null, not undefined: the update path drops omitted keys
        // (exclude_unset), so an undefined here left a cleared or retyped
        // station's old value in place (issue #108).
        station_address_book_id: data.station_address_book_id ?? null,
        station_name_freetext: data.station_name_freetext || null,
        one_time_visit: data.one_time_visit ?? false,
        driver_user_id: data.driver_user_id,
        driver_name_freetext: data.driver_name_freetext || cleared,
        payment_method: data.payment_method ?? cleared,
        trip_type: data.trip_type ?? cleared,
        outside_temp_c: data.outside_temp_c ?? cleared,
        // Back through `units.consumption` and `units.speed`. An untouched
        // field returns the canonical value it was seeded from: 100 km/h shows
        // as 62 mph and 62 mph converts back to 99.77908 km/h, so a user who
        // opened a record to fix its notes would otherwise shave the recorded
        // average speed every time.
        obc_l_per_100km:
          canonicalFromUnitField(
            obcConsumptionTyped,
            unitOrigins.obc_l_per_100km,
            u.consumption
          ) ?? cleared,
        obc_avg_speed_kmh:
          canonicalFromUnitField(
            obcSpeedTyped,
            unitOrigins.obc_avg_speed_kmh,
            u.speed
          ) ?? cleared,
        // The backend pre-validator (app/schemas/fuel.py) accepts the
        // raw HH:MM/HH:MM:SS string and parses it to seconds. The
        // openapi-generated FuelRecordCreate still types this as
        // number | null because openapi can't express the
        // string-or-number union. The cast below is the explicit
        // acknowledgement that the wire format is broader than the
        // type. Will normalize when openapi types regenerate.
        obc_trip_duration_s:
          data.obc_trip_duration_s && data.obc_trip_duration_s.length > 0
            ? (data.obc_trip_duration_s as unknown as number)
            : cleared,
      } as FuelRecordCreate | FuelRecordUpdate

      // Lines mode leaves the derived keys out. What a lined fill can't have goes out cleared: the
      // resolver skipped those boxes, hidden ones too (the webhook's kWh of 0 beside litres, F-4),
      // and a stored tank pair is cleared here. An edit sends the lines only when one changed.
      const storesTankPair = record?.tank_size_kg != null || record?.tank_quantity != null
      const linesChanged = fuelLinesChanged(data.lines ?? [], seededLines.values)
      const payload = (lined
        ? {
            ...Object.fromEntries(Object.entries(single).filter(([key]) => !DERIVED_FROM_LINES.has(key))),
            ...(isEdit && storesTankPair ? { tank_size_kg: null, tank_quantity: null } : {}),
            ...(linesChanged ? { lines: fuelLines.wire(data.lines) } : {}),
          }
        // Back to one fuel on a lined record: the collapse.
        : { ...single, ...(seededLines.values.length > 0 ? { lines: [] } : {}) }) as FuelRecordCreate | FuelRecordUpdate

      // Anything still saying the other energy (kWh or a charging field on a fill-up, a
      // per-kWh price, litres on a charge) would save it as that, so it's the user's call.
      // An untouched edit is held to it only once it reads differently from the stored record.
      const readsCharge = readsAsCharge(payload)
      if (missedEnergy && readsCharge !== (missedEnergy === 'charge') && (reshape || readsCharge !== readsAsCharge(record ?? {}))) {
        const labels = { fillUp: t('fuel.missedFillup'), charge: t('fuel.missedChargingSession') }
        setError(
          missedEnergy === 'charge' ? t('fuel.missedChargeHasFuel', labels)
            : takesBoth ? t('fuel.missedFillupHasChargeDetails', labels)
              : t('fuel.missedFillupCantHaveChargeDetails', labels)
        )
        return
      }

      if (isEdit) {
        await updateMutation.mutateAsync({ id: record.id, ...payload })
      } else {
        const created = await createMutation.mutateAsync(payload as FuelRecordCreate)
        if (created?.id != null) await attachReceiptsTo(created.id)
      }

      onSuccess()
      onClose()
    } catch (err) {
      // attached.length === 0 catches a non-422 failure (network drop, 500):
      // it carries no field problems at all, so `unhandled` alone would stay
      // empty and this banner would never show. The checkboxes aren't listed:
      // they have nowhere to show an error, so theirs go to the banner.
      // A box this vehicle doesn't show has nowhere to put a message, so its problem
      // goes to the banner instead of landing on nothing.
      const hidden = new Set<string>([
        ...(tracksDistance ? [] : ['odometer_km']),
        ...(tracksHours ? [] : ['engine_hours']),
        ...(showGallons ? [] : ['liters']),
        ...(showKwh ? [] : ['kwh', 'soc_start_pct', 'soc_end_pct', 'battery_soh_pct', 'charge_level', 'charge_location']),
        ...(showPropane ? [] : ['propane_liters']),
        ...(showDefLevel ? [] : ['def_fill_level']),
        ...(showFuelUsed ? [] : ['fuel_type_used']),
        ...(showOctane && gradesShown ? [] : ['octane', 'octane_scale']),
        ...(showDieselGrade && gradesShown ? [] : ['diesel_grade']),
        ...(showPlainGradeSelect && gradesShown ? [] : ['fuel_grade']),
        ...(showTankEthanol ? [] : ['tank_ethanol_pct']),
        // Lines mode doesn't show the boxes the server works out from the lines (R26).
        ...(lined ? DERIVED_FROM_LINES : []),
      ])
      const { parsed, attached, unhandled } = applyServerErrors<FuelRecordFormData>(setFieldError, err, ([
        'date',
        'odometer_km',
        'engine_hours',
        'liters',
        'kwh',
        'propane_liters',
        'price_per_unit',
        'soc_start_pct',
        'soc_end_pct',
        'battery_soh_pct',
        'charge_level',
        'charge_location',
        'price_basis',
        'rebate',
        'cost',
        'def_fill_level',
        'fuel_type_used',
        'octane',
        'octane_scale',
        'diesel_grade',
        'fuel_grade',
        'tank_ethanol_pct',
        'driver_name_freetext',
        'payment_method',
        'trip_type',
        'outside_temp_c',
        'obc_l_per_100km',
        'obc_avg_speed_kmh',
        'obc_trip_duration_s',
        'notes',
      ] as const).filter((field) => !hidden.has(field)), {
        odometer_km: u.distance,
        liters: editableAt(u.volume, LITERS_WIRE_DECIMALS),
        propane_liters: editableAt(u.volume, LITERS_WIRE_DECIMALS),
        outside_temp_c: u.temperature,
        obc_l_per_100km: u.consumption,
        obc_avg_speed_kmh: u.speed,
        obc_trip_duration_s: OBC_TRIP_SECONDS,
      })
      openMoreDetailsFor(attached.map((problem) => problem.field))
      if (attached.length === 0 || unhandled.length > 0) {
        setError(actionErrorMessage(parsed, t('fuel.saveAction')))
      }
    }
  }

  // Task 13 — which usage dimension(s) drive the odometer vs. engine-hours
  // field visibility (a dual vehicle shows both).
  const { tracksDistance, tracksHours } = getUsageTracking({
    usage_unit: vehicleUsageUnit,
    secondary_usage_enabled: vehicleSecondaryUsageEnabled,
  })

  // A receipt's odometer and amounts go only into boxes the vehicle shows, and before it
  // loads those are a guess, so they wait for it. A pure EV receipt accepted early kept
  // its litres and dropped its kWh.
  useEffect(() => {
    if (!vehicleLoaded || !pendingReceipt) return
    const typed = typedSinceReceiptRef.current
    // Through the SAME adapter and the same presentation the seed uses, so an
    // accepted draft lands the value a seeded field would have shown. This
    // used to be an inline copy of that, and the copy set the value without
    // moving the ORIGIN, so a draft odometer between two whole miles came back
    // rounded on save: 72420.5 km shows as 45000 mi and re-converts to
    // 72420.3. Both of Task 2's surviving mutants lived in the receipt accept,
    // and it is now the same call the OBC suggestion makes.
    if (tracksDistance && !typed.has('odometer_km')) acceptUnitField('odometer_km', readNumber(pendingReceipt.odometer_km), u.distance)
    // Through `acceptUnitField` for the same reason the odometer is: the draft's
    // litres are CANONICAL, so landing them is a second SEED and needs a fresh
    // origin as well as a converted value. This used to be an inline copy that
    // set the value alone, which left the load-time origin behind and made the
    // next submit reconvert the display it had just written.
    if (showGallons && !typed.has('liters')) acceptUnitField('liters', readNumber(pendingReceipt.liters), u.volume)
    if (showKwh && pendingReceipt.kwh != null) {
      setValue('kwh', Number(pendingReceipt.kwh), { shouldValidate: true })
    }
    // A basis it set before load that this vehicle has no box for goes back to the fill rule (the
    // effect below runs after this one), unless a basis was picked since; its price goes with it.
    const receiptBasis = pendingReceipt.price_basis === 'per_kwh' ? 'per_kwh' : 'per_volume'
    if (readNumber(pendingReceipt.price_per_unit) !== undefined && !basisOffered(receiptBasis) && !typed.has('price_basis')) {
      basisChosenRef.current = false
    }
    // A price, rebate or basis typed while the receipt waited totalled the old amounts, so total
    // again now they've landed, as an accept after load would. A cost typed after them stays.
    if (['price_per_unit', 'rebate', 'price_basis'].some((name) => typed.has(name)) && !typed.has('cost')) {
      writeAutoTotal(totalFor(getValues()))
    }
    setPendingReceipt(null)
  }, [vehicleLoaded, pendingReceipt, tracksDistance, showGallons, showKwh, basisOffered, acceptUnitField, setValue, getValues, totalFor, writeAutoTotal, u.distance, u.volume])

  // #164 — grade fields follow the fuel DISPENSED when one is chosen, else
  // the vehicle's primary type: a flex vehicle filling E85 rates an octane,
  // a dual-fuel truck on diesel rates a grade.
  const effectiveFuelType = watch('fuel_type_used') || vehicleFuelType
  // #211 — the clear-vs-dyed diesel grade is a North-American distinction;
  // a profile that says so hides it rather than asking a European driver
  // a question their pump cannot answer. The EN 16942 label only makes sense
  // where a profile applies (the label is printed on every EU nozzle, not on
  // a US one) and for a fuel type that carries one: electricity has no label.
  const shownGrades = gradeBoxes(effectiveFuelType || '', countryProfile)
  const showOctane = shownGrades.octane
  const showDieselGrade = shownGrades.diesel
  const allowedGrades = gradesForFuelType(effectiveFuelType)
  const showFuelGrade = shownGrades.label
  // B4 — the profile's scale is only the DEFAULT for a new fill-up; the label
  // follows the scale the record carries, so an old AKI fill-up stays AKI.
  const profileOctaneScale = isOctaneScale(countryProfile?.fuel?.octane_scale)
    ? countryProfile.fuel.octane_scale
    : undefined
  const watchedOctaneScale = watch('octane_scale')
  const octaneIsRon = watchedOctaneScale === 'RON'
  useEffect(() => {
    if (record || !profileOctaneScale || scaleChosenRef.current) return
    if (getValues('octane_scale')) return
    setValue('octane_scale', profileOctaneScale)
  }, [record, profileOctaneScale, getValues, setValue])

  // The pump names of the profile for the fuel dispensed (SP95-E10, Super
  // Plus…). Picking one writes the EN 16942 label and, for petrol, the
  // octane; the select's own value is DERIVED from those two fields so a
  // label chosen by hand, prefilled or edited stays in step with it.
  const fuelPresets = useMemo(
    () =>
      showFuelGrade
        ? (countryProfile?.fuel?.grades ?? []).filter(
            (preset) => preset.fuel_type === effectiveFuelType && isFuelGrade(preset.grade)
          )
        : [],
    [countryProfile, effectiveFuelType, showFuelGrade]
  )
  const watchedFuelGrade = watch('fuel_grade')
  const watchedOctane = watch('octane')
  const [presetOther, setPresetOther] = useState(false)
  const matchedPreset = useMemo(() => {
    if (!watchedFuelGrade) return undefined
    const octane = typeof watchedOctane === 'number' && !Number.isNaN(watchedOctane) ? watchedOctane : null
    return (
      fuelPresets.find((p) => p.grade === watchedFuelGrade && p.octane != null && p.octane === octane) ??
      fuelPresets.find((p) => p.grade === watchedFuelGrade && p.octane == null)
    )
  }, [fuelPresets, watchedFuelGrade, watchedOctane])
  // An explicit "Other" wins over a coincidental match, so the plain select
  // stays open while the person picks a label by hand.
  const presetValue = presetOther ? 'other' : matchedPreset ? matchedPreset.id : watchedFuelGrade ? 'other' : ''
  const showPlainGradeSelect = showFuelGrade && (fuelPresets.length === 0 || presetValue === 'other')

  const handlePresetChange = (id: string) => {
    if (id === 'other') {
      setPresetOther(true)
      return
    }
    setPresetOther(false)
    const preset = fuelPresets.find((p) => p.id === id)
    if (!preset) {
      setValue('fuel_grade', undefined, { shouldDirty: true })
      return
    }
    setValue('fuel_grade', preset.grade as FuelGrade, { shouldDirty: true, shouldValidate: true })
    if (showOctane) {
      setValue('octane', preset.octane ?? undefined, { shouldDirty: true, shouldValidate: true })
      // A pump name's octane is printed on the profile's scale.
      if (preset.octane != null && profileOctaneScale) {
        setValue('octane_scale', profileOctaneScale, { shouldDirty: true })
      }
    }
  }

  // Switching an edit's fuel dispensed hides a grade field; clear it, or a stale
  // hidden value keeps failing validation with an error the user cannot see
  // and blocks the save (codex code review R1-M3). Only a true->false FLIP
  // clears: on mount prev is null, so a legacy value on a record whose type
  // never showed the field this session is left alone. A new one keeps it for
  // when its box comes back (a plug-in's fuel follows the boxes: backspace the
  // litres and the octane would be gone); its save leaves hidden grades out.
  const prevGradeVisibilityRef = useRef<{ octane: boolean; grade: boolean; label: boolean } | null>(
    null
  )
  useEffect(() => {
    const prev = prevGradeVisibilityRef.current
    prevGradeVisibilityRef.current = { octane: showOctane, grade: showDieselGrade, label: showFuelGrade }
    if (!prev || !record) return
    if (prev.octane && !showOctane) {
      setValue('octane', undefined)
      setValue('octane_scale', undefined)
    }
    if (prev.grade && !showDieselGrade) setValue('diesel_grade', undefined)
    if (prev.label && !showFuelGrade) setValue('fuel_grade', undefined)
  }, [showOctane, showDieselGrade, showFuelGrade, record, setValue])

  // A label that the NEW fuel type cannot carry (E10 after switching the
  // fill to diesel) is cleared too, for the same reason.
  useEffect(() => {
    if (!showFuelGrade) return
    const current = getValues('fuel_grade')
    if (current && !allowedGrades.includes(current)) setValue('fuel_grade', undefined)
  }, [showFuelGrade, allowedGrades, getValues, setValue])

  // A new record's price basis follows what's filled until the user picks one: litres or
  // propane mean per volume, kWh alone means per kWh, and with nothing filled yet an EV
  // starts on per kWh and the rest on per volume. Keyed on the vehicle alone, a REx petrol
  // fill saved per kWh and a plug-in hybrid's charge saved per volume.
  const [filledLiters, filledKwh, filledPropane] = watch(['liters', 'kwh', 'propane_liters'])
  // What the DEF level bar draws. Unreadable text is a Symbol, which throws in any arithmetic.
  const defFillLevel = readNumber(watch('def_fill_level'))
  useEffect(() => {
    if (record) return
    let fellBack = false
    if (basisChosenRef.current) {
      // A basis picked before load that the loaded vehicle doesn't offer goes back to the fill rule.
      if (!vehicleLoaded || !basisPickedRef.current || basisOffered(getValues('price_basis'))) return
      basisChosenRef.current = false
      basisPickedRef.current = false
      fellBack = true
    }
    // Only a box the vehicle shows counts, and only with a number above 0, so litres left
    // from the pre-load layout or a stray 0 can't flip a charge to per volume. Only litres
    // can be hidden with a value; the kWh and propane checks are there for symmetry.
    const volume = shownAmount(showGallons, filledLiters) ?? shownAmount(showPropane, filledPropane)
    const basis = basisFromFill(volume, shownAmount(showKwh, filledKwh), takesBoth && missed ? missedKind === 'charge' : !!isElectric)
    if (getValues('price_basis') !== basis) setValue('price_basis', basis)
    // The pick it replaced had no total to give, so a cost nobody typed since gets this basis's one.
    if (fellBack && !typedSinceReceiptRef.current.has('cost')) writeAutoTotal(totalFor(getValues()))
  }, [record, vehicleLoaded, basisOffered, filledLiters, filledKwh, filledPropane, showGallons, showKwh, showPropane, isElectric, takesBoth, missed, missedKind, getValues, setValue, totalFor, writeAutoTotal])

  // The car's own fuel was the default, so a range-extender's petrol saved as electric and a
  // plug-in's charge as gasoline. On a car that takes both, a new one's fuel follows the box
  // that's filled, same as the basis, until someone picks it. Not while a missed box is ticked.
  useEffect(() => {
    if (record || !takesBoth || !vehicleLoaded || fuelPickedRef.current || missed) return
    const volume = shownAmount(showGallons, filledLiters) ?? shownAmount(showPropane, filledPropane)
    const own = vehicleFuelType.toLowerCase()
    const fuel = volume !== undefined ? liquidFuel
      : shownAmount(showKwh, filledKwh) !== undefined ? 'electric'
        : isFuelType(own) ? own : undefined
    if (fuel && getValues('fuel_type_used') !== fuel) setValue('fuel_type_used', fuel)
  }, [record, takesBoth, vehicleLoaded, missed, filledLiters, filledKwh, filledPropane, showGallons, showKwh, showPropane, liquidFuel, vehicleFuelType, getValues, setValue])

  // Dynamic labels. The denominator follows the PRICE BASIS, not the volume
  // unit alone: `priceToDisplay` scales a `per_weight` price by the resolved
  // MASS token, and a label that says "/gal" over a $/lb value is the
  // same-screen disagreement this change exists to remove. `per_kwh` and
  // `per_tank` convert nothing in either direction, and each says its own word, so a
  // REx petrol fill reads per gallon and a tank price reads per tank.
  const priceBasis = watch('price_basis')
  // An accepted price is quoted per its basis, so once the basis moves off it, by a pick or the fill
  // rule, the price goes (the cost stays). Nothing puts it back if the basis returns.
  useEffect(() => {
    if (acceptedPriceBasisRef.current === null || priceBasis === acceptedPriceBasisRef.current) return
    setValue('price_per_unit', undefined, { shouldValidate: true })
  }, [priceBasis, setValue])
  const priceDenominator =
    priceBasis === 'per_weight' ? UnitFormatter.getMassUnit(units) : UnitFormatter.getVolumeUnit(units)
  const priceLabel =
    priceBasis === 'per_kwh'
      ? t('fuel.pricePerKwh')
      : priceBasis === 'per_tank'
        ? t('fuel.pricePerTank')
        : `${t('fuel.pricePer')} ${priceDenominator}`

  return (
    <FormModalWrapper
      title={isEdit ? t('fuel.editTitle') : t('fuel.createTitle')}
      onClose={onClose}
      width="lg"
      footer={
        <>
          <Button variant="secondary" onClick={onClose} disabled={isSubmitting}>
            {t('common:cancel')}
          </Button>
          <Button
            type="submit"
            form="fuel-record-form"
            variant="primary"
            icon={Save}
            loading={isSubmitting}
            disabled={!editReady}
          >
            {isSubmitting ? t('common:saving') : isEdit ? t('common:update') : t('common:create')}
          </Button>
        </>
      }
    >
        <form id="fuel-record-form" noValidate onSubmit={handleSubmit(onSubmit, (validationErrors) => {
          // Each message shows under its field, so the banner names none of them.
          openMoreDetailsFor(Object.keys(validationErrors))
          setError(t('common:httpError.actionFailedCheckInput', { action: t('fuel.saveAction') }))
        })} className="space-y-4">
          {error && (
            <div className="bg-danger/10 border border-danger rounded-lg p-3">
              <p className="text-sm text-danger">{error}</p>
            </div>
          )}

          {!isEdit && llmReceiptEnabled && (
            <div className="rounded-lg border border-garage-border bg-garage-bg/40 p-4 space-y-3">
              <div className="flex items-center gap-2">
                <Sparkles className="w-4 h-4 text-(--accent-fg)" />
                <h4 className="text-sm font-semibold text-garage-text">{t('fuel.parseReceipt')}</h4>
              </div>
              <p className="text-xs text-garage-text-muted">{t('fuel.parseReceiptHint')}</p>
              <Textarea
                id="receipt_text"
                value={receiptText}
                onChange={(e) => setReceiptText(e.target.value)}
                placeholder={t('fuel.receiptTextPlaceholder')}
                rows={3}
                disabled={isSubmitting || parseReceiptMutation.isPending}
              />
              <div className="flex flex-wrap gap-2">
                <input
                  ref={receiptFileRef}
                  type="file"
                  accept="image/*,.pdf,application/pdf"
                  className="hidden"
                  aria-label={t('fuel.receiptUpload')}
                  data-testid="fuel-receipt-file"
                  onChange={(e) => {
                    const file = e.target.files?.[0]
                    void parseReceipt(file)
                  }}
                />
                <Button
                  type="button"
                  size="sm"
                  variant="secondary"
                  onClick={() => receiptFileRef.current?.click()}
                  loading={parseReceiptMutation.isPending}
                  disabled={isSubmitting}
                >
                  {t('fuel.receiptUpload')}
                </Button>
                <Button
                  type="button"
                  size="sm"
                  variant="primary"
                  icon={Sparkles}
                  onClick={() => void parseReceipt()}
                  loading={parseReceiptMutation.isPending}
                  disabled={isSubmitting || !receiptText.trim()}
                >
                  {t('fuel.parseReceipt')}
                </Button>
              </div>
              {receiptMessage && <p className="text-sm text-danger">{receiptMessage}</p>}
              {receiptDraft && (
                <div className="rounded-lg border border-primary/40 bg-primary/5 p-3 space-y-2">
                  <p className="text-sm text-garage-text">
                    {[
                      receiptDraft.date,
                      receiptDraft.station_name,
                      // R7: the draft's `liters` is CANONICAL litres, which is why
                      // `acceptReceiptDraft` seeds the field through
                      // `acceptUnitField` -> `seedUnitField` -> `u.volume`,
                      // recording an origin as it converts. (It converted
                      // through `litersToVolumeUnit` and recorded nothing until
                      // task 7.) This preview rendered it with a
                      // hardcoded 'L' beside it, so a gallons account read the
                      // canonical number under the wrong unit and then watched the
                      // field it accepted into show a different one. Same adapter as
                      // the field, `formatPrimary` because this line is a compact
                      // dot-separated summary with no room for a counterpart.
                      showGallons && receiptDraft.liters != null
                        ? u.volume.formatPrimary(Number(receiptDraft.liters))
                        : null,
                      showKwh && receiptDraft.kwh != null ? `${toDisplayText(receiptDraft.kwh)} kWh` : null,
                      receiptDraft.cost != null ? toDisplayText(receiptDraft.cost) : null,
                    ]
                      .filter(Boolean)
                      .join(' · ') || t('fuel.receiptDraftEmpty')}
                  </p>
                  <div className="flex gap-2">
                    {/* A draft holds one fuel, and in lines mode the top boxes it fills aren't the fill-up (R23). */}
                    <Button
                      size="sm"
                      variant="primary"
                      onClick={acceptReceiptDraft}
                      disabled={linesMode}
                      aria-describedby={linesMode ? 'fuel-receipt-lines-disabled' : undefined}
                    >
                      {t('fuel.receiptDraftAccept')}
                    </Button>
                    <Button size="sm" variant="secondary" onClick={() => setReceiptDraft(null)}>
                      {t('fuel.receiptDraftDismiss')}
                    </Button>
                  </div>
                  {linesMode && (
                    <p id="fuel-receipt-lines-disabled" className="text-xs text-text-mute">
                      {t('fuel.receiptLinesDisabled')}
                    </p>
                  )}
                </div>
              )}
            </div>
          )}

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
            <Field id="date" label={t('common:date')} required error={errors.date}>
              <Input type="date" id="date" {...register('date')} invalid={!!errors.date} disabled={isSubmitting} />
            </Field>
            {/* The placeholder below reads `units.distance` and is EXEMPT rather
                than migrated: ruling R5, a placeholder is a plausible EXAMPLE
                value with nothing canonical behind it to convert, and it reads
                the quantity of the field it sits in. The units gate exempted
                that shape on its comparison leg from the start; it sat in the
                baseline as phase 3b work for the whole phase only because the
                token-branch leg did not ask the same question. Task 8 wired the
                exemption to both legs, so this is structural and carries no
                pragma. */}
            {tracksDistance && (
              <Field id="odometer_km" label={t('common:mileage')} unit={u.distance.label} error={errors.odometer_km}>
                <NumberInput
                  id="odometer_km"
                  {...registerDecimal(register, 'odometer_km')}
                  placeholder={units.distance === 'mi' ? '45000' : '72420'}
                  invalid={!!errors.odometer_km}
                  disabled={isSubmitting}
                />
              </Field>
            )}
          </div>

          {/* Task 13 — engine-hours reading (hour-metered vehicles). Dimensionless:
              NO unit conversion regardless of system, unlike odometer_km above. */}
          {tracksHours && (
            <Field id="engine_hours" label={t('common:engineHours')} unit="hr" error={errors.engine_hours}>
              <NumberInput
                id="engine_hours"
                {...registerDecimal(register, 'engine_hours')}
                placeholder="812.4"
                invalid={!!errors.engine_hours}
                disabled={isSubmitting}
              />
            </Field>
          )}

          {/* In lines mode the lines and their sums stand in for the amount boxes (#344). */}
          {linesMode ? (
            <FuelLinesEditor
              lines={fuelLines}
              subscribe={subscribe}
              getValues={getValues}
              register={register}
              errors={errors.lines}
              units={units}
              volume={u.volume}
              volumeUnit={UnitFormatter.getVolumeUnit(units)}
              editable={isFlexFuel}
              convert={linesLocked ? { fuels: convertFuels, onConvert: convertToSingleFuel } : undefined}
              addBlocked={addLineBlocked}
              onAdd={addFuelLine}
              onRemove={removeFuelLine}
              disabled={isSubmitting}
            />
          ) : (
          <div className="grid grid-cols-3 gap-4">
            {showGallons && (
              <Field id="liters" label={t('fuel.volume')} unit={UnitFormatter.getVolumeUnit(units)} error={errors.liters}>
                <NumberInput id="liters" {...registerDecimal(register, 'liters')} placeholder={VOLUME_EXAMPLES[units.volume].volume} invalid={!!errors.liters} disabled={isSubmitting} />
              </Field>
            )}
            {showKwh && (
              <Field id="kwh" label={t('fuel.energy')} unit="kWh" error={errors.kwh}>
                <NumberInput id="kwh" {...registerDecimal(register, 'kwh')} placeholder="45.500" invalid={!!errors.kwh} disabled={isSubmitting} />
              </Field>
            )}
            {showPropane && (
              <Field id="propane_liters" label={t('fuel.propane')} unit={UnitFormatter.getVolumeUnit(units)} error={errors.propane_liters}>
                <NumberInput id="propane_liters" {...registerDecimal(register, 'propane_liters')} placeholder="0.000" invalid={!!errors.propane_liters} disabled={isSubmitting} />
              </Field>
            )}
            <Field id="price_per_unit" label={priceLabel} error={errors.price_per_unit}>
              <CurrencyInput
                id="price_per_unit"
                {...registerDecimal(register, 'price_per_unit', {
                  // Read at write time, not render: a receipt can flip the basis in the same tick it writes the price.
                  minFractionDigits: () => priceBoxDigits(getValues('price_basis'), moneyDigits),
                })}
                placeholder={
                  // Only per volume and per kWh have an example; a per-gallon number under "per tank" or "per lb" misleads.
                  priceBasis === 'per_kwh'
                    ? '0.130'
                    : priceBasis === 'per_tank' || priceBasis === 'per_weight'
                      ? undefined
                      : VOLUME_EXAMPLES[units.volume].price
                }
                invalid={!!errors.price_per_unit}
                disabled={isSubmitting}
              />
            </Field>
          </div>
          )}

          {/* #211 — the prices the linked station reports, where a source covers the country */}
          {/* Shown wherever the litres box is, so a range-extender gets its pump price too.
              Not before the vehicle loads, when every vehicle has the litres box. */}
          {/* Not in lines mode, where there's no top price for it to fill. */}
          {fuelPriceSource && hasLinkedStation && vehicleLoaded && showGallons && !linesMode && (
            <FuelPriceHint
              prices={fuelPrices.data}
              loading={fuelPrices.isLoading}
              grade={watchedFuelGrade ?? null}
              octane={watchedOctane ?? null}
              onUsePrice={acceptStationPrice}
              formatPrice={formatStationPrice}
              disabled={isSubmitting}
            />
          )}

          {showKwh && !linesMode && (
            <div className="grid grid-cols-2 gap-4 sm:grid-cols-3">
              <Field id="soc_start_pct" label={t('fuel.socStart')} unit="%" error={errors.soc_start_pct}>
                <NumberInput id="soc_start_pct" {...registerDecimal(register, 'soc_start_pct')} invalid={!!errors.soc_start_pct} disabled={isSubmitting} />
              </Field>
              <Field id="soc_end_pct" label={t('fuel.socEnd')} unit="%" error={errors.soc_end_pct}>
                <NumberInput id="soc_end_pct" {...registerDecimal(register, 'soc_end_pct')} invalid={!!errors.soc_end_pct} disabled={isSubmitting} />
              </Field>
              <Field id="battery_soh_pct" label={t('fuel.batterySoh')} unit="%" error={errors.battery_soh_pct}>
                <NumberInput id="battery_soh_pct" {...registerDecimal(register, 'battery_soh_pct')} invalid={!!errors.battery_soh_pct} disabled={isSubmitting} />
              </Field>
              {/* placeholder must be truthy: Select renders the empty option only
                  when it is, so placeholder="" showed 'L1' while submitting
                  undefined, and the field could never be cleared back to null. */}
              <Field id="charge_level" label={t('fuel.chargeLevel')} error={errors.charge_level}>
                <Select
                  id="charge_level"
                  {...register('charge_level')}
                  disabled={isSubmitting}
                  placeholder={t('fuel.chargeLevelPlaceholder')}
                  options={[
                    { value: 'L1', label: 'L1' },
                    { value: 'L2', label: 'L2' },
                    { value: 'DCFC', label: 'DCFC' },
                  ]}
                />
              </Field>
              <Field id="charge_location" label={t('fuel.chargeLocation')} error={errors.charge_location}>
                <Select
                  id="charge_location"
                  {...register('charge_location')}
                  disabled={isSubmitting}
                  placeholder={t('fuel.chargeLocationPlaceholder')}
                  options={[
                    { value: 'home', label: t('fuel.chargeHome') },
                    { value: 'public', label: t('fuel.chargePublic') },
                  ]}
                />
              </Field>
            </div>
          )}

          {!linesMode && (
          <Field id="price_basis" label={t('fuel.priceBasis')} error={errors.price_basis}>
            {/* Phase 3.6 — labels respect the user's unit preference.
                Was hardcoded "L/gal" / "kg/lb" regardless of system,
                per issue #69. */}
            <Select
              id="price_basis"
              {...register('price_basis', {
                onChange: () => {
                  basisChosenRef.current = true
                  basisPickedRef.current = true
                },
              })}
              // Controlled, so a basis set before its option is listed still shows once it is.
              value={priceBasis ?? ''}
              disabled={isSubmitting}
              invalid={!!errors.price_basis}
              // The one already set stays listed, so the select always shows it.
              options={[
                { value: 'per_volume', label: t('fuel.priceBasisPerVolume', { unit: UnitFormatter.getVolumeUnit(units) }) },
                { value: 'per_weight', label: t('fuel.priceBasisPerWeight', { unit: UnitFormatter.getMassUnit(units) }) },
                { value: 'per_kwh', label: t('fuel.priceBasisPerKwh') },
                { value: 'per_tank', label: t('fuel.priceBasisPerTank') },
              ].filter((option) => basisOffered(option.value) || option.value === priceBasis)}
            />
          </Field>
          )}

          <div className="grid grid-cols-2 gap-4">
            <Field id="rebate" label={t('fuel.rebate')} error={errors.rebate} hint={t('fuel.rebateHint')}>
              <CurrencyInput id="rebate" {...registerDecimal(register, 'rebate', { minFractionDigits: moneyDigits })} placeholder="0.00" invalid={!!errors.rebate} disabled={isSubmitting} />
            </Field>
            {!linesMode && (
              <Field id="cost" label={t('common:totalCost')} error={errors.cost} hint={t('fuel.autoCalculatedHint')}>
                <CurrencyInput id="cost" {...registerDecimal(register, 'cost', { minFractionDigits: moneyDigits })} placeholder="42.99" invalid={!!errors.cost} disabled={isSubmitting} />
              </Field>
            )}
          </div>

          {/* One fuel so far: the first press splits it into lines. */}
          {isFlexFuel && !linesMode && (
            <AddFuelLineButton blocked={addLineBlocked} disabled={isSubmitting} onAdd={addFuelLine} />
          )}

          <div className="grid grid-cols-2 gap-4">
            {showFullTankCheckbox && (
              <Checkbox id="is_full_tank" label={t('fuel.fullTankFillup')} {...register('is_full_tank')} disabled={isSubmitting} />
            )}
            {linesMode ? null : takesBoth ? (
              <>
                <Checkbox id="missed_fillup" label={t('fuel.missedFillup')} checked={!!missed && missedKind === 'fuel'} onChange={(e) => markMissed('fuel', e.target.checked)} disabled={isSubmitting} />
                <Checkbox id="missed_charge" label={t('fuel.missedChargingSession')} checked={!!missed && missedKind === 'charge'} onChange={(e) => markMissed('charge', e.target.checked)} disabled={isSubmitting} />
              </>
            ) : (
              <Checkbox
                id="missed_fillup"
                label={shownKind === 'charge' ? t('fuel.missedChargingSession') : t('fuel.missedFillup')}
                {...register('missed_fillup', { onChange: () => { missedTouchedRef.current = true } })}
                // What it means depends on the vehicle, so it waits for it.
                disabled={isSubmitting || !vehicleLoaded}
              />
            )}
          </div>

          {showHaulingCheckbox && (
            <div className="space-y-1">
              <Checkbox id="is_hauling" label={t('fuel.towingHaulingLoad')} {...register('is_hauling')} disabled={isSubmitting} />
              {hasLinkedTrailers && (
                <p className="text-xs text-text-mute">
                  {t('fuel.towPairHint')}
                </p>
              )}
            </div>
          )}

          {/* DEF Level - diesel vehicles only; the server rejects DEF data on non-diesel */}
          {showDefLevel && (
            <div className="rounded-lg border border-border p-4 space-y-2">
              <label className="block text-sm font-medium text-text">{t('fuel.defTankLevel')}</label>
              <div className="flex gap-2 mb-2">
                {FILL_LEVEL_PRESETS.map((preset) => (
                  <Button
                    key={preset.value}
                    size="sm"
                    variant={watch('def_fill_level') === preset.value ? 'primary' : 'secondary'}
                    onClick={() => setValue('def_fill_level', preset.value)}
                  >
                    {preset.labelKey ? t(preset.labelKey) : preset.label}
                  </Button>
                ))}
                <Button size="sm" variant="ghost" onClick={() => setValue('def_fill_level', undefined)}>
                  {t('common:clear')}
                </Button>
              </div>
              <div className="flex items-center gap-2">
                <div className="w-24 shrink-0">
                  <NumberInput
                    {...registerDecimal(register, 'def_fill_level')}
                    placeholder="75"
                    invalid={!!errors.def_fill_level}
                    disabled={isSubmitting}
                  />
                </div>
                <span className="text-sm text-text-mute">%</span>
                {defFillLevel !== undefined && (
                  <div className="flex-1 h-4 rounded-full border border-border bg-surface-2 overflow-hidden">
                    <div
                      className={`h-full rounded-full transition-all ${
                        defFillLevel > 50 ? 'bg-success' : defFillLevel > 25 ? 'bg-warning' : 'bg-danger'
                      }`}
                      style={{ width: `${Math.min(100, Math.max(0, defFillLevel))}%` }}
                    />
                  </div>
                )}
              </div>
              <FormError error={errors.def_fill_level} />
              <p className="text-xs text-text-mute">{t('fuel.defAutoCreatesHint')}</p>
            </div>
          )}

          {!isElectric && (
            <div className="rounded-lg border border-(--accent-line) bg-(--accent-soft) p-3">
              <p className="text-sm text-(--accent-fg)"><strong>{t('common:tip')}:</strong> {t('fuel.mpgTip', { unit: u.consumption.label })}</p>
            </div>
          )}

          {isElectric && (
            <div className="rounded-lg border border-(--accent-line) bg-(--accent-soft) p-3">
              <p className="text-sm text-(--accent-fg)"><strong>{t('common:tip')}:</strong> {t('fuel.electricTip')}</p>
            </div>
          )}

          {/* Multi-fuel: only render when the vehicle has fuel_type_secondary set */}
          {showFuelUsed && (
            <Field id="fuel_type_used" label={t('fuel.fuelTypeUsed')} error={errors.fuel_type_used} hint={t('fuel.fuelTypeUsedHint')}>
              <Select
                id="fuel_type_used"
                {...register('fuel_type_used', { onChange: () => { fuelPickedRef.current = true } })}
                disabled={isSubmitting}
                invalid={!!errors.fuel_type_used}
                placeholder={t('common:select') || '—'}
                options={FUEL_TYPE_VALUES.map((value) => ({ value, label: t(`fuel.fuelTypes.${value}`) }))}
              />
            </Field>
          )}

          {/* #211 — the pump name and EN 16942 label, only where a country profile applies */}
          {showFuelGrade && gradesShown && (
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              {fuelPresets.length > 0 && (
                <Field id="fuel_preset" label={t('fuel.fuelPreset')} hint={t('fuel.fuelPresetHint')}>
                  <Select
                    id="fuel_preset"
                    value={presetValue}
                    onChange={(e) => handlePresetChange(e.target.value)}
                    disabled={isSubmitting}
                    placeholder={t('common:select') || '—'}
                    options={[
                      ...fuelPresets.map((preset) => ({ value: preset.id, label: preset.label })),
                      { value: 'other', label: t('fuel.fuelPresetOther') },
                    ]}
                  />
                </Field>
              )}
              {showPlainGradeSelect && (
                <Field id="fuel_grade" label={t('fuel.fuelGrade')} error={errors.fuel_grade} hint={t('fuel.fuelGradeHint')}>
                  <Select
                    id="fuel_grade"
                    {...register('fuel_grade')}
                    disabled={isSubmitting}
                    invalid={!!errors.fuel_grade}
                    placeholder={t('common:select') || '—'}
                    options={allowedGrades.map((grade) => ({ value: grade, label: t(`fuel.fuelGrades.${grade}`) }))}
                  />
                </Field>
              )}
            </div>
          )}

          {/* #164 — grade of the fuel dispensed, gated on the effective type */}
          {gradesShown && (showOctane || showDieselGrade) && (
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              {showOctane && (
                <Field
                  id="octane"
                  label={octaneIsRon ? t('fuel.octaneRon') : t('fuel.octane')}
                  error={errors.octane}
                  hint={octaneIsRon ? t('fuel.octaneRonHint') : t('fuel.octaneHint')}
                >
                  <NumberInput id="octane" {...registerDecimal(register, 'octane')} invalid={!!errors.octane} disabled={isSubmitting} />
                </Field>
              )}
              {showOctane && (
                <Field id="octane_scale" label={t('fuel.octaneScale')} error={errors.octane_scale}>
                  <Select
                    id="octane_scale"
                    {...register('octane_scale', {
                      onChange: () => {
                        scaleChosenRef.current = true
                      },
                    })}
                    disabled={isSubmitting}
                    invalid={!!errors.octane_scale}
                    placeholder={t('fuel.octaneScaleUnknown')}
                    options={[
                      { value: 'RON', label: t('fuel.octaneScaleRon') },
                      { value: 'AKI', label: t('fuel.octaneScaleAki') },
                    ]}
                  />
                </Field>
              )}
              {showDieselGrade && (
                <Field id="diesel_grade" label={t('fuel.dieselGrade')} error={errors.diesel_grade} hint={t('fuel.dieselGradeHint')}>
                  <Select
                    id="diesel_grade"
                    {...register('diesel_grade')}
                    disabled={isSubmitting}
                    invalid={!!errors.diesel_grade}
                    placeholder={t('common:select') || '—'}
                    options={[
                      { value: 'onroad', label: t('fuel.dieselGradeOnroad') },
                      { value: 'offroad', label: t('fuel.dieselGradeOffroad') },
                    ]}
                  />
                </Field>
              )}
            </div>
          )}

          {/* The tank's blend after this fill-up, with what LiveLink read, if anything. */}
          {showTankEthanol && (
            <div className="space-y-2">
              <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                <Field id="tank_ethanol_pct" label={t('fuel.tankEthanol')} error={errors.tank_ethanol_pct} hint={t('fuel.tankEthanolHint')}>
                  <NumberInput id="tank_ethanol_pct" {...registerDecimal(register, 'tank_ethanol_pct')} invalid={!!errors.tank_ethanol_pct} disabled={isSubmitting} />
                </Field>
              </div>
              {/* What went in at the pump, which the tank's blend can differ from. It needs 2+ fuels (R22). */}
              <PumpedBlendHint lines={fuelLines} control={control} volume={u.volume} />
              {shownTankSuggestion != null && (
                <div className="rounded-md border border-(--accent-line) bg-(--accent-soft) p-2 flex items-center justify-between gap-2">
                  <p className="text-xs text-text">{tankSuggestionText(shownTankSuggestion)}</p>
                  <div className="flex gap-1">
                    <Button size="sm" variant="primary" onClick={() => takeTankSuggestion(shownTankSuggestion)} disabled={isSubmitting}>
                      {t('fuel.tankEthanolUse')}
                    </Button>
                    <Button size="sm" variant="secondary" onClick={dismissTankSuggestion}>{t('fuel.obcSuggestionDismiss')}</Button>
                  </div>
                </div>
              )}
            </div>
          )}

          {/* "More details" — extended fuel tracking metadata (issue #69) */}
          <div className="rounded-lg border border-border overflow-hidden">
            <button
              type="button"
              onClick={toggleMoreDetails}
              className="w-full flex items-center justify-between px-4 py-3 bg-surface-2 hover:bg-surface-3 transition-colors"
              aria-expanded={moreDetailsOpen}
            >
              <span className="text-sm font-medium text-text flex items-center gap-2">
                {moreDetailsOpen ? <ChevronUp aria-hidden="true" className="w-4 h-4" /> : <ChevronDown aria-hidden="true" className="w-4 h-4" />}
                {t('fuel.moreDetails')}
              </span>
              <span className="text-xs text-text-mute">{t('fuel.moreDetailsHint')}</span>
            </button>

            {moreDetailsOpen && (
              <div className="p-4 space-y-4 border-t border-border">
                {/* Fill-up time — TimeInput24 untouched (owns the AM/PM control) */}
                <fieldset>
                  <legend className="block text-sm font-medium text-text mb-1">{t('fuel.filledAt')}</legend>
                  <TimeInput24
                    id="filled_at_time"
                    ariaLabel={t('fuel.filledAtTimeLabel')}
                    value={filledTime}
                    onChange={setFilledTime}
                    timeFormat={timeFormat}
                    disabled={isSubmitting}
                  />
                  <p className="text-xs text-text-mute mt-1">{t('fuel.filledAtTimeOnlyHint')}</p>
                </fieldset>

                {/* Station autocomplete + one-time-visit. In a Field, so a name over the cap shows its error under the box. */}
                <div>
                  <Field id="station_name_freetext" label={t('fuel.station')} error={errors.station_name_freetext}>
                    <AddressBookAutocomplete
                      id="station_name_freetext"
                      value={stationText}
                      onChange={handleStationTextChange}
                      onSelectEntry={handleStationSelect}
                      poiCategoryFilter="gas_station"
                      placeholder={t('fuel.stationPlaceholder')}
                      helperText={hasLinkedStation ? t('fuel.stationPicked') : t('fuel.stationCreatedHint')}
                      invalid={!!errors.station_name_freetext}
                      className={`ui-focus-input ui-motion w-full rounded-control border bg-surface-2 px-3 py-2 text-sm text-text ${
                        errors.station_name_freetext ? 'border-danger' : 'border-border'
                      }`}
                      onClear={() => {
                        setStationText('')
                        setLinkedStation(null)
                        setValue('station_address_book_id', undefined, { shouldValidate: true })
                        setValue('station_name_freetext', '', { shouldValidate: true })
                      }}
                      onAddNew={(typedName) => {
                        setQuickAddName(typedName)
                        setQuickAddOpen(true)
                      }}
                    />
                  </Field>
                  <div className="-mt-2">
                    <Checkbox id="one_time_visit" label={t('fuel.stationOneTimeVisit')} {...register('one_time_visit')} disabled={isSubmitting || hasLinkedStation} />
                  </div>
                </div>

                {/* Driver freetext */}
                <Field id="driver_name_freetext" label={t('fuel.driver')} error={errors.driver_name_freetext}>
                  <Input type="text" id="driver_name_freetext" {...register('driver_name_freetext')} placeholder={t('fuel.driverFreetextPlaceholder')} invalid={!!errors.driver_name_freetext} disabled={isSubmitting} />
                </Field>

                {/* Payment method + trip type — native selects, retokenized */}
                <div className="grid grid-cols-2 gap-4">
                  <Field id="payment_method" label={t('fuel.paymentMethod')} error={errors.payment_method}>
                    <Select
                      id="payment_method"
                      {...register('payment_method')}
                      disabled={isSubmitting}
                      invalid={!!errors.payment_method}
                      placeholder={t('fuel.paymentMethodPlaceholder')}
                      options={PAYMENT_METHOD_VALUES.map((value) => ({ value, label: t(`fuel.paymentMethods.${value}`) }))}
                    />
                  </Field>
                  <Field id="trip_type" label={t('fuel.tripType')} error={errors.trip_type}>
                    <Select
                      id="trip_type"
                      {...register('trip_type')}
                      disabled={isSubmitting}
                      invalid={!!errors.trip_type}
                      placeholder={t('fuel.tripTypePlaceholder')}
                      options={TRIP_TYPE_VALUES.map((value) => ({ value, label: t(`fuel.tripTypes.${value}`) }))}
                    />
                  </Field>
                </div>

                {/* Outside temp. The backend stores Celsius, and RHF holds that
                    canonical value while this box holds the text in
                    `units.temperature`, read in the user's language on each change.
                    It's still the one origin `acceptUnitField` can't take: the other
                    three hold display values the origin settles at submit, and
                    moving this one over would change what the schema's -60..70
                    range means. Text that isn't a number goes in as INVALID_NUMBER
                    so the error shows instead of the reading quietly going away. */}
                <Field id="outside_temp_display" label={t('fuel.outsideTemp')} unit={u.temperature.label} error={errors.outside_temp_c}>
                  <NumberInput
                    id="outside_temp_display"
                    value={outsideTempDisplay}
                    onChange={(e) => changeOutsideTemp(e.target.value)}
                    invalid={!!errors.outside_temp_c}
                    disabled={isSubmitting}
                    parsedOnChange
                  />
                </Field>

                {/* OBC subsection — box + buttons retokenized (G4c). B9: these three are
                    genuine USER-INPUT fields (not display-of-canonical), so they compose
                    <Input> inside <Field> (M1).

                    The two numeric ones are UNIT-BEARING. Storage is L/100km and km/h,
                    but the reading the user copies off their trip computer is in
                    `units.consumption` and `units.speed`, so the labels come from those
                    tokens and both fields go through the origin-preserving pair. This
                    note used to say the round trip was canonical-symmetric and that no
                    conversion was needed in either direction; that claim is what let an
                    MPH client type 60 and have 60 km/h stored, a 38% error on a field
                    nothing on the screen said was metric. THE SURFACE survived three
                    phases because it reports to neither leg of the units gate: it holds
                    no numeric literal and calls no formatter, so nothing enumerated it.

                    `obc_trip_duration_s` genuinely is invariant — seconds are not one of
                    the ten quantities — so it keeps a bare label and its own rendering. */}
                <div className="rounded-md border border-border bg-surface-2 p-3 space-y-3">
                  <div className="flex items-center justify-between">
                    <h4 className="text-sm font-medium text-text">{t('fuel.obcTitle')}</h4>
                    <Button
                      size="sm"
                      variant="secondary"
                      icon={Sparkles}
                      onClick={fetchObcSuggestion}
                      disabled={!obcAvailable || obcLoading || isSubmitting}
                      title={!obcAvailable ? t('fuel.obcAutoFillHint') : undefined}
                      loading={obcLoading}
                    >
                      {obcLoading ? t('common:loading') : t('fuel.obcAutoFill')}
                    </Button>
                  </div>
                  <p className="text-xs text-text-mute">{t('fuel.obcHint')}</p>

                  {obcSuggestion && (
                    <div className="rounded-md border border-(--accent-line) bg-(--accent-soft) p-2 flex items-center justify-between gap-2">
                      {/* The suggestion is canonical on the wire, so it is
                          rendered through the same tokens the fields below are
                          labelled with. A preview in L/100km over a field
                          labelled MPG is the same-screen disagreement, and this
                          line is what the user is being asked to approve.

                          Two of the three `?? '—'` markers that used to be here
                          went as a side effect: `format` carries its own absent
                          marker. The third is the trip duration, which is
                          seconds and has no formatter, so it borrows the same
                          constant rather than a matching literal that could
                          drift away from its two neighbours. */}
                      <div id="obc_suggestion_preview" className="text-xs text-text">
                        {u.consumption.format(readNumber(obcSuggestion.obc_l_per_100km))} ·{' '}
                        {u.speed.format(readNumber(obcSuggestion.obc_avg_speed_kmh))} · s:{' '}
                        {obcSuggestion.obc_trip_duration_s ?? NOT_AVAILABLE}
                      </div>
                      <div className="flex gap-1">
                        <Button size="sm" variant="primary" onClick={acceptObcSuggestion}>{t('fuel.obcSuggestionAccept')}</Button>
                        <Button size="sm" variant="secondary" onClick={() => setObcSuggestion(null)}>{t('fuel.obcSuggestionDismiss')}</Button>
                      </div>
                    </div>
                  )}

                  {obcMessage && <p className="text-xs text-text-mute">{obcMessage}</p>}

                  <div className="grid grid-cols-3 gap-2">
                    <Field id="obc_l_per_100km" label={t('fuel.obcConsumption')} unit={u.consumption.label} error={errors.obc_l_per_100km}>
                      <NumberInput id="obc_l_per_100km" {...registerDecimal(register, 'obc_l_per_100km')} invalid={!!errors.obc_l_per_100km} disabled={isSubmitting} />
                    </Field>
                    <Field id="obc_avg_speed_kmh" label={t('fuel.obcAvgSpeed')} unit={u.speed.label} error={errors.obc_avg_speed_kmh}>
                      <NumberInput id="obc_avg_speed_kmh" {...registerDecimal(register, 'obc_avg_speed_kmh')} invalid={!!errors.obc_avg_speed_kmh} disabled={isSubmitting} />
                    </Field>
                    <Field id="obc_trip_duration_s" label={t('fuel.obcDuration')} error={errors.obc_trip_duration_s}>
                      <Input type="text" id="obc_trip_duration_s" inputMode="text" placeholder={t('fuelRecordForm.obcDurationPlaceholder')} {...register('obc_trip_duration_s')} invalid={!!errors.obc_trip_duration_s} disabled={isSubmitting} />
                    </Field>
                  </div>
                </div>
              </div>
            )}
          </div>

          <Field id="notes" label={t('common:notes')} error={errors.notes}>
            <Textarea id="notes" rows={3} {...register('notes')} placeholder={t('common:additionalNotes')} invalid={!!errors.notes} disabled={isSubmitting} />
          </Field>

          {/* A new fill-up holds its receipts until it's saved; an edit uploads straight to the record. */}
          <div className="space-y-4 pt-4 border-t border-border">
            <div className="flex items-center gap-2">
              <Paperclip aria-hidden="true" className="w-4 h-4 text-text-mute" />
              <h3 className="text-sm font-semibold text-text-mute uppercase tracking-wide">{t('fuel.receiptAttachments')}</h3>
            </div>
            {isEdit && record ? (
              <>
                <RecordAttachmentList
                  listUrl={`/vehicles/${vin}/fuel/${record.id}/attachments`}
                  refreshTrigger={attachmentRefreshKey}
                  onChanged={refreshFuelRecords}
                />
                <RecordAttachmentUpload
                  uploadUrl={`/vehicles/${vin}/fuel/${record.id}/attachments`}
                  onUploadSuccess={() => setAttachmentRefreshKey((k) => k + 1)}
                  onChanged={refreshFuelRecords}
                />
              </>
            ) : (
              <PendingAttachments
                files={receiptFiles}
                onChange={setReceiptFiles}
                disabled={isSubmitting}
                attachLabel={(name) => t('fuel.attachReceipt', { name })}
                notAttachableLabel={receiptNotAttachable}
              />
            )}
          </div>
        </form>

        <AddressBookQuickAddModal
          isOpen={quickAddOpen}
          nested
          onClose={() => setQuickAddOpen(false)}
          initialName={quickAddName}
          poiCategory="gas_station"
          title={t('fuel.addStation')}
          onAdded={(entry) => {
            handleStationSelect(entry)
            setStationText(entry.business_name || entry.name || '')
          }}
        />
    </FormModalWrapper>
  )
}

// Pins its units for as long as it is open (R4).
export default withUnitSession(FuelRecordForm)
