/**
 * Composition layer: turn a canonical number into the string a user reads, and
 * into the string a form field holds.
 *
 * The frontend mirror of `backend/app/utils/unit_formatting.py`. It sits on top
 * of the conversion layer (`utils/unitAdapters.ts`) and is the first place the
 * show-both grammar (a primary representation, optionally followed by its
 * counterpart in parentheses) is assembled. The adapters are deliberately
 * primitive so that composition lives here instead of leaking into them.
 *
 * **Everything user-visible here returns a `string`; every number that reaches
 * it has already been converted by the layer below.** `toDisplay` and
 * `toCanonical` are re-exposed per quantity purely as delegation, so a call
 * site holds one object rather than an adapter and a formatter; they contain no
 * arithmetic of their own.
 *
 * `format` short-circuits on null before the counterpart is considered, exactly
 * as the backend does: naively formatting both sides of an absent value would
 * render `"N/A (N/A)"`. The check is the primary adapter's own `toDisplay`, not
 * a string comparison, so a coincidentally N/A-shaped label cannot fool it.
 *
 * ★ `toInputValue` and the two `UnitField` helpers are the ENTRY and STORAGE
 * boundary, and they exist because a display unit that only formats corrupts
 * data. Binding decision D2 requires one unit for entry and display, so once a
 * tread field reads `9/32 in` the input means thirty-seconds too. The trap is
 * the round trip: 7.50 mm shows as 9, and 9 converts back to 7.14375 mm, so a
 * user who opens a form, edits an unrelated field and saves would silently
 * rewrite a value they never touched. `seedUnitField` records the canonical
 * value each field was populated from, and `canonicalFromUnitField` gives that
 * value straight back when the field still reads what it was seeded with. Every
 * form path (add, edit, and any separate reading path) must go through both, or
 * the one that does not becomes the corrupting one.
 *
 * ★ PRICE OBEYS THE SAME PROTOCOL AND CANNOT USE THESE TWO FUNCTIONS, which is
 * why `unitFieldUnchanged` is exported rather than inlined. Both helpers here
 * require a `QuantityFormat`, and price is not a quantity: its display
 * MULTIPLIES by the denominator factor where a volume adapter divides, so
 * canonical $1.20/L pushed through a UK-gallon volume formatter renders `0.26`
 * where price semantics want about `5.46/gal`. Its pair lives beside the price
 * arithmetic in `utils/decimalSafe.ts` (`seedPriceField` /
 * `canonicalFromPriceField`) and shares this module's untouched predicate, so
 * the one decision both make has one implementation.
 *
 * There are no translated strings in this module. Unit labels are symbols, not
 * prose, and `"N/A"` matches what `UnitFormatter` has always rendered; adding
 * `i18next.t()` here would need namespace-qualified keys, since this is not a
 * component and has no `useTranslation`.
 */

import { getActiveDecimalMark, getActiveLocale } from '@/constants/i18n'
import { cachedCurrencyFormat, cachedNumberFormat } from './numberFormatCache'
import { UNIT_QUANTITIES, type UnitQuantity, type UnitSet } from '@/types/units'
import { adapterFor, counterpartFor, type UnitAdapter, type UnitToken } from './unitAdapters'
import { parseDecimalInput } from './decimalInput'

/**
 * What `format` renders when there is no value to render.
 *
 * Exported because a value beside a formatted one has to spell absence the same
 * way: the fuel form's OBC preview renders two quantities through `format` and
 * a trip duration in seconds, which is not a quantity and has no formatter. A
 * literal there would silently disagree the day this constant moves, and the
 * module docstring above deliberately leaves that door open.
 */
export const NOT_AVAILABLE = 'N/A'

