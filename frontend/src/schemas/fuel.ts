import { z } from 'zod'
import type { TFunction } from 'i18next'
import type { UnitSet } from '@/types/units'
import { formatAtPrecision, withUnitLabel, type QuantityFormat } from '@/utils/unitFormat'
import type { DisplayUnit } from '@/utils/apiFormErrors'
import {
  checkUnitPriceCap,
  makeDateSchema,
  makeOptionalOdometerSchema,
  makeOptionalVolumeSchema,
  makeOptionalCurrencySchema,
  makeOptionalPricePerUnitSchema,
  makeOptionalKwhSchema,
  makeOptionalEngineHoursSchema,
  makeNotesSchema,
  makeNumericField,
  UNIT_PRICE_MAX,
  VOLUME_MAX,
} from './shared'
import { priceOverCanonicalMax } from '@/utils/decimalSafe'
import { lineGross, rebateOverGross, sumCents } from '@/utils/fuelLineMoney'
import {
  FUEL_GRADE_VALUES,
  FUEL_TYPE_VALUES,
  PAYMENT_METHOD_VALUES,
  TRIP_TYPE_VALUES,
} from '../constants/fuel'

/** The server's top for a trip duration: 10,000 hours, in seconds (app/schemas/fuel.py). */
export const OBC_TRIP_DURATION_MAX_S = 36_000_000

/** The trip duration is typed in whole seconds, which no unit set converts. */
export const OBC_TRIP_SECONDS: DisplayUnit = {
  label: 's', // i18n-exempt: the SI symbol, like km and L
  precision: 0,
  toDisplay: (seconds) => seconds ?? null,
}

/**
 * Fuel record schema matching backend Pydantic validators.
 * See: backend/app/schemas/fuel.py
 *
 * Factory, not a constant — see the header of schemas/auth.ts for why.
 *
 * `units` is the client's resolved set. The API caps `price_per_unit` in $/L
 * or $/kg, and the `price_basis` select on this same form decides which unit
 * the typed number is per, so the cap is an object-level check that reads the
 * basis off the parse (Fable F-B4). The form rebuilds the schema when `units`
 * changes.
 *
 * `temperature` is the form's own formatter for the outside temperature, so
 * the range's message names the unit the user typed in. `distance` does the
 * same for the odometer cap.
 */

export const PRICE_BASIS_VALUES = ['per_volume', 'per_weight', 'per_kwh', 'per_tank'] as const

// #164 — the US clear-vs-dyed (farm) diesel distinction.
export const DIESEL_GRADE_VALUES = ['onroad', 'offroad'] as const

// B4 — the scale an octane was read on: RON on European pumps, AKI on
// North American ones. Stored per fill-up, never inferred from the country.
export const OCTANE_SCALE_VALUES = ['RON', 'AKI'] as const
export type OctaneScale = (typeof OCTANE_SCALE_VALUES)[number]

export function isOctaneScale(value: unknown): value is OctaneScale {
  return typeof value === 'string' && (OCTANE_SCALE_VALUES as readonly string[]).includes(value)
}

// Drop empty strings before validating an optional enum — HTML <select>
// elements without a chosen value submit "" by default, and zod's enum
// validator would reject that. Coerce empty -> undefined first.
//
// `.optional()` is required in addition to `z.undefined()` in the union:
// Zod 4 rejects an ABSENT key on a non-optional union even when the union
// accepts undefined. Charge fields are only registered when showKwh is true,
// so gas/diesel submits omit them entirely.
const optionalEnum = <T extends readonly [string, ...string[]]>(values: T) =>
  z
    .union([z.enum(values), z.literal(''), z.undefined()])
    .optional()
    .transform((v) => (v === '' || v === undefined ? undefined : v))

/** The fuels a line can be, as the API's FuelLineIn takes them. */
export const FUEL_LINE_TYPES = ['gasoline', 'e85'] as const

/** What the form knows about its lines that their values don't say. */
export interface FuelLineState {
  /** Whether the user can change the lines at all. Read-only ones aren't theirs to fix. */
  editable: boolean
  /** A line's stored litres while its volume box still reads what it was seeded with. */
  keptLitres: (index: number, liters: unknown) => number | undefined
}

const EDITABLE_LINES: FuelLineState = { editable: true, keptLitres: () => undefined }

