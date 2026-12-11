/**
 * The composition layer, mirroring `backend/app/utils/unit_formatting.py`.
 *
 * Everything asserted here is a STRING. The numbers it is built from are pinned
 * one layer down in `unitAdapters.test.ts`; the expectations below are still
 * hand-written from the factor and the input rather than read off a run.
 *
 * The active Intl locale is `en-US` in tests (`constants/i18n.ts` seeds it and
 * nothing changes it here), so grouped output uses a comma.
 */
import { afterEach, describe, it, expect } from 'vitest'
import { setActiveDecimalSeparator } from '@/constants/i18n'
import {
  canonicalFromUnitField,
  costPerDistanceUnitLabel,
  formatAtPrecision,
  formatForAdapter,
  formatCostPerDistance,
  formatVolumePerDistance,
  fuelRateLabel,
  makeUnitFormat,
  resolvedUnitSummary,
  seedUnitField,
  unitFieldUnchanged,
  volumePerDistanceLabel,
  type UnitFieldOrigin,
} from '../unitFormat'
import { UNIT_QUANTITIES, presetUnitsFor, type UnitSet } from '@/types/units'

const IMPERIAL = presetUnitsFor('imperial', 'us')
const METRIC = presetUnitsFor('metric', 'us')
/** Litres, but miles: the set the retired helper could not express. */
const LITRES_MILES: UnitSet = { ...METRIC, distance: 'mi' }
/** The mirror: gallons, but kilometres. */
const GALLONS_KM: UnitSet = { ...IMPERIAL, distance: 'km' }

describe('UK labels (D3)', () => {
  // A UK gallon and UK MPG used to print plain 'gal' and 'MPG', so a UK
  // reader couldn't tell which unit they were looking at.
  const UK = presetUnitsFor('imperial', 'uk')

  it('renders a UK account\'s volume and economy with (UK)', () => {
    const u = makeUnitFormat(UK)
    // 45.4609 L / 4.54609 = 10 UK gal; 282.48 / 9.4 = 30.05 UK MPG.
    expect(u.volume.formatPrimary(45.4609)).toBe('10.00 gal (UK)')
    expect(u.consumption.formatPrimary(9.4)).toBe('30.1 MPG (UK)')
    expect(u.volume.label).toBe('gal (UK)')
    expect(u.consumption.label).toBe('MPG (UK)')
    expect(fuelRateLabel(UK)).toBe('gal (UK)/hr')
  })

  it('leaves a US account\'s labels bare (guard)', () => {
    const u = makeUnitFormat(IMPERIAL)
    expect(u.volume.formatPrimary(37.85411784)).toBe('10.00 gal')
    expect(u.consumption.formatPrimary(9.4)).toBe('25.0 MPG')
    expect(fuelRateLabel(IMPERIAL)).toBe('gal/hr')
  })
})

describe('makeUnitFormat', () => {
  it('answers for every quantity and nothing else', () => {
    const u = makeUnitFormat(IMPERIAL)
    expect(Object.keys(u).sort()).toStrictEqual([...UNIT_QUANTITIES].sort())
  })

  it('exposes the resolved token, label and precision per quantity', () => {
    const u = makeUnitFormat(IMPERIAL)
    expect(u.tread.unit).toBe('in32')
    expect(u.tread.label).toBe('/32 in')
    expect(u.tread.precision).toBe(0)
    expect(u.pressure.label).toBe('PSI')
    expect(makeUnitFormat(METRIC).pressure.label).toBe('kPa')
  })

  it('delegates conversion to the adapter without re-implementing it', () => {
    const u = makeUnitFormat(IMPERIAL)
    // 9/32 in x 0.79375 = 7.14375 mm
    expect(u.tread.toCanonical(9)).toBe(7.14375)
    // 7.5 mm / 0.79375 = 9.448818897637795..., to 12 significant digits
    expect(u.tread.toDisplay(7.5)).toBe(9.44881889764)
  })
})