/** One quantity's units, resolved for a particular client. */
export interface QuantityFormat {
  /** The resolved token, e.g. `'in32'`. */
  readonly unit: UnitToken
  /** The unit's display label, e.g. `'/32 in'`. */
  readonly label: string
  /** Decimal places this unit is read and entered at. */
  readonly precision: number
  /** Canonical to this unit. Exact; the conversion layer's answer, unrounded. */
  toDisplay(canonical: number | null | undefined): number | null
  /** This unit to canonical. Exact; the conversion layer's answer, unrounded. */
  toCanonical(typed: number | null | undefined): number | null
  /**
   * Canonical to an ungrouped JS-notation string (`toFixed(precision)`), which is
   * what origins hold and code reads back with `Number()`. It's never the box
   * text itself: the box converts to the reader's mark (`registerDecimal`'s
   * setter, `toReadersNotation` for a controlled box).
   */
  toInputValue(canonical: number | null | undefined): string
  /**
   * Canonical to the grouped number a reader sees, with NO label.
   *
   * `format` is the whole string; this is its numeric half, for a call site
   * that renders the label separately (LiveLink's gauges set the unit in a
   * smaller type size). An absent value is `''` rather than `'N/A'`, matching
   * `toInputValue`: a caller composing its own label supplies its own absent
   * marker, and `'N/A'` beside a unit label would read as a value.
   */
  toDisplayText(canonical: number | null | undefined): string
  /**
   * Canonical to a labelled string in THIS unit only, never the counterpart.
   *
   * ★ It exists because the capability would otherwise have been silently
   * dropped in the migration. The binary `formatDistance(km, system, showBoth)`
   * took the counterpart as an ARGUMENT, and 13 of its 21 read sites declined
   * it: 9 passed `false` outright and 4 left the argument off, which defaulted
   * to the same thing. They are chart tooltips, dense table cells and inline
   * spans, where a parenthesised second unit is noise rather than information.
   * `format` reads show-both off the resolved set, so moving those sites onto
   * it would start rendering a counterpart nobody asked for AT THAT SITE.
   * Show-both is a preference about a reading, not about every reading.
   *
   * (An earlier revision of this comment said "eleven of the 27 sites", which
   * was wrong twice: 27 counts the whole binary-distance surface, and 6 of
   * those are `getDistanceUnit` / `kmToMiles` sites with no `showBoth`
   * parameter to decline.)
   */
  formatPrimary(canonical: number | null | undefined): string
  /**
   * Canonical to a labelled string, with the counterpart when show-both is on.
   *
   * ★ The short-circuit below is about an ABSENT PRIMARY, not about a complete
   * pair, so a present primary whose COUNTERPART is undefined renders
   * `'0.00 L/100km (N/A)'`. That is reachable exactly once per quantity: a
   * linear primary at zero paired with a reciprocal counterpart. It is the
   * honest reading (the primary really is zero and the counterpart really has
   * no finite value) and `unitFormatFuelRate.test.ts` pins it, because an
   * unasserted boundary is one somebody later "fixes" into `'N/A'` and loses a
   * true number.
   */
  format(canonical: number | null | undefined): string
}

/** Every quantity, resolved for a particular client. */
export type UnitFormat = Readonly<Record<UnitQuantity, QuantityFormat>>

/**
 * A unit-bearing form field's canonical origin.
 *
 * `display` is the string `seedUnitField` produced, kept so that "the user did
 * not touch this" is a comparison rather than a guess. Re-typing the same
 * displayed value counts as untouched, which is correct: the displayed quantity
 * did not change, so neither should the stored one.
 */
export interface UnitFieldOrigin {
  /** The canonical value the field was populated from, if any. */
  canonical: number | null
  /** The string that canonical value produced, in the client's unit. */
  display: string
}

/**
 * Render a number at a fixed precision, grouped for the active locale.
 *
 * Exported because a value OUTSIDE the unit system still has to be rendered the
 * same way: LiveLink's RPM, voltage and percentage gauges carry a precision but
 * no adapter, and formatting them locally is how `telemetryUnits.ts` grew a
 * second implementation of this function.
 *
 * @param value The already-converted display value.
 * @param precision Decimal places.
 * @returns The grouped string, e.g. `'1,000'`.
 */
export function formatAtPrecision(value: number, precision: number): string {
  const locale = getActiveLocale()
  return cachedNumberFormat(`${locale}|${precision}`, locale, {
    minimumFractionDigits: precision,
    maximumFractionDigits: precision,
  }).format(value)
}

/**
 * Put a unit label after an already formatted number.
 *
 * The separating space is suppressed for a label that starts with `/`, so tread
 * reads `'9/32 in'` rather than `'9 /32 in'`. Exported for text that converts
 * its own number first (a server bound rounded toward the safe side).
 *
 * @param number The formatted number.
 * @param label The unit's display label.
 * @returns The labelled string.
 */
export function withUnitLabel(number: string, label: string): string {
  return label.startsWith('/') ? `${number}${label}` : `${number} ${label}`
}

// Float dust from a conversion shouldn't push a whole number over the next step.
const ROUNDING_SLACK = 1e-9

/**
 * A canonical bound in a field's unit, rounded at the field's precision toward
 * the side the bound allows, so the number shown is one the bound takes.
 *
 * `upper` and `inclusive` are in DISPLAY terms: an "at most" floors and an "at
 * least" ceils; "less than" ceils and "more than" floors, so the next step in
 * is one it takes. The 422 path and the client caps both say a bound through
 * here, so the two can't drift.
 *
 * @param canonical The bound in canonical units (km, L, °C).
 * @param unit The field's unit: its label, precision and conversion.
 * @param upper Whether the bound is a top in the field's unit.
 * @param inclusive Whether the bound itself is allowed.
 * @returns The rounded number and its labelled text, or null when it doesn't convert.
 */
export function boundInUnit(
  canonical: number,
  unit: Pick<QuantityFormat, 'label' | 'precision' | 'toDisplay'>,
  upper: boolean,
  inclusive: boolean
): { value: number; text: string } | null {
  const display = unit.toDisplay(canonical)
  if (display === null || !Number.isFinite(display)) return null
  const step = 10 ** unit.precision
  const rounded = upper !== inclusive
    ? Math.ceil(display * step - ROUNDING_SLACK) / step
    : Math.floor(display * step + ROUNDING_SLACK) / step
  // + 0 turns a -0 from the rounding into 0, or a zero bound reads "-0".
  const value = rounded + 0
  return { value, text: withUnitLabel(formatAtPrecision(value, unit.precision), unit.label) }
}