/** The top volume box's stored litres while it still reads what it was seeded with. */
export type KeptVolume = (liters: unknown) => number | undefined

const NO_KEPT_VOLUME: KeptVolume = () => undefined

/** The top volume's cap, read as stored while the box is untouched, as a line's is. */
const checkVolumeCap = (t: TFunction, ctx: z.RefinementCtx, liters: unknown, kept: KeptVolume): void => {
  const volume = kept(liters) ?? liters
  if (typeof volume === 'number' && volume > VOLUME_MAX) {
    ctx.addIssue({ code: 'custom', path: ['liters'], message: t('common:validation.volume.tooLarge') })
  }
}

/** Something typed in the box. A value that failed its own check still counts, so it keeps that message. */
const filled = (value: unknown): boolean => value !== undefined && value !== null && value !== ''

/**
 * What a fill-up with 2 or 3 fuels needs from each line, and the rebate check
 * against their gross. One fuel never reaches here, since the form sends no lines then.
 */
const checkFuelLines = (
  t: TFunction,
  ctx: z.RefinementCtx,
  lines: ReadonlyArray<Record<string, unknown>> | undefined,
  rebate: unknown,
  units: UnitSet,
  state: FuelLineState,
): void => {
  if (!lines || lines.length < 2) return
  const gross: number[] = []
  lines.forEach((line, index) => {
    const total = lineGross(line)
    if (total !== undefined) gross.push(total)
    // Read-only lines only count toward the rebate check.
    if (!state.editable) return
    const issue = (name: string, key: string): void => {
      ctx.addIssue({ code: 'custom', path: ['lines', index, name], message: t(key) })
    }
    const { fuel_type: fuel, liters, price_per_unit: price, cost } = line
    if (!filled(fuel)) issue('fuel_type', 'common:validation.fuel.lineFuelRequired')
    if (!filled(liters)) issue('liters', 'common:validation.fuel.lineVolumeRequired')
    else {
      // An untouched volume is checked as stored, since the rounding that shows it can read a tiny
      // one as 0 or 9999.998 L as 10000. A typed one is checked as typed.
      const volume = state.keptLitres(index, liters) ?? liters
      if (volume === 0) issue('liters', 'common:validation.fuel.lineVolumePositive')
      else if (typeof volume === 'number' && volume > VOLUME_MAX) issue('liters', 'common:validation.volume.tooLarge')
    }
    if (!filled(price) && !filled(cost)) issue('price_per_unit', 'common:validation.fuel.linePriceOrTotal')
    // A line is always per volume, so its cap is the per-litre one.
    if (typeof price === 'number' && priceOverCanonicalMax(price, UNIT_PRICE_MAX, units, 'per_volume')) {
      issue('price_per_unit', 'common:validation.price.tooLarge')
    }
  })
  if (typeof rebate === 'number' && rebateOverGross(sumCents(gross), rebate)) {
    ctx.addIssue({ code: 'custom', path: ['rebate'], message: t('common:validation.fuel.rebateOverFuels') })
  }
}

/** The API's outside temperature range, in Celsius (backend app/schemas/fuel.py). */
const OUTSIDE_TEMP_MIN_C = -60
const OUTSIDE_TEMP_MAX_C = 70