describe('format', () => {
  it('renders the primary alone when show-both is off', () => {
    const u = makeUnitFormat(IMPERIAL)
    // 7.5 mm is 9.4488... thirty-seconds, and in32 renders at 0 decimals.
    expect(u.tread.format(7.5)).toBe('9/32 in')
    // 240 kPa / 6.894757... = 34.809057..., at 1 decimal.
    expect(u.pressure.format(240)).toBe('34.8 PSI')
  })

  it('suppresses the separating space only for a label that starts with a slash', () => {
    expect(makeUnitFormat(IMPERIAL).tread.format(7.5)).toBe('9/32 in')
    expect(makeUnitFormat(METRIC).tread.format(7.5)).toBe('7.50 mm')
  })

  it('groups thousands in the active locale', () => {
    // 1,609.344 km / 1.609344 = 1000 mi
    expect(makeUnitFormat(IMPERIAL).distance.format(1609.344)).toBe('1,000 mi')
  })

  it('appends the counterpart in parentheses when show-both is on', () => {
    const u = makeUnitFormat(IMPERIAL, true)
    expect(u.tread.format(7.5)).toBe('9/32 in (7.50 mm)')
    // psi counterparts to kpa, never to bar.
    expect(u.pressure.format(240)).toBe('34.8 PSI (240 kPa)')
  })

  it("takes a litre primary's counterpart gallon from secondary_gallon", () => {
    expect(makeUnitFormat(presetUnitsFor('metric', 'us'), true).volume.format(10)).toBe(
      '10.00 L (2.64 gal)'
    )
    // 10 L / 4.54609 = 2.1997... UK gallons, and it says so (D3)
    expect(makeUnitFormat(presetUnitsFor('metric', 'uk'), true).volume.format(10)).toBe(
      '10.00 L (2.20 gal (UK))'
    )
  })

  it('returns N/A for an absent value, with no counterpart', () => {
    const u = makeUnitFormat(IMPERIAL, true)
    expect(u.tread.format(null)).toBe('N/A')
    expect(u.tread.format(undefined)).toBe('N/A')
  })

  it('short-circuits before the counterpart when the primary is undefined', () => {
    // A reciprocal adapter's zero has no display value. Formatting both sides
    // independently would render "N/A (N/A)".
    const u = makeUnitFormat(IMPERIAL, true)
    expect(u.consumption.format(0)).toBe('N/A')
  })
})

describe('formatPrimary', () => {
  it('renders the primary alone even when show-both is ON', () => {
    // ★ WHY THIS EXISTS. The binary `formatDistance(km, system, showBoth)` took
    // the counterpart as an ARGUMENT, and 13 of its 21 read sites declined it:
    // 9 passed `false` outright and 4 left the argument off, which defaults to
    // the same thing. They are chart tooltips, dense table cells and inline
    // spans, where a parenthesised second unit is noise. `format` reads
    // show-both off the resolved set instead, so migrating those sites onto it
    // would start rendering a counterpart nobody asked for at that site. This
    // is the capability that would otherwise have been silently dropped.
    const both = makeUnitFormat(IMPERIAL, true)
    // 1,609.344 km / 1.609344 = 1000 mi, counterpart km at 0 decimals.
    expect(both.distance.format(1609.344)).toBe('1,000 mi (1,609 km)')
    expect(both.distance.formatPrimary(1609.344)).toBe('1,000 mi')
  })

  it('is the same string as format when show-both is off', () => {
    const single = makeUnitFormat(IMPERIAL)
    for (const quantity of UNIT_QUANTITIES) {
      expect(single[quantity].formatPrimary(240)).toBe(single[quantity].format(240))
    }
  })

  it('keeps the slash-label spacing rule and the absent marker', () => {
    const both = makeUnitFormat(IMPERIAL, true)
    expect(both.tread.formatPrimary(7.5)).toBe('9/32 in')
    expect(both.distance.formatPrimary(null)).toBe('N/A')
    expect(both.consumption.formatPrimary(0)).toBe('N/A')
  })
})