/**
 * Render one adapter's view of a canonical value, label included.
 *
 * @param adapter The adapter to render through.
 * @param canonical The canonical value.
 * @returns The labelled string, or `'N/A'` when there is nothing to render.
 */
function render(adapter: UnitAdapter, canonical: number | null | undefined): string {
  const display = adapter.toDisplay(canonical)
  if (display === null) return NOT_AVAILABLE
  return withUnitLabel(formatAtPrecision(display, adapter.precision), adapter.label)
}

/**
 * Build one quantity's formatter.
 *
 * @param units The client's resolved unit set.
 * @param quantity Which quantity to build.
 * @param showBoth Whether to append the counterpart representation.
 * @returns The quantity's formatter.
 */
function quantityFormat(units: UnitSet, quantity: UnitQuantity, showBoth: boolean): QuantityFormat {
  return formatForAdapter(adapterFor(units, quantity), counterpartFor(units, quantity), showBoth)
}

/**
 * Build a formatter around an adapter chosen by the caller.
 *
 * Exists for the one quantity the resolved vocabulary cannot name: engine oil
 * capacity is read in quarts wherever fuel is read in gallons, and `UnitSet`
 * has no quart token (see `utils/oilCapacityUnit.ts`). Exported so that
 * quantity gets the SAME surface as every table-driven one, rather than a
 * second hand-written `QuantityFormat` free to drift from this one.
 *
 * @param adapter The unit to read and write in.
 * @param counterpart The show-both companion, or null when there is none.
 * @param showBoth Whether to append the counterpart representation.
 * @returns The formatter.
 */
export function formatForAdapter(
  adapter: UnitAdapter,
  counterpart: UnitAdapter | null,
  showBoth: boolean
): QuantityFormat {
  return {
    unit: adapter.unit,
    label: adapter.label,
    precision: adapter.precision,
    toDisplay: (canonical) => adapter.toDisplay(canonical),
    toCanonical: (typed) => adapter.toCanonical(typed),
    toInputValue(canonical) {
      const display = adapter.toDisplay(canonical)
      return display === null ? '' : display.toFixed(adapter.precision)
    },
    toDisplayText(canonical) {
      const display = adapter.toDisplay(canonical)
      return display === null ? '' : formatAtPrecision(display, adapter.precision)
    },
    formatPrimary(canonical) {
      return render(adapter, canonical)
    },
    format(canonical) {
      // Null short-circuits BEFORE the counterpart, or an absent value renders
      // as "N/A (N/A)".
      if (adapter.toDisplay(canonical) === null) return NOT_AVAILABLE
      const primary = render(adapter, canonical)
      if (!showBoth || counterpart === null) return primary
      return `${primary} (${render(counterpart, canonical)})`
    },
  }
}

/**
 * Build the formatters for a resolved unit set.
 *
 * The non-hook entry point: anything outside a component (an export, a chart
 * transform, a test) resolves its own set and calls this. `useUnitFormat()`
 * wraps it for components.
 *
 * @param units The client's resolved unit set.
 * @param showBoth Whether to append each counterpart representation.
 * @returns One formatter per quantity.
 */
export function makeUnitFormat(units: UnitSet, showBoth = false): UnitFormat {
  const out = {} as Record<UnitQuantity, QuantityFormat>
  for (const quantity of UNIT_QUANTITIES) {
    out[quantity] = quantityFormat(units, quantity, showBoth)
  }
  return out
}

/**
 * Every quantity's unit label for a resolved set, as one comma-separated list.
 *
 * ★ WHY THIS EXISTS, and it is a correctness fix rather than a convenience.
 * The settings screen used to choose between two fixed sentences, "Using
 * imperial units: gallons, miles, MPG, °F, PSI, lbs, lb-ft" and "Using metric
 * units: liters, kilometers, L/100km, °C, bar, kg, Nm", on the collapsed binary
 * system. That system is derived from VOLUME (spec D8), so a
 * `{volume:'L', distance:'mi', pressure:'psi'}` account was shown the metric
 * sentence and TOLD IT USES KILOMETRES AND BAR. It uses miles and PSI. Plan 3b
 * ruling R1: that is not explanatory copy needing an exemption, it is the app
 * stating something false about the reader's own settings, so the sentence is
 * composed from the resolved set instead of selected from two.
 *
 * ★ The labels come from `UNIT_ADAPTERS` through `adapterFor`, which is the same
 * table every rendered quantity in the app reads its label from. A second table
 * of prose unit names ("gallons", "kilometers") would be a fourth parallel unit
 * vocabulary of exactly the kind this workstream has been unpicking, and it
 * could drift from what the screens actually render. It also means the list
 * needs no translation: these are symbols, not prose, and the surrounding
 * sentence is the translated part.
 *
 * ★ It walks `UNIT_QUANTITIES` rather than a hand-picked list. The sentence it
 * replaced named seven of the ten quantities, and a list maintained by hand is
 * a floor: speed, length and tread were simply missing, so a user with imperial
 * tread and metric everything else read a description that could not mention
 * it. `UNIT_QUANTITIES` carries a compile-time completeness proof, so a
 * quantity added later appears here without anybody remembering to add it.
 *
 * @param units The client's resolved unit set.
 * @returns The ten labels, in `UNIT_QUANTITIES` order, e.g.
 *   `'mi, mph, ft, gal, MPG, PSI, °F, lb, lb-ft, /32 in'`.
 */