export const makeFuelRecordSchema = (
  t: TFunction,
  units: UnitSet,
  temperature: QuantityFormat,
  distance: QuantityFormat,
  lineState: () => FuelLineState = () => EDITABLE_LINES,
  keptVolume: () => KeptVolume = () => NO_KEPT_VOLUME,
) =>
  z.object({
    date: makeDateSchema(t),
    filled_at: z.string().optional(),
    odometer_km: makeOptionalOdometerSchema(t, distance),
    engine_hours: makeOptionalEngineHoursSchema(t),
    // Capped in checkVolumeCap, where an untouched box can be read as stored.
    liters: makeOptionalVolumeSchema(t, Number.POSITIVE_INFINITY),
    propane_liters: makeOptionalVolumeSchema(t),
    kwh: makeOptionalKwhSchema(t),
    // Same 0–100% pattern as def_fill_level (NumberInput / registerDecimal).
    soc_start_pct: makeNumericField(t, {
      min: 0,
      max: 100,
      negativeKey: 'common:validation.def.fillLevelNegative',
      tooLargeKey: 'common:validation.def.fillLevelTooLarge',
      invalidKey: 'common:validation.def.fillLevelInvalid',
    }),
    soc_end_pct: makeNumericField(t, {
      min: 0,
      max: 100,
      negativeKey: 'common:validation.def.fillLevelNegative',
      tooLargeKey: 'common:validation.def.fillLevelTooLarge',
      invalidKey: 'common:validation.def.fillLevelInvalid',
    }),
    charge_level: optionalEnum(['L1', 'L2', 'DCFC'] as const),
    charge_location: optionalEnum(['home', 'public'] as const),
    battery_soh_pct: makeNumericField(t, {
      min: 0,
      max: 100,
      negativeKey: 'common:validation.def.fillLevelNegative',
      tooLargeKey: 'common:validation.def.fillLevelTooLarge',
      invalidKey: 'common:validation.def.fillLevelInvalid',
    }),
    cost: makeOptionalCurrencySchema(t),
    rebate: makeOptionalCurrencySchema(t),
    price_per_unit: makeOptionalPricePerUnitSchema(t),
    price_basis: z.enum(PRICE_BASIS_VALUES).optional(),
    fuel_type_used: optionalEnum(FUEL_TYPE_VALUES),
    // #164 — 50-150 covers AKI and RON plus race fuel; mirrors the backend's
    // _validate_octane band, so a fat-fingered 893 never reaches the wire.
    octane: makeNumericField(t, {
      min: 50,
      max: 150,
      negativeKey: 'common:validation.fuel.octaneTooSmall',
      tooLargeKey: 'common:validation.fuel.octaneTooLarge',
      invalidKey: 'common:validation.fuel.octaneInvalid',
      integerKey: 'common:validation.fuel.octaneInvalid',
    }),
    octane_scale: optionalEnum(OCTANE_SCALE_VALUES),
    // The tank's blend after this fill-up, a whole percent: the API's 0 to 100 band.
    tank_ethanol_pct: makeNumericField(t, {
      min: 0,
      max: 100,
      negativeKey: 'common:validation.fuel.tankEthanolRange',
      tooLargeKey: 'common:validation.fuel.tankEthanolRange',
      invalidKey: 'common:validation.fuel.tankEthanolInvalid',
      integerKey: 'common:validation.fuel.tankEthanolInvalid',
    }),
    diesel_grade: optionalEnum(DIESEL_GRADE_VALUES),
    // #211 — the EN 16942 pump label; the backend upper-cases and validates
    // the same vocabulary.
    fuel_grade: optionalEnum(FUEL_GRADE_VALUES),
    is_full_tank: z.boolean(),
    missed_fillup: z.boolean(),
    is_hauling: z.boolean(),
    notes: makeNotesSchema(t).optional(),
    // Task 8 moved this onto NumberInput/registerDecimal, which can hand the
    // schema INVALID_NUMBER for unparseable text — the old `.or(z.nan())`
    // shape only recognized number/NaN and leaked zod's raw union error.
    // Same percentage concept (and same keys) as DEFRecordForm's fill_level.
    def_fill_level: makeNumericField(t, {
      min: 0,
      max: 100,
      negativeKey: 'common:validation.def.fillLevelNegative',
      tooLargeKey: 'common:validation.def.fillLevelTooLarge',
      invalidKey: 'common:validation.def.fillLevelInvalid',
    }),
    // Issue #69 — extended fuel tracking
    station_address_book_id: z
      .number()
      .int()
      .positive()
      .or(z.nan())
      .transform((val) => (isNaN(val) ? undefined : val))
      .optional(),
    station_name_freetext: z.string().max(150, t('common:validation.fuel.stationNameTooLong')).optional(),
    one_time_visit: z.boolean().optional(),
    driver_user_id: z
      .number()
      .int()
      .positive()
      .or(z.nan())
      .transform((val) => (isNaN(val) ? undefined : val))
      .optional(),
    driver_name_freetext: z.string().max(100, t('common:validation.fuel.driverNameTooLong')).optional(),
    payment_method: optionalEnum(PAYMENT_METHOD_VALUES),
    trip_type: optionalEnum(TRIP_TYPE_VALUES),
    // Held in Celsius (the form converts as you type), but the message names
    // the bounds in the unit the user typed in, so a F user reads -76 to 158.
    outside_temp_c: makeNumericField(t, {
      min: OUTSIDE_TEMP_MIN_C,
      max: OUTSIDE_TEMP_MAX_C,
      negativeKey: 'common:validation.fuel.outsideTempTooLow',
      tooLargeKey: 'common:validation.fuel.outsideTempTooHigh',
      invalidKey: 'common:validation.fuel.outsideTempInvalid',
      messageValues: {
        min: temperature.formatPrimary(OUTSIDE_TEMP_MIN_C),
        max: temperature.formatPrimary(OUTSIDE_TEMP_MAX_C),
      },
    }),
    // Task 8 moved both onto NumberInput/registerDecimal — same reasoning as
    // def_fill_level above. Neither had a custom message before (bare
    // `.min(0)`, zod's default), so both reuse one new "obc" key family.
    obc_l_per_100km: makeNumericField(t, {
      min: 0,
      max: Infinity,
      negativeKey: 'common:validation.fuel.obcNegative',
      tooLargeKey: 'common:validation.fuel.obcTooLarge',
      invalidKey: 'common:validation.fuel.obcInvalid',
    }),
    obc_avg_speed_kmh: makeNumericField(t, {
      min: 0,
      max: Infinity,
      negativeKey: 'common:validation.fuel.obcNegative',
      tooLargeKey: 'common:validation.fuel.obcTooLarge',
      invalidKey: 'common:validation.fuel.obcInvalid',
    }),
    // OBC trip duration accepts ``HH:MM``, ``HH:MM:SS``, or an integer
    // string of seconds. Backend pre-validator in app/schemas/fuel.py
    // parses to canonical seconds; we don't coerce on the frontend so
    // the user's literal input flows through unchanged. Surfaced by
    // issue #69 — many onboard computers display duration as HH:MM.
    obc_trip_duration_s: z
      .string()
      .regex(
        /^(\s*|\d+|\d{1,3}:\d{2}(?::\d{2})?)$/,
        t('common:validation.fuel.obcTripDurationFormat')
      )
      // Only plain seconds can get there: HH:MM:SS tops out at 999:59:59.
      .refine((value) => !/^\d+$/.test(value) || Number(value) <= OBC_TRIP_DURATION_MAX_S, {
        // The server bound's own sentence, so translators see it once.
        message: t('common:httpError.bound.atMost', {
          bound: withUnitLabel(formatAtPrecision(OBC_TRIP_DURATION_MAX_S, 0), OBC_TRIP_SECONDS.label),
        }),
      })
      .optional()
      .or(z.literal('')),
    // Fuel lines (#344): 2 or 3 of them on a flex fuel fill-up, none on any other.
    lines: z
      .array(
        z.object({
          fuel_type: optionalEnum(FUEL_LINE_TYPES),
          ethanol_pct: makeNumericField(t, {
            min: 0,
            max: 100,
            negativeKey: 'common:validation.fuel.tankEthanolRange',
            tooLargeKey: 'common:validation.fuel.tankEthanolRange',
            invalidKey: 'common:validation.fuel.tankEthanolInvalid',
            integerKey: 'common:validation.fuel.tankEthanolInvalid',
          }),
          // Capped in checkFuelLines, where an untouched line can be read as stored.
          liters: makeOptionalVolumeSchema(t, Number.POSITIVE_INFINITY),
          price_per_unit: makeOptionalPricePerUnitSchema(t),
          cost: makeOptionalCurrencySchema(t),
        })
      )
      .optional(),
  })
  .superRefine((data, ctx) => checkVolumeCap(t, ctx, data.liters, keptVolume()))
  .superRefine((data, ctx) => checkUnitPriceCap(t, ctx, data.price_per_unit, units, data.price_basis))
  .superRefine((data, ctx) => checkFuelLines(t, ctx, data.lines, data.rebate, units, lineState()))

// Export both input and output types for Zod v4 zodResolver compatibility
// z.input = what the form supplies (unknown for coerce fields)
// z.output = coerced result after validation (numbers)
export type FuelRecordInput = z.input<ReturnType<typeof makeFuelRecordSchema>>
export type FuelRecordFormData = z.output<ReturnType<typeof makeFuelRecordSchema>>