describe('volume per distance', () => {
  // ★ WHAT THE RETIRED HELPER DID. `UnitFormatter.formatVolumePerDistance` took
  // the resolved set and then derived BOTH halves of the compound unit from
  // `units.volume`: a litre set answered per 1,000 km, anything else answered
  // per 1,000 mi. It is the one shape the units gate deliberately cannot see,
  // because `formatVolume(units)` is correct and this was CALL-SITE IDENTICAL.
  // The two mixed sets below are the whole point: neither answer it could give
  // was right for them.

  it('renders a metric set per 1,000 km and an imperial one per 1,000 mi', () => {
    // The two controls. Both were already right, and both must stay right, or
    // the fix is a different bug rather than a fix.
    expect(formatVolumePerDistance(METRIC, 3.4)).toBe('3.4')
    expect(volumePerDistanceLabel(METRIC)).toBe('L/1,000 km')
    // 3.785411784 L is one US gallon; per 1,000 km is 1.609344 per 1,000 mi.
    expect(formatVolumePerDistance(IMPERIAL, 3.785411784)).toBe('1.6')
    expect(volumePerDistanceLabel(IMPERIAL)).toBe('gal/1,000 mi')
  })

  it('★ a litres-and-miles set reads litres per 1,000 MILES', () => {
    // 3.4 L/1,000 km x 1.609344 km/mi = 5.4717696, one decimal 5.5. The retired
    // helper answered '3.4' under an 'L/1,000 km' label, because both halves
    // read the volume token.
    expect(formatVolumePerDistance(LITRES_MILES, 3.4)).toBe('5.5')
    expect(formatVolumePerDistance(LITRES_MILES, 3.4)).not.toBe('3.4')
    expect(volumePerDistanceLabel(LITRES_MILES)).toBe('L/1,000 mi')
  })

  it('★ a gallons-and-kilometres set reads gallons per 1,000 KILOMETRES', () => {
    // The mirror, so nothing above is satisfied by an inverted branch. One US
    // gallon per 1,000 km stays one gallon per 1,000 km; the retired helper
    // multiplied by the mile factor anyway and answered '1.6' under
    // 'gal/1,000 mi'.
    expect(formatVolumePerDistance(GALLONS_KM, 3.785411784)).toBe('1.0')
    expect(formatVolumePerDistance(GALLONS_KM, 3.785411784)).not.toBe('1.6')
    expect(volumePerDistanceLabel(GALLONS_KM)).toBe('gal/1,000 km')
  })

  it('takes the gallon flavour from the resolved token, not from an assumption', () => {
    // 4.54609 L is one IMPERIAL gallon; per 1,000 km is 1.609344 per 1,000 mi.
    const uk = presetUnitsFor('imperial', 'uk')
    expect(formatVolumePerDistance(uk, 4.54609)).toBe('1.6')
    expect(volumePerDistanceLabel(uk)).toBe('gal (UK)/1,000 mi')
    // The three expectations `unitsSummaryHelpers.test.ts` held before these
    // functions moved, carried over unchanged so the move cannot lose them.
    // 4.7 / 3.785411784 x 1.609344 = 1.998; 4.7 / 4.54609 x 1.609344 = 1.664.
    expect(formatVolumePerDistance(METRIC, 4.7)).toBe('4.7')
    expect(formatVolumePerDistance(IMPERIAL, 4.7)).toBe('2.0')
    expect(formatVolumePerDistance(uk, 4.7)).toBe('1.7')
  })
})