export function resolvedUnitSummary(units: UnitSet): string {
  return UNIT_QUANTITIES.map((quantity) => adapterFor(units, quantity).label).join(', ')
}

/**
 * How many of the reader's distance units a consumption rate is quoted over.
 *
 * Not a conversion factor: it is the denominator the DEF and propane cards have
 * always shown, and `volumePerDistanceLabel` spells it out beside the number.
 */
const VOLUME_PER_DISTANCE_OVER = 1000

/** Decimal places a volume-per-distance rate is read at. */
const VOLUME_PER_DISTANCE_PRECISION = 1

/**
 * Render a volume-per-distance rate in the reader's OWN two units.
 *
 * ★ IT TAKES BOTH HALVES FROM THE RESOLVED SET, and that is the whole change.
 * `UnitFormatter.formatVolumePerDistance` lived in `utils/units.ts` and derived
 * the DISTANCE half from `units.volume`: a litre set rendered per 1,000 km and
 * every other set rendered per 1,000 mi. So a `{volume:'L', distance:'mi'}`
 * account read a kilometre rate on the same DEF card whose odometer column read
 * miles, and neither answer the helper could give was right for it. Its own
 * comment promised "Distance migrates in 3b, per file, with its neighbours";
 * this is that migration, landed in the same change as those neighbours.
 *
 * ★ AND IT IS THE SHAPE THE UNITS GATE DELIBERATELY CANNOT SEE.
 * `formatVolume(units)` is correct and this was CALL-SITE IDENTICAL to it, so
 * no lexical rule separates them (`validate-units.ts` says so at length); it
 * was carried by `units.manifest.json` instead, which is reviewed rather than
 * matched. Nothing mechanical would have found it.
 *
 * ★ WHY IT MOVED FILES RATHER THAN GROWING A SECOND TABLE. `utils/units.ts`
 * cannot import `adapterFor`: `unitAdapters.ts` builds its table from
 * `UnitConverter` at module scope, so a runtime import back would form a cycle
 * (that file's `import type` comment states the hazard). Left there, the
 * distance half would have needed a `KM_PER_DISTANCE_UNIT` map beside
 * `LITERS_PER_VOLUME_UNIT`, a second dispatch of a decision the adapter table
 * already makes, and a second copy of a unit decision is the defect this
 * workstream keeps unpicking. Here both halves come from `adapterFor`, so there
 * is nothing to drift.
 *
 * @param units The client's resolved unit set.
 * @param litersPer1kKm The canonical rate, litres per 1,000 km.
 * @returns The rate in the set's own units, at one decimal, with NO label.
 */
export function formatVolumePerDistance(units: UnitSet, litersPer1kKm: number): string {
  const volume = adapterFor(units, 'volume').toDisplay(litersPer1kKm) ?? 0
  // Per 1,000 km to per 1,000 of the reader's own distance unit. One mile is
  // 1.609344 km, so the same volume covers that many fewer of them and the
  // rate rises by the same factor. The canonical length of one display unit is
  // exactly what the distance adapter's `toCanonical(1)` answers, so no factor
  // is spelled here.
  //
  // ★ THE `?? 1` THAT USED TO BE HERE WAS A GUARD NO TEST COULD KILL, and it
  // was worse than unkillable: `toCanonical` returns null only for an ABSENT or
  // NaN input, and `1` is neither, so the fallback could never fire, and if it
  // somehow did it would substitute a kilometre for a mile and report a wrong
  // number confidently. Replacing it with `?? 1` -> `as number` survived the
  // whole suite, which is this phase's own test for a predicate that should not
  // exist. The assertion says what is true instead of pretending to handle what
  // is not.
  const canonicalPerDistanceUnit = adapterFor(units, 'distance').toCanonical(1)!
  return formatAtPrecision(volume * canonicalPerDistanceUnit, VOLUME_PER_DISTANCE_PRECISION)
}

/**
 * The compound label a volume-per-distance rate is read under.
 *
 * Composed from the two adapters rather than selected from two fixed strings,
 * for the reason `resolvedUnitSummary` gives at length: a second table of unit
 * names is a parallel vocabulary that can disagree with what the screens
 * render. `getVolumePerDistanceLabel` was such a selection and could produce
 * only `'L/1,000 km'` or `'gal/1,000 mi'`; the two mixed spellings a custom
 * account can hold were not expressible at all.
 *
 * @param units The client's resolved unit set.
 * @returns e.g. `'gal/1,000 mi'`, `'L/1,000 km'`, or `'L/1,000 mi'`.
 */
export function volumePerDistanceLabel(units: UnitSet): string {
  const over = formatAtPrecision(VOLUME_PER_DISTANCE_OVER, 0)
  return `${adapterFor(units, 'volume').label}/${over} ${adapterFor(units, 'distance').label}`
}

/**
 * The dimensionless denominator a fuel rate is quoted over.
 *
 * Engine hours are outside the unit system entirely (backend ruling R6: they
 * have no adapter), so the suffix is held FIXED while the volume half flips.
 * It is a symbol rather than prose, like every other label in this module.
 */
const PER_HOUR = '/hr'
/** The period suffix a towable's propane rate is quoted over. */
export const PER_MONTH = '/mo'

/**
 * Render an engine-hours fuel rate in the reader's own volume unit.
 *
 * ★ IT IS THE VOLUME QUANTITY, NOT A QUANTITY OF ITS OWN, and that is what
 * makes it expressible at all. `UnitFormatter.formatFuelRate(lPerHr, system)`
 * branched on the binary system, which is collapsed from VOLUME (spec D8), so
 * it was accidentally right about which quantity decides and wrong about which
 * unit that quantity names: it read the INSTANCE-wide mutable gallon static
 * (`getGallonStandard()`), so a `gal_uk` account on a US-default instance saw
 * a GPH figure computed on US gallons beside a volume column already showing
 * imperial ones. Here both come from `units.volume`, so there is nothing left
 * to disagree.
 *
 * ★ THE SUFFIX GOES ON EACH REPRESENTATION, NEVER ON THE COMPOSED STRING.
 * `"3.20 L/hr (0.70 gal/hr)"` states two rates; `"3.20 L (0.70 gal)/hr"`
 * states neither. This is `unit_formatting.format_rate`'s rule and the reason
 * this is a function here rather than a `QuantityFormat` member: `format`
 * composes the counterpart itself and has nowhere to put a per-side suffix.
 *
 * ★ ZERO IS A REAL RATE HERE, where the binary formatter answered `'N/A'`.
 * Volume is a linear quantity, so no fuel burned over an interval is 0.00 L/hr
 * and saying so is truthful; `'N/A'` claimed the figure was unknown. (Fuel
 * ECONOMY is the opposite case and keeps its `'N/A'` at zero by construction:
 * MPG is reciprocal, so a canonical zero has no finite value to print.)
 *
 * @param units The client's resolved unit set.
 * @param lPerHr The canonical rate, litres per hour.
 * @param showBoth Whether to append the counterpart representation.
 * @returns e.g. `'3.20 L/hr'`, `'0.85 gal/hr'`, or `'N/A'`.
 */
export function formatFuelRate(
  units: UnitSet,
  lPerHr: number | null | undefined,
  showBoth = false
): string {
  return formatVolumeRate(units, lPerHr, PER_HOUR, showBoth)
}

/**
 * Render a volume rate over a fixed period in the reader's own volume unit:
 * the mechanism behind `formatFuelRate`, with the period as a parameter so a
 * towable's propane per MONTH renders by the same rule. The suffix goes on
 * each representation, never on the composed string (see `formatFuelRate`).
 *
 * @param units The client's resolved unit set.
 * @param litersPerPeriod The canonical rate, litres per the period.
 * @param suffix The period suffix, e.g. `'/hr'` or `PER_MONTH`.
 * @param showBoth Whether to append the counterpart representation.
 * @returns e.g. `'5.49 gal/mo'`, `'20.80 L/mo (5.49 gal/mo)'`, or `'N/A'`.
 */
export function formatVolumeRate(
  units: UnitSet,
  litersPerPeriod: number | null | undefined,
  suffix: string,
  showBoth = false
): string {
  const adapter = adapterFor(units, 'volume')
  // Null short-circuits BEFORE the counterpart, exactly as `format` does.
  if (adapter.toDisplay(litersPerPeriod) === null) return NOT_AVAILABLE
  const primary = `${render(adapter, litersPerPeriod)}${suffix}`
  const counterpart = counterpartFor(units, 'volume')
  if (!showBoth || counterpart === null) return primary
  return `${primary} (${render(counterpart, litersPerPeriod)}${suffix})`
}

/**
 * The compound label an engine-hours fuel rate is read under.
 *
 * Composed from the volume adapter rather than selected from two fixed
 * strings, for the reason `resolvedUnitSummary` gives at length.
 * `getFuelRateUnit(system)` could answer only `'L/hr'` or `'GPH'`, and `'GPH'`
 * names a gallon without saying which: the same three characters were shown to
 * a US-gallon and a UK-gallon account for two different numbers. `'gal/hr'`
 * matches the label the volume adapter puts on every other gallon in the app,
 * and matches what `unit_derived.format_fuel_rate` renders in a PDF.
 *
 * @param units The client's resolved unit set.
 * @returns e.g. `'L/hr'` or `'gal/hr'`.
 */
export function fuelRateLabel(units: UnitSet): string {
  return `${adapterFor(units, 'volume').label}${PER_HOUR}`
}