describe('cost per distance', () => {
  // ★ WHAT THE RETIRED PAIR DID. `UnitFormatter.formatCostPerDistance(km, system)`
  // and `getCostPerDistanceLabel(system)` decided a DISTANCE on the binary
  // system, which spec D8 collapses from VOLUME. Task 6 migrated the odometer
  // beside them and left these, so a `{volume:'L', distance:'mi'}` account read
  // a miles odometer under a "Cost/100 km" caption: before task 6 the two were
  // wrong together, which is less visible and no more correct.
  //
  // The DENOMINATORS are unchanged: 100 km and 1,000 mi are what shipped. What
  // changed is which one an account gets, and that the "Cost/" half is now a
  // translated key at the call site instead of two hardcoded English strings.

  it('renders a metric set per 100 km and an imperial one per 1,000 mi', () => {
    // The two controls, carried over from unitsSummaryHelpers.test.ts
    // unchanged. Both were already right and both must stay right, or the fix
    // is a different bug rather than a fix.
    // $0.10/km x 100 = $10.00 per 100 km.
    expect(formatCostPerDistance(METRIC, 0.1, 'USD')).toBe('$10.00')
    expect(costPerDistanceUnitLabel(METRIC)).toBe('100 km')
    // $0.10/km x 1.609344 x 1000 = $160.93 per 1,000 mi.
    expect(formatCostPerDistance(IMPERIAL, 0.1, 'USD')).toBe('$160.93')
    expect(costPerDistanceUnitLabel(IMPERIAL)).toBe('1,000 mi')
  })

  it('★ a litres-and-miles set reads cost per 1,000 MILES', () => {
    // The set the retired pair could not express: it read 'metric' off the
    // litres and answered '$10.00' under 'Cost/100 km' for an account whose
    // odometer, since task 6, reads miles.
    expect(formatCostPerDistance(LITRES_MILES, 0.1, 'USD')).toBe('$160.93')
    expect(formatCostPerDistance(LITRES_MILES, 0.1, 'USD')).not.toBe('$10.00')
    expect(costPerDistanceUnitLabel(LITRES_MILES)).toBe('1,000 mi')
  })

  it('★ a gallons-and-kilometres set reads cost per 100 KILOMETRES', () => {
    // The mirror, so nothing above is satisfied by an inverted branch. The
    // retired pair read 'imperial' off the gallons and answered '$160.93'
    // under 'Cost/1k Miles' for an account that chose kilometres.
    expect(formatCostPerDistance(GALLONS_KM, 0.1, 'USD')).toBe('$10.00')
    expect(formatCostPerDistance(GALLONS_KM, 0.1, 'USD')).not.toBe('$160.93')
    expect(costPerDistanceUnitLabel(GALLONS_KM)).toBe('100 km')
  })

  it('takes the volume token out of the decision entirely', () => {
    // ★ The property both cases above rest on, stated once: for a fixed
    // distance token the answer does not move when the volume one does. Three
    // volume tokens, one distance token, one answer.
    const answers = new Set(
      (['L', 'gal_us', 'gal_uk'] as const).map((volume) =>
        formatCostPerDistance({ ...IMPERIAL, volume }, 0.1, 'USD')
      )
    )
    expect([...answers]).toStrictEqual(['$160.93'])
  })

  it('renders the currency and locale it is given, not a hardcoded dollar', () => {
    // The two arguments the call sites thread through from the currency
    // preference. Non-breaking spaces are what Intl emits for these locales.
    expect(formatCostPerDistance(METRIC, 0.1, 'EUR', 'de-DE')).toBe('10,00\u00a0€')
    expect(costPerDistanceUnitLabel(METRIC)).toBe('100 km')
  })

  it('renders a zero rate as a zero, not as an absent value', () => {
    // A vehicle with no fuel records legitimately reports zero, and the
    // retired formatter printed it. `formatUtils.formatCurrency` would have
    // rendered '-' here, which is why this composes Intl directly.
    expect(formatCostPerDistance(METRIC, 0, 'USD')).toBe('$0.00')
  })
})

describe('toDisplayText', () => {
  it('renders the converted number grouped, at the unit precision, with no label', () => {
    // The label is composed by the caller. LiveLink renders the number and the
    // unit in different type sizes, and used to reimplement both halves.
    expect(makeUnitFormat(IMPERIAL).distance.toDisplayText(1609.34)).toBe('1,000')
    expect(makeUnitFormat(IMPERIAL).pressure.toDisplayText(240)).toBe('34.8')
    expect(makeUnitFormat(METRIC).pressure.toDisplayText(240)).toBe('240')
  })

  it('renders an absent value as the empty string, matching toInputValue', () => {
    expect(makeUnitFormat(IMPERIAL).distance.toDisplayText(null)).toBe('')
    expect(makeUnitFormat(IMPERIAL).consumption.toDisplayText(0)).toBe('')
  })
})

describe('formatAtPrecision', () => {
  it('groups and fixes the decimals in the active locale', () => {
    expect(formatAtPrecision(3200, 0)).toBe('3,200')
    expect(formatAtPrecision(12.6, 2)).toBe('12.60')
    expect(formatAtPrecision(1000.4, 0)).toBe('1,000')
  })
})

describe('toInputValue', () => {
  it('renders at the unit precision, ungrouped, for a number input', () => {
    // A grouped "1,000" is not a valid <input type="number"> value.
    expect(makeUnitFormat(IMPERIAL).distance.toInputValue(1609.34)).toBe('1000')
    expect(makeUnitFormat(IMPERIAL).tread.toInputValue(7.5)).toBe('9')
    expect(makeUnitFormat(METRIC).tread.toInputValue(7.5)).toBe('7.50')
    expect(makeUnitFormat(IMPERIAL).pressure.toInputValue(240)).toBe('34.8')
  })

  it('renders an absent value as the empty string, not "null"', () => {
    expect(makeUnitFormat(IMPERIAL).tread.toInputValue(null)).toBe('')
    expect(makeUnitFormat(IMPERIAL).tread.toInputValue(undefined)).toBe('')
  })

  it('renders a reciprocal zero as empty rather than Infinity', () => {
    expect(makeUnitFormat(IMPERIAL).consumption.toInputValue(0)).toBe('')
  })
})