/**
 * How many of the reader's distance units a COST rate is quoted over.
 *
 * ★ NOT A CONVERSION FACTOR, and not a new decision either. These two numbers
 * are exactly what `UnitFormatter.formatCostPerDistance` has always used, and
 * what its label named in prose: a kilometre reader has always read cost per
 * 100 km and a mile reader cost per 1,000 mi. What moved is only WHICH of the
 * two a given account gets. The retired pair chose on the binary `UnitSystem`,
 * which spec D8 collapses from VOLUME, so a `{volume:'L', distance:'mi'}`
 * account read "Cost/100 km" beside an odometer column reading miles. Plan 3b
 * task 6 migrated that odometer and left this, so the two DISAGREED ON SCREEN
 * until now: before task 6 both were wrong together, which is less visible and
 * no more correct.
 *
 * A `Record` over the token rather than a ternary, for the reason
 * `PropaneRecordForm`'s example table gives: a distance unit added later cannot
 * compile without stating what it is quoted over, where an `else` arm would
 * silently answer 1,000 for it.
 *
 * The two conventions are not arbitrary and are not interchangeable: 100 km and
 * 1,000 mi are the denominators fuel-cost figures are published under in each
 * vocabulary, and they differ by more than the unit conversion does.
 */
const COST_PER_DISTANCE_OVER: Readonly<Record<UnitSet['distance'], number>> = {
  km: 100,
  mi: 1000,
}

/** Decimal places a currency figure is read at on a summary card. */
const COST_PER_DISTANCE_PRECISION = 2

/**
 * Render a cost-per-distance rate in the reader's OWN distance unit.
 *
 * ★ IT TAKES THE DISTANCE FROM THE RESOLVED SET, and it had to move files to do
 * it, exactly as `formatVolumePerDistance` did in task 6. `utils/units.ts`
 * cannot import `adapterFor`: `unitAdapters.ts` builds its table from
 * `UnitConverter` at module scope, so a runtime import back would form a cycle.
 * Left there, this would have needed a `KM_PER_DISTANCE_UNIT` map beside
 * `LITERS_PER_VOLUME_UNIT`, a second dispatch of a decision the adapter table
 * already makes, and a second copy of a unit decision is the defect this
 * workstream keeps unpicking. `formatCostPerVolume` stays in `units.ts` for the
 * mirror reason: it needs no adapter, only the litres-per-unit factor.
 *
 * The currency formatting is `formatCostPerVolume`'s, character for character,
 * rather than `formatUtils.formatCurrency`: that helper renders a zero as `'-'`
 * unless asked otherwise, and a zero cost per distance is a real figure a
 * vehicle with no fuel records legitimately reports.
 *
 * @param units The client's resolved unit set.
 * @param costPerKm The canonical rate, currency per kilometre.
 * @param currencyCode The reader's currency.
 * @param locale The reader's locale.
 * @returns e.g. `'$10.00'` per 100 km, or `'$160.93'` per 1,000 mi.
 */
export function formatCostPerDistance(
  units: UnitSet,
  costPerKm: number,
  currencyCode: string,
  locale = 'en-US'
): string {
  // Cost per km to cost per one of the reader's distance units, then to cost
  // per however many of them the convention quotes. The canonical length of one
  // display unit is exactly what the distance adapter's `toCanonical(1)`
  // answers, so no mile factor is spelled here; the old code spelled `1.60934`
  // inline, a fourteenth copy of a constant `UnitConverter` already declared.
  // The non-null assertion rather than a `?? 1` fallback, for the reason
  // `formatVolumePerDistance` states: `1` is neither absent nor NaN, so the
  // fallback was unreachable, and a reachable one would quietly quote a mile
  // rate as a kilometre rate.
  const canonicalPerDistanceUnit = adapterFor(units, 'distance').toCanonical(1)!
  const over = COST_PER_DISTANCE_OVER[units.distance]
  // The unit-derived factors are already multiplied into the value, so the
  // formatter depends only on the locale, the currency and the precision.
  return cachedCurrencyFormat(locale, currencyCode, COST_PER_DISTANCE_PRECISION).format(
    costPerKm * canonicalPerDistanceUnit * over
  )
}

/** Decimal places for a cost over ONE distance unit (e.g. `$0.189/mi`). */
const COST_PER_SINGLE_DISTANCE_PRECISION = 3

/**
 * Render a cost rate over exactly ONE of the reader's distance units.
 *
 * The macro companion to {@link formatCostPerDistance}, which quotes the same
 * canonical rate over 1,000 mi / 100 km. Three decimals because a per-mile
 * figure lives in the cents-and-tenths range (`$0.189`), where two would round
 * away the part worth reading.
 *
 * @param units The client's resolved unit set.
 * @param costPerKm The canonical rate, currency per kilometre.
 * @param currencyCode The reader's currency.
 * @param locale The reader's locale.
 * @returns e.g. `'$0.189'` per mi, or `'$0.117'` per km.
 */
export function formatCostPerSingleDistanceUnit(
  units: UnitSet,
  costPerKm: number,
  currencyCode: string,
  locale = 'en-US'
): string {
  const canonicalPerDistanceUnit = adapterFor(units, 'distance').toCanonical(1)!
  return cachedCurrencyFormat(locale, currencyCode, COST_PER_SINGLE_DISTANCE_PRECISION).format(
    costPerKm * canonicalPerDistanceUnit
  )
}

/**
 * The single distance unit's label, e.g. `'mi'` or `'km'`.
 *
 * @param units The client's resolved unit set.
 */
export function singleDistanceUnitLabel(units: UnitSet): string {
  return adapterFor(units, 'distance').label
}

/**
 * The single volume unit's label, e.g. `'gal'` or `'L'`.
 *
 * @param units The client's resolved unit set.
 */
export function singleVolumeUnitLabel(units: UnitSet): string {
  return adapterFor(units, 'volume').label
}

/**
 * A fuel price over ONE of the reader's volume units, at three places.
 *
 * Fuel prices are read to the tenth of a cent (`$2.986/gal`), which the
 * two-place `UnitFormatter.formatCostPerVolume` would round away.
 *
 * @param units The client's resolved unit set.
 * @param pricePerLiter The canonical price, currency per litre.
 * @param currencyCode The reader's currency.
 * @param locale The reader's locale.
 * @returns e.g. `'$2.986'` per gal.
 */
export function formatPricePerVolumeUnit(
  units: UnitSet,
  pricePerLiter: number,
  currencyCode: string,
  locale = 'en-US'
): string {
  const litersPerUnit = adapterFor(units, 'volume').toCanonical(1)!
  return cachedCurrencyFormat(locale, currencyCode, 3).format(pricePerLiter * litersPerUnit)
}

/**
 * A volume in the reader's unit with its label, at a chosen precision.
 *
 * @param units The client's resolved unit set.
 * @param liters The canonical volume in litres.
 * @param digits Decimal places.
 * @returns e.g. `'10.77 gal'` (`'10,77 gal'` in German), or `'N/A'` for a missing value.
 *
 * Reads the active locale ambiently, like `formatAtPrecision` and the
 * `UnitFormatter` family, instead of taking a `locale` argument the way the
 * currency helpers above do. A bare number has no currency to resolve, so the
 * one app-wide locale is the only source it needs.
 */
export function formatVolumeWithUnit(units: UnitSet, liters: number | null | undefined, digits = 2): string {
  const adapter = adapterFor(units, 'volume')
  const value = adapter.toDisplay(liters)
  return value == null || Number.isNaN(value) ? NOT_AVAILABLE : `${formatAtPrecision(value, digits)} ${adapter.label}`
}

/**
 * How far one unit of currency of fuel goes, as a bare number in the reader's
 * distance unit (the `10.595` of `10.595 mi/$`).
 *
 * @param units The client's resolved unit set.
 * @param kmPerCurrencyUnit The canonical figure, kilometres per currency unit.
 * @returns The number at three places, grouped and punctuated for the active
 *   locale (`10,595` in German), or `'N/A'`.
 *   Reads the active locale ambiently, like `formatVolumeWithUnit`.
 */
export function formatDistancePerCurrencyUnit(units: UnitSet, kmPerCurrencyUnit: number | null | undefined): string {
  const value = adapterFor(units, 'distance').toDisplay(kmPerCurrencyUnit)
  return value == null || Number.isNaN(value) ? NOT_AVAILABLE : formatAtPrecision(value, 3)
}

/**
 * The denominator a cost-per-distance figure is read under, as a unit phrase.
 *
 * Composed from the distance adapter rather than selected from two fixed
 * strings, for the reason `resolvedUnitSummary` gives at length.
 * `getCostPerDistanceLabel` was such a selection AND it returned hardcoded
 * English: `'Cost/1k Miles'` and `'Cost/100 km'` bypassed i18n entirely, so
 * every reader of every language got those two strings. This returns only the
 * unit half; the "Cost/" is a translated key at the call site, which is the
 * same split `fuelList.avgFuelRate` uses.
 *
 * The number is grouped for the active locale, matching
 * `volumePerDistanceLabel`, so a French reader reads `1 000 mi`.
 *
 * @param units The client's resolved unit set.
 * @returns e.g. `'100 km'` or `'1,000 mi'`.
 */
export function costPerDistanceUnitLabel(units: UnitSet): string {
  const over = formatAtPrecision(COST_PER_DISTANCE_OVER[units.distance], 0)
  return `${over} ${adapterFor(units, 'distance').label}`
}

/**
 * Populate a unit-bearing form field, remembering where its value came from.
 *
 * @param canonical The stored canonical value, or null for an empty field.
 * @param quantity The formatter for the field's quantity.
 * @returns The field's display string and its canonical origin.
 */
export function seedUnitField(
  canonical: number | null | undefined,
  quantity: QuantityFormat
): UnitFieldOrigin {
  return { canonical: canonical ?? null, display: quantity.toInputValue(canonical) }
}