describe('resolvedUnitSummary', () => {
  it('lists the imperial preset, one label per quantity in declaration order', () => {
    expect(resolvedUnitSummary(IMPERIAL)).toBe('mi, mph, ft, gal, MPG, PSI, °F, lb, lb-ft, /32 in')
  })

  it('lists the metric preset, whose pressure is kPa and never bar', () => {
    // The fixed string this replaced said "bar", which no preset has ever
    // resolved to: `presetUnitsFor('metric', ...)` names `kpa`.
    expect(resolvedUnitSummary(METRIC)).toBe('km, km/h, m, L, L/100km, kPa, °C, kg, Nm, mm')
  })

  it('follows each quantity of a mixed set rather than collapsing from volume', () => {
    // R1's example: litres, MILES and PSI. The settings screen used to collapse
    // this to `metric` and tell the user they use kilometres and bar.
    const mixed: UnitSet = { ...METRIC, distance: 'mi', pressure: 'psi' }
    expect(resolvedUnitSummary(mixed)).toBe('mi, km/h, m, L, L/100km, PSI, °C, kg, Nm, mm')
  })

  it('follows a set that collapses to imperial but is metric in three quantities', () => {
    const mixed: UnitSet = { ...IMPERIAL, temperature: 'c', torque: 'nm', tread: 'mm' }
    expect(resolvedUnitSummary(mixed)).toBe('mi, mph, ft, gal, MPG, PSI, °C, lb, Nm, mm')
  })

  it('reads the consumption token rather than deriving it from volume', () => {
    // `km_l` is the one consumption token no preset uses, so a summary that
    // derived consumption from `units.volume` would say L/100km here.
    const mixed: UnitSet = { ...METRIC, consumption: 'km_l' }
    expect(resolvedUnitSummary(mixed)).toBe('km, km/h, m, L, km/L, kPa, °C, kg, Nm, mm')
  })
})

describe('seedUnitField', () => {
  it('remembers the canonical value alongside the string it produced', () => {
    const u = makeUnitFormat(IMPERIAL)
    expect(seedUnitField(7.5, u.tread)).toStrictEqual({ canonical: 7.5, display: '9' })
  })

  it('seeds an absent value as an empty field with no canonical origin', () => {
    const u = makeUnitFormat(IMPERIAL)
    expect(seedUnitField(null, u.tread)).toStrictEqual({ canonical: null, display: '' })
  })
})