/**
 * Read a unit-bearing form field back into canonical storage.
 *
 * An untouched field returns the canonical value it was seeded from, NOT a
 * re-conversion of its display string: converting `7.50 mm` to `9/32 in` and
 * back yields `7.14375 mm`, so re-converting would corrupt a field the user
 * never edited. See the module docstring.
 *
 * ★ "Untouched" is a question about the QUANTITY, not about the characters,
 * and that distinction is a data defect rather than a nicety. `seedUnitField`
 * writes `toFixed(precision)`, so 9.07 kg seeds a pound field as `'20.00'`; a
 * `<select>` option value and a react-hook-form NUMBER field both round-trip
 * through `Number`, so the only string either can offer back is `'20'`. On
 * characters alone that reads as an edit and reconverts, storing 9.07184 kg in
 * a record the user only opened. Phase 3a task 3c met this on the fuel
 * odometer and sidestepped it by pinning `mi` and `km` to zero decimals, where
 * the two spellings coincide; mass carries two, so the sidestep does not reach
 * it. Comparing numerically covers both and needs no per-unit precision to
 * hold.
 *
 * The empty-origin guard is load bearing: `Number('')` is 0, so without it a
 * field that started empty would read a typed `0` as unchanged and store null.
 *
 * Takes a number too, since that's what a form's number field hands back, and
 * null or undefined read as an empty box. A number is used as is and text is
 * read with the reader's decimal mark, the way the box's hint reads it. Never
 * stringify a number to get here: `String(12.345)` read the comma way is 12345.
 * NaN, Infinity and junk text come back null so none of it reaches the wire.
 *
 * @param typed What the input currently holds, as text or as a number.
 * @param origin What `seedUnitField` recorded for this field.
 * @param quantity The formatter for the field's quantity.
 * @returns The canonical value to store, or null when the field is empty or
 *   holds something that is not a finite number.
 */
export function canonicalFromUnitField(
  typed: string | number | null | undefined,
  origin: UnitFieldOrigin,
  quantity: QuantityFormat
): number | null {
  const entry = typed ?? ''
  if (unitFieldUnchanged(entry, origin)) return origin.canonical
  const value = typeof entry === 'number' ? entry : readTypedText(entry)
  if (value === null || !Number.isFinite(value)) return null
  // A finite entry can still overflow on the way: 1e308 mi is Infinity km.
  const out = quantity.toCanonical(value)
  return out !== null && Number.isFinite(out) ? out : null
}

/**
 * `canonicalFromUnitField` for a box that holds what the user typed, like a
 * controlled NumberInput's text. It's the same thing now that the main helper
 * reads text with the reader's mark; the name stays so callers say what they hold.
 *
 * @param typed What the input currently holds.
 * @param origin What `seedUnitField` recorded for this field.
 * @param quantity The formatter for the field's quantity.
 * @returns The canonical value to store, or null when the field is empty or not a number.
 */
export function canonicalFromTypedUnitField(
  typed: string,
  origin: UnitFieldOrigin,
  quantity: QuantityFormat
): number | null {
  return canonicalFromUnitField(typed, origin, quantity)
}

/** Typed text read with the reader's mark, or null when it's blank or not a number. */
function readTypedText(text: string): number | null {
  const parsed = parseDecimalInput(text, getActiveDecimalMark())
  return parsed.kind === 'value' ? parsed.value : null
}

/**
 * Whether a seeded field still holds the QUANTITY it was populated with.
 *
 * ★ EXPORTED SO THERE IS ONE ANSWER TO "DID THE USER TOUCH THIS", and that is
 * the whole reason it is a function rather than three lines inlined twice.
 * Price is not a quantity (`decimalSafe.ts` explains at length why it cannot
 * borrow a `QuantityFormat`: a price adapter MULTIPLIES by the denominator
 * factor where a volume one divides), so it carries its own seed/read pair.
 * The untouched decision, though, is identical for both and it has already
 * been subtly wrong twice: once by comparing characters rather than the
 * number, and once by reading a typed `0` in a field that started empty as
 * unchanged. A second copy is a second place for the third mistake.
 *
 * A NUMBER (what a form field hands back) is unchanged when it equals the
 * seeded display's number. TEXT (what a box holds) goes through these legs, in
 * order, because the order is load bearing:
 *
 *   1. the exact string, which is the common case and needs no arithmetic;
 *   2. a BLANK entry is a change, always. It has to be tested before the
 *      numeric leg, because `Number('')` is 0 and a field seeded with `'0.00'`
 *      would otherwise read a cleared box as untouched and keep the zero;
 *   3. the seed written the comma way. The display is JS notation and a comma
 *      reader's box shows `1,5`, so either spelling of it counts. That also
 *      covers a box left in the old notation after a mid-draft mark switch.
 *      The catch: under a period, `1,500` against a `1.500` seed is unchanged
 *      even though the hint reads 1500. We took that (#332);
 *   4. the same number spelled differently, read with the reader's mark.
 *      `seedUnitField` writes `toFixed(precision)`, so 9.07 kg seeds a pound
 *      field as `'20.00'` while a `<select>` can only hand back `'20'`. On
 *      characters alone that reads as an edit and reconverts, storing
 *      9.07184 kg in a record the user only opened. It used to be `Number()`,
 *      which read a de `1.000` (a thousand) as the `1.0` it was seeded with.
 *
 * The empty-origin guard is what keeps a field that STARTED empty from
 * reading a typed `0` as unchanged and storing null.
 *
 * @param typed What the input currently holds, as text or as a number.
 * @param origin What the field was seeded with.
 * @returns True when the stored value must be handed back unconverted.
 */
export function unitFieldUnchanged(typed: string | number, origin: UnitFieldOrigin): boolean {
  if (typeof typed === 'number') return origin.display !== '' && typed === Number(origin.display)
  if (typed === origin.display) return true
  if (typed.trim() === '' || origin.display === '') return false
  if (typed === origin.display.replace('.', ',')) return true
  return readTypedText(typed) === Number(origin.display)
}