describe('canonicalFromUnitField', () => {
  const u = makeUnitFormat(IMPERIAL)
  const seeded: UnitFieldOrigin = { canonical: 7.5, display: '9' }

  it('returns the ORIGINAL canonical value when the field was not edited', () => {
    // ★ The whole point. 7.5 mm displays as 9/32 in, and 9/32 in converts back
    // to 7.14375 mm, so a form that re-converted an untouched field would
    // rewrite a stored value the user never touched.
    expect(canonicalFromUnitField('9', seeded, u.tread)).toBe(7.5)
  })

  it('converts the typed value once the field differs from what it was seeded with', () => {
    // 10/32 in x 0.79375 = 7.9375 mm
    expect(canonicalFromUnitField('10', seeded, u.tread)).toBe(7.9375)
  })

  it('reads a cleared field as null, not as the value it used to hold', () => {
    expect(canonicalFromUnitField('', seeded, u.tread)).toBeNull()
    expect(canonicalFromUnitField('   ', seeded, u.tread)).toBeNull()
  })

  it('reads a field that was empty and stayed empty as null', () => {
    const blank: UnitFieldOrigin = { canonical: null, display: '' }
    expect(canonicalFromUnitField('', blank, u.tread)).toBeNull()
  })

  it('converts an entry typed into a field that started empty', () => {
    const blank: UnitFieldOrigin = { canonical: null, display: '' }
    // 4/32 in x 0.79375 = 3.175 mm
    expect(canonicalFromUnitField('4', blank, u.tread)).toBe(3.175)
  })

  it('★ keeps a canonical ZERO whose unit has no finite display for it', () => {
    // ★ FOUND BY MUTATION, not by reading. Deleting `unitFieldUnchanged`'s
    // exact-string leg killed NOTHING, because the numeric leg answers the same
    // for every value whose display is a number. The one case where it does not
    // is a RECIPROCAL quantity at canonical zero: `mpg` has no finite display
    // for 0, so `toInputValue` returns `''` and the origin is
    // `{canonical: 0, display: ''}` — a field that legitimately reads empty
    // while holding a value. The numeric leg's own empty-origin guard rejects
    // it, so without the string leg an untouched save turns a recorded 0 into
    // null. `format`'s docstring already calls this boundary out on the render
    // side; this is its entry side.
    const u = makeUnitFormat(IMPERIAL)
    const origin = seedUnitField(0, u.consumption)
    expect(origin).toStrictEqual({ canonical: 0, display: '' })
    expect(canonicalFromUnitField('', origin, u.consumption)).toBe(0)
  })

  it('★ still reads a CLEARED zero field as null, where the display was a number', () => {
    // The mirror, and the second thing mutation found: deleting the BLANK leg
    // also killed nothing. It is what separates the case above from this one.
    // A linear quantity at zero seeds `'0.00'`, and `Number('')` is 0, so the
    // numeric leg alone would read a cleared box as unchanged and keep the
    // zero the user had just deleted.
    const metric = makeUnitFormat(METRIC)
    const origin = seedUnitField(0, metric.tread)
    expect(origin).toStrictEqual({ canonical: 0, display: '0.00' })
    expect(canonicalFromUnitField('', origin, metric.tread)).toBeNull()
  })

  it('rejects text that is not a number instead of storing NaN', () => {
    const blank: UnitFieldOrigin = { canonical: null, display: '' }
    expect(canonicalFromUnitField('abc', blank, u.tread)).toBeNull()
  })

  it('is an identity for a metric field, where display and canonical agree', () => {
    const metric = makeUnitFormat(METRIC)
    const origin = seedUnitField(7.5, metric.tread)
    expect(origin.display).toBe('7.50')
    expect(canonicalFromUnitField('7.50', origin, metric.tread)).toBe(7.5)
    expect(canonicalFromUnitField('8', origin, metric.tread)).toBe(8)
  })

  it('returns the ORIGINAL canonical when the control hands back its own spelling of the seeded value', () => {
    // ★ The spelling gap, which is a data defect and not a tidiness one.
    // `toInputValue` writes `toFixed(precision)`, so 9.07 kg seeds a lb field
    // as '20.00'. A <select> option value and a react-hook-form NUMBER field
    // both round-trip through `Number`, so the only string they can offer back
    // is '20'. String equality alone reads that as an EDIT and reconverts:
    // 20 lb is 9.07184 kg, so a user who opened a propane record and saved it
    // untouched moved the stored tank size.
    //
    // Phase 3a task 3c met this on the fuel odometer and dodged it by pinning
    // `mi` and `km` to zero decimals, where the two spellings coincide. Mass
    // carries two decimals, so the dodge does not reach it and the comparison
    // has to be about the QUANTITY rather than about the characters.
    const um = makeUnitFormat({ ...METRIC, mass: 'lb' })
    const origin = seedUnitField(9.07, um.mass)
    expect(origin.display).toBe('20.00')
    expect(canonicalFromUnitField('20', origin, um.mass)).toBe(9.07)
    // The number the string comparison alone would have stored.
    expect(canonicalFromUnitField('20', origin, um.mass)).not.toBe(9.07184)
    // A real edit still converts: 21 lb x 0.45359237 = 9.52543977 kg.
    expect(canonicalFromUnitField('21', origin, um.mass)).toBe(9.52543977)
    // ★ Folded here rather than standing alone, because on its own it holds at
    // t=0 and would assert nothing. `Number('')` is 0, so a numeric untouched
    // test that skipped the empty-origin guard would read a typed 0 as
    // "unchanged" and store null where the user entered a real zero.
    const blank: UnitFieldOrigin = { canonical: null, display: '' }
    expect(canonicalFromUnitField('0', blank, um.mass)).toBe(0)
  })

  it('honours a per-quantity override rather than the preset it came from', () => {
    // A custom user with metric everything but imperial tread.
    const custom: UnitSet = { ...METRIC, tread: 'in32' }
    const cu = makeUnitFormat(custom)
    const origin = seedUnitField(7.5, cu.tread)
    expect(origin.display).toBe('9')
    expect(canonicalFromUnitField('10', origin, cu.tread)).toBe(7.9375)
  })

  it('accepts a number and keeps an untouched origin', () => {
    // A number field hands back 20, never '20.00', so this is the spelling gap
    // again without the String() the forms used to wrap it in.
    const um = makeUnitFormat({ ...METRIC, mass: 'lb' })
    const origin = seedUnitField(9.07, um.mass)
    expect(origin.display).toBe('20.00')
    expect(canonicalFromUnitField(20, origin, um.mass)).toBe(9.07)
    // A real edit still converts: 21 lb x 0.45359237 = 9.52543977 kg.
    expect(canonicalFromUnitField(21, origin, um.mass)).toBe(9.52543977)
  })

  it('treats null and undefined as an empty field', () => {
    const metric = makeUnitFormat(METRIC)
    const origin = seedUnitField(7.5, metric.tread)
    expect(origin.display).toBe('7.50')
    expect(canonicalFromUnitField(null, origin, metric.tread)).toBeNull()
    expect(canonicalFromUnitField(undefined, origin, metric.tread)).toBeNull()
    // The case that tells '' from 'undefined': a blank MPG box holding a real 0
    // only keeps it if an absent value reads as the empty string.
    const imperial = makeUnitFormat(IMPERIAL)
    const zero = seedUnitField(0, imperial.consumption)
    expect(zero).toStrictEqual({ canonical: 0, display: '' })
    expect(canonicalFromUnitField(null, zero, imperial.consumption)).toBe(0)
    expect(canonicalFromUnitField(undefined, zero, imperial.consumption)).toBe(0)
  })

  it('never returns NaN', () => {
    // Every table adapter nulls NaN on its own, so this one passes junk straight
    // through. That way the helper's guard is the only thing standing.
    const passThrough = formatForAdapter(
      {
        unit: 'kg',
        label: 'kg',
        precision: 2,
        toCanonical: (typed) => (typed === undefined ? null : typed),
        toDisplay: (canonical) => (canonical === undefined ? null : canonical),
      },
      null,
      false
    )
    const blank: UnitFieldOrigin = { canonical: null, display: '' }
    const seeded = seedUnitField(5, passThrough)
    expect(passThrough.toCanonical(Number.NaN)).toBeNaN()
    for (const origin of [blank, seeded]) {
      expect(canonicalFromUnitField(Number.NaN, origin, passThrough)).toBeNull()
      expect(canonicalFromUnitField(Number.POSITIVE_INFINITY, origin, passThrough)).toBeNull()
      expect(canonicalFromUnitField(Number.NEGATIVE_INFINITY, origin, passThrough)).toBeNull()
      expect(canonicalFromUnitField('abc', origin, passThrough)).toBeNull()
      expect(canonicalFromUnitField('NaN', origin, passThrough)).toBeNull()
      expect(canonicalFromUnitField('Infinity', origin, passThrough)).toBeNull()
    }
    // A real linear adapter carries Infinity straight through, so pin it there too.
    expect(u.distance.toCanonical(Number.POSITIVE_INFINITY)).toBe(Number.POSITIVE_INFINITY)
    expect(canonicalFromUnitField(Number.POSITIVE_INFINITY, blank, u.distance)).toBeNull()
    expect(canonicalFromUnitField('Infinity', blank, u.distance)).toBeNull()
  })

  it('a typed 0 into an empty origin is 0, not null', () => {
    const blank: UnitFieldOrigin = { canonical: null, display: '' }
    expect(canonicalFromUnitField(0, blank, u.distance)).toBe(0)
  })

  it('a finite entry that overflows in the conversion is null, not Infinity', () => {
    const blank: UnitFieldOrigin = { canonical: null, display: '' }
    const miles = makeUnitFormat(IMPERIAL).distance
    // 1.5e308 is finite, and times 1.609344 it isn't.
    expect(miles.toCanonical(1.5e308)).toBe(Number.POSITIVE_INFINITY)
    expect(canonicalFromUnitField('1.5e308', blank, miles)).toBeNull()
    expect(canonicalFromUnitField(1.5e308, blank, miles)).toBeNull()
  })
})

describe('the untouched rule reads text the way the reader types it (#332)', () => {
  // Seeds are going to land in the reader's notation, so a comma reader's box
  // says `1,5` where the origin says `1.5`. Number() can't read that, and it
  // reads a de `1.000` (a thousand) as 1. Text goes through the live mark now.
  afterEach(() => setActiveDecimalSeparator(null))
  const origin = (display: string): UnitFieldOrigin => ({ canonical: 42, display })

  it('a comma seed of the same number is unchanged under either mark', () => {
    expect(unitFieldUnchanged('1,5', origin('1.5'))).toBe(true)
    setActiveDecimalSeparator('comma')
    expect(unitFieldUnchanged('1,5', origin('1.5'))).toBe(true)
  })

  it('a comma reader\'s 1.000 is a thousand, not the 1.0 it was seeded with', () => {
    setActiveDecimalSeparator('comma')
    expect(unitFieldUnchanged('1.000', origin('1.0'))).toBe(false)
  })

  it('the same number spelled differently is still unchanged', () => {
    expect(unitFieldUnchanged('20', origin('20.00'))).toBe(true)
    expect(unitFieldUnchanged(20, origin('20.00'))).toBe(true)
    setActiveDecimalSeparator('comma')
    expect(unitFieldUnchanged('20', origin('20.00'))).toBe(true)
    expect(unitFieldUnchanged('20,0', origin('20.00'))).toBe(true)
    expect(unitFieldUnchanged(20, origin('20.00'))).toBe(true)
  })

  it('the old notation of the seed stays unchanged, even where the hint reads it otherwise', () => {
    // The trade we took: under a period, `1,500` reads 1500, but it's also the
    // seed `1.500` written the comma way, so a box left over from a mid-draft
    // switch keeps its stored value.
    expect(unitFieldUnchanged('1,500', origin('1.500'))).toBe(true)
  })

  it('a number is never parsed, so the mark can\'t move it', () => {
    setActiveDecimalSeparator('comma')
    expect(unitFieldUnchanged(1.5, origin('1.5'))).toBe(true)
    expect(unitFieldUnchanged(1.778, origin('1.779'))).toBe(false)
  })

  it('a blank box is a change and an empty origin never matches a number', () => {
    for (const mark of [null, 'comma'] as const) {
      setActiveDecimalSeparator(mark)
      expect(unitFieldUnchanged('', origin('0.00'))).toBe(false)
      expect(unitFieldUnchanged('   ', origin('0.00'))).toBe(false)
      expect(unitFieldUnchanged('0', origin(''))).toBe(false)
      expect(unitFieldUnchanged('0,0', origin(''))).toBe(false)
      expect(unitFieldUnchanged(0, origin(''))).toBe(false)
      expect(unitFieldUnchanged('', origin(''))).toBe(true)
    }
  })

  it('canonicalFromUnitField reads typed text with the live mark', () => {
    const blank: UnitFieldOrigin = { canonical: null, display: '' }
    const metric = makeUnitFormat(METRIC)
    setActiveDecimalSeparator('comma')
    expect(canonicalFromUnitField('1,5', blank, metric.distance)).toBe(1.5)
    expect(canonicalFromUnitField('1.234,5', blank, metric.distance)).toBe(1234.5)
    // A seeded box shown the comma way and left alone keeps its stored value.
    const seeded = seedUnitField(7.5, makeUnitFormat(IMPERIAL).tread)
    expect(canonicalFromUnitField('9', seeded, makeUnitFormat(IMPERIAL).tread)).toBe(7.5)
    const oil = seedUnitField(4.7, makeUnitFormat(IMPERIAL).volume)
    expect(canonicalFromUnitField(oil.display.replace('.', ','), oil, makeUnitFormat(IMPERIAL).volume)).toBe(4.7)
  })

  it('canonicalFromUnitField never stringifies a number on the way in', () => {
    // Every form hands it an RHF number. `String(12.345)` read the comma way
    // is 12345, so a number has to skip the text path entirely.
    const blank: UnitFieldOrigin = { canonical: null, display: '' }
    const metric = makeUnitFormat(METRIC)
    setActiveDecimalSeparator('comma')
    expect(canonicalFromUnitField(12.345, blank, metric.distance)).toBe(12.345)
    expect(canonicalFromUnitField(12.345, origin('12.300'), metric.distance)).toBe(12.345)
  })
})
