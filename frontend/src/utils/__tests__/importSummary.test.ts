import { describe, expect, it } from 'vitest'
import i18next, { type TFunction } from 'i18next'
import vehiclesEn from '../../locales/en/vehicles.json'
import {
  buildImportSummary,
  FUEL_IMPORT_KEYS,
  hasRowErrors,
  HOURS_IMPORT_KEYS,
  importCountSummary,
  importResultToast,
  IMPORT_LIST_TOAST_MS,
  listMessages,
  ODOMETER_IMPORT_KEYS,
  SECTIONS,
  type CsvImportResult,
  type ImportSectionResult,
} from '../importSummary'

// Echoes the key, plus the count when one is passed, so a count that never
// reaches its line still fails.
const t = ((key: string, options?: { count?: number }): string =>
  options?.count === undefined ? key : `${key}=${options.count}`) as unknown as TFunction

// The shipped English bundle through a real i18next instance, bound to
// 'common' like the app's default, so a key that isn't namespace-qualified
// can't resolve by accident.
const english = async (): Promise<TFunction> => {
  const instance = i18next.createInstance()
  await instance.init({
    lng: 'en',
    ns: ['common', 'vehicles'],
    defaultNS: 'common',
    resources: { en: { common: {}, vehicles: vehiclesEn } },
    interpolation: { escapeValue: false },
  })
  return instance.t
}

const bucket = (success: number, skipped = 0, errors = 0): ImportSectionResult => ({
  success_count: success,
  skipped_count: skipped,
  error_count: errors,
})

const FIVE_SECTIONS = {
  service_records: bucket(2, 1),
  fuel_records: bucket(3, 0, 1),
  odometer_records: bucket(0),
  reminders: bucket(1),
  notes: bucket(4),
}

describe('buildImportSummary', () => {
  it('lists DEF, hours and insurance when the result carries them', () => {
    const summary = buildImportSummary(
      {
        ...FIVE_SECTIONS,
        def_records: bucket(5),
        hours_records: bucket(6, 2),
        insurance_policies: bucket(1, 0, 1),
      },
      t,
    )
    const lines = summary.split('\n')
    expect(lines.find((l) => l.includes('defList.title'))).toBe(
      'vehicles:defList.title: ✓ vehicles:detail.misc.importedCount=5',
    )
    expect(lines.find((l) => l.includes('hoursList.title'))).toBe(
      'vehicles:hoursList.title: ✓ vehicles:detail.misc.importedCount=6, ○ vehicles:detail.misc.skippedCount=2',
    )
    expect(lines.find((l) => l.includes('insuranceList.title'))).toBe(
      'vehicles:insuranceList.title: ✓ vehicles:detail.misc.importedCount=1, ✗ vehicles:detail.misc.errorCount=1',
    )
  })

  it('leaves the three out when the result has no bucket for them', () => {
    const summary = buildImportSummary(FIVE_SECTIONS, t)
    expect(summary).not.toContain('defList.title')
    expect(summary).not.toContain('hoursList.title')
    expect(summary).not.toContain('insuranceList.title')
  })

  it('renders the five existing sections in English', async () => {
    expect(buildImportSummary(FIVE_SECTIONS, await english())).toBe(
      'Import completed:\n' +
        '\nService Records: ✓ 2 imported, ○ 1 skipped' +
        '\nFuel Records: ✓ 3 imported, ✗ 1 error(s)' +
        '\nOdometer Records: ✓ 0 imported' +
        '\nReminders: ✓ 1 imported' +
        '\nNotes: ✓ 4 imported',
    )
  })

  it('lists every section in the order the backend imports them', async () => {
    const summary = buildImportSummary(
      {
        ...FIVE_SECTIONS,
        def_records: bucket(5),
        hours_records: bucket(6, 2),
        insurance_policies: bucket(1, 0, 1),
      },
      await english(),
    )
    expect(summary).toBe(
      'Import completed:\n' +
        '\nService Records: ✓ 2 imported, ○ 1 skipped' +
        '\nFuel Records: ✓ 3 imported, ✗ 1 error(s)' +
        '\nDEF Records: ✓ 5 imported' +
        '\nOdometer Records: ✓ 0 imported' +
        '\nEngine Hours Readings: ✓ 6 imported, ○ 2 skipped' +
        '\nReminders: ✓ 1 imported' +
        '\nNotes: ✓ 4 imported' +
        '\nInsurance Policies: ✓ 1 imported, ✗ 1 error(s)',
    )
  })
})

describe('buildImportSummary: the errors and warnings behind the counts (J2, N-3)', () => {
  const SEVEN_ERRORS = ['e1', 'e2', 'e3', 'e4', 'e5', 'e6', 'e7']

  it('lists the first five errors, how many more there are, then the warnings', () => {
    const summary = buildImportSummary(
      { ...FIVE_SECTIONS, errors: SEVEN_ERRORS, warnings: ['w1'] },
      t,
    )
    // main: the counts only, so neither list is in the toast
    expect(summary.endsWith(
      '\n\nvehicles:detail.misc.importErrorsHeading' +
        '\ne1\ne2\ne3\ne4\ne5' +
        '\nvehicles:detail.misc.importMoreCount=2' +
        '\n\nvehicles:detail.misc.importWarningsHeading' +
        '\nw1',
    )).toBe(true)
  })

  it('renders the lists and the new sections in English', async () => {
    expect(
      buildImportSummary(
        {
          service_records: bucket(1),
          financing_records: bucket(2),
          tax_records: bucket(1),
          toll_tags: bucket(1),
          toll_transactions: bucket(3, 1),
          warranties: bucket(1),
          spot_rentals: bucket(0, 0, 1),
          errors: SEVEN_ERRORS,
          warnings: ['Toll transaction 0: its toll tag was not imported, saved without one'],
        },
        await english(),
      ),
    ).toBe(
      'Import completed:\n' +
        '\nService Records: ✓ 1 imported' +
        '\nFinancing: ✓ 2 imported' +
        '\nTax & Registration Records: ✓ 1 imported' +
        '\nToll Tags: ✓ 1 imported' +
        '\nToll Transactions: ✓ 3 imported, ○ 1 skipped' +
        '\nWarranties: ✓ 1 imported' +
        '\nSpot Rentals: ✓ 0 imported, ✗ 1 error(s)' +
        '\n\nErrors:\ne1\ne2\ne3\ne4\ne5\n+2 more' +
        '\n\nWarnings:\nToll transaction 0: its toll tag was not imported, saved without one',
    )
  })
})

describe('importSummary: the section table and the CSV toast lists', () => {
  // t(label) takes a variable, so the i18n usage gate can't see these keys.
  // This walks the table instead: a row whose key isn't in the bundle fails here.
  it('every section label resolves to its English title', async () => {
    const en = await english()
    for (const [, label] of SECTIONS) {
      const path = label.replace(/^vehicles:/, '').split('.')
      const value = path.reduce<unknown>((node, part) => (node as Record<string, unknown> | undefined)?.[part], vehiclesEn)
      expect(typeof value, label).toBe('string')
      expect(en(label)).toBe(value)
    }
  })

  it('a comma-joined list keeps the first five, then says how many more', async () => {
    const seven = ['w1', 'w2', 'w3', 'w4', 'w5', 'w6', 'w7']
    expect(listMessages(seven, await english(), ', ')).toBe('w1, w2, w3, w4, w5, +2 more')
    expect(listMessages(seven.slice(0, 5), await english(), ', ')).toBe('w1, w2, w3, w4, w5')
  })
})

describe('importSummary: the batch 3b sections (S9, B3-10)', () => {
  it('renders the nine new buckets in English, in import order', async () => {
    expect(
      buildImportSummary(
        {
          supplies: bucket(2),
          service_records: bucket(1),
          maintenance_rules: bucket(3),
          recalls: bucket(1, 1),
          dtcs: bucket(2),
          tire_sets: bucket(1),
          tires: bucket(4),
          brake_axles: bucket(0, 2),
          brake_jobs: bucket(0, 1),
          brake_measurements: bucket(0, 0, 3),
        },
        await english(),
      ),
    ).toBe(
      'Import completed:\n' +
        '\nSupplies: ✓ 2 imported' +
        '\nService Records: ✓ 1 imported' +
        '\nMaintenance Rules: ✓ 3 imported' +
        '\nSafety Recalls: ✓ 1 imported, ○ 1 skipped' +
        '\nDiagnostic Trouble Codes: ✓ 2 imported' +
        '\nTire Sets: ✓ 1 imported' +
        '\nTires: ✓ 4 imported' +
        '\nBrake Axles: ✓ 0 imported, ○ 2 skipped' +
        '\nBrake Jobs: ✓ 0 imported, ○ 1 skipped' +
        '\nBrake Measurements: ✓ 0 imported, ✗ 3 error(s)',
    )
  })

  it('pins the SECTIONS order, which matches the backend import order by hand', () => {
    // main: the fourteen 3a buckets only. Nothing reads vehicle_json.py here,
    // so a backend reorder has to land in this list too.
    expect(SECTIONS.map(([key]) => key)).toEqual([
      'supplies',
      'service_records',
      'fuel_records',
      'def_records',
      'odometer_records',
      'hours_records',
      'reminders',
      'notes',
      'insurance_policies',
      'financing_records',
      'tax_records',
      'toll_tags',
      'toll_transactions',
      'warranties',
      'spot_rentals',
      'maintenance_rules',
      'recalls',
      'dtcs',
      'tire_sets',
      'tires',
      'brake_axles',
      'brake_jobs',
      'brake_measurements',
    ])
  })

  it('hasRowErrors reads the errors list, so a bucket it has no row for still counts', () => {
    // main: false, since no SECTIONS bucket carries an error_count
    expect(hasRowErrors({ errors: ['Recall 0: component must be at most 200 characters'] })).toBe(true)
  })

  it('hasRowErrors is false with an empty or missing errors list, warnings or not', () => {
    // main: true, from the bucket's error_count alone
    expect(hasRowErrors({ fuel_records: bucket(0, 0, 1), errors: [] })).toBe(false)
    expect(hasRowErrors({ warnings: ['Tires: this vehicle already has tires, so the file\'s tires weren\'t imported'] })).toBe(false)
    expect(hasRowErrors({})).toBe(false)
  })
})

describe('importResultToast: the CSV import toast the odometer, hours and fuel lists share', () => {
  // The lists bind t to 'vehicles', so their keys aren't namespace-qualified.
  const vehiclesT = async (): Promise<TFunction> => {
    const instance = i18next.createInstance()
    await instance.init({
      lng: 'en',
      ns: ['common', 'vehicles'],
      defaultNS: 'vehicles',
      resources: { en: { common: {}, vehicles: vehiclesEn } },
      interpolation: { escapeValue: false },
    })
    return instance.t
  }

  const messy: CsvImportResult = {
    success_count: 3,
    skipped_count: 1,
    error_count: 1,
    errors: ['Row 9: bad date'],
    warnings: ['w1', 'w2', 'w3', 'w4', 'w5', 'w6', 'w7'],
  }
  const clean: CsvImportResult = { success_count: 2, skipped_count: 0, error_count: 0, errors: [], warnings: [] }

  it.each([
    ['odometer', ODOMETER_IMPORT_KEYS],
    ['hours', HOURS_IMPORT_KEYS],
  ])('%s: counts per clause, then errors and warnings, in the English it always read', async (_list, keys) => {
    const en = await vehiclesT()
    // The same text the odometer list built by hand before the punctuation moved into the bundle.
    expect(importResultToast(messy, en, importCountSummary(messy, en, keys), keys)).toEqual({
      message:
        'Import completed: 3 record(s) imported, 1 duplicate(s) skipped, 1 error(s)' +
        ' - Errors: Row 9: bad date' +
        ' - Warnings: w1, w2, w3, w4, w5, +2 more',
      isError: true,
      duration: IMPORT_LIST_TOAST_MS,
    })
  })

  it.each([
    ['odometer', ODOMETER_IMPORT_KEYS],
    ['hours', HOURS_IMPORT_KEYS],
  ])('%s: a clean import is just the count line, a success, at the default duration', async (_list, keys) => {
    const en = await vehiclesT()
    expect(importResultToast(clean, en, importCountSummary(clean, en, keys), keys)).toEqual({
      message: 'Import completed: 2 record(s) imported',
      isError: false,
      duration: undefined,
    })
  })

  it('joins the count clauses with the bundle\'s separator, not a comma in code', () => {
    // A language that doesn't use a comma there gets its own.
    const slashT = ((key: string, options?: { count?: number; summary?: string }): string => {
      if (key === 'vehicles:detail.misc.importClauseSeparator') return ' / '
      return options?.summary ?? `${key}=${options?.count}`
    }) as unknown as TFunction
    expect(importCountSummary(messy, slashT, HOURS_IMPORT_KEYS)).toBe(
      'hoursList.importImported=3 / hoursList.importSkipped=1 / hoursList.importErrored=1',
    )
  })

  it('joins the listed errors and warnings with the bundle\'s separator too', () => {
    const slashT = ((key: string, options?: { message?: string; errors?: string; warnings?: string; count?: number }): string => {
      if (key === 'vehicles:detail.misc.importClauseSeparator') return ' / '
      if (options?.errors !== undefined) return `${options.message} E[${options.errors}]`
      if (options?.warnings !== undefined) return `${options.message} W[${options.warnings}]`
      return `${key}=${options?.count}`
    }) as unknown as TFunction
    const result: CsvImportResult = { success_count: 1, skipped_count: 0, error_count: 2, errors: ['e1', 'e2'], warnings: ['w1', 'w2'] }
    expect(importResultToast(result, slashT, 'S', HOURS_IMPORT_KEYS).message).toBe('S E[e1 / e2] W[w1 / w2]')
  })

  it('fuel: hangs the lists off its own count line', async () => {
    const en = await vehiclesT()
    const summary = en('fuelList.importCompleted', { success: 3, skipped: 1, errors: 1 })
    expect(importResultToast(messy, en, summary, FUEL_IMPORT_KEYS).message).toBe(
      'Import completed: 3 imported, 1 skipped, 1 errors' +
        ' - Errors: Row 9: bad date' +
        ' - Warnings: w1, w2, w3, w4, w5, +2 more',
    )
  })

  it('warnings alone stay a success, but stay up longer', async () => {
    const en = await vehiclesT()
    const result: CsvImportResult = { ...clean, warnings: ['Row 2: kept as text'] }
    expect(importResultToast(result, en, 'summary', ODOMETER_IMPORT_KEYS)).toEqual({
      message: 'summary - Warnings: Row 2: kept as text',
      isError: false,
      duration: IMPORT_LIST_TOAST_MS,
    })
  })

  it('an error count with no error rows is still a success toast', async () => {
    // The lists go by the errors list, like importToastDuration does.
    const en = await vehiclesT()
    const result: CsvImportResult = { ...clean, error_count: 1 }
    expect(importResultToast(result, en, 'summary', HOURS_IMPORT_KEYS).isError).toBe(false)
  })

  it('every key in the three tables resolves in English', async () => {
    const en = await vehiclesT()
    for (const keys of [ODOMETER_IMPORT_KEYS, HOURS_IMPORT_KEYS, FUEL_IMPORT_KEYS]) {
      for (const key of Object.values(keys)) {
        expect(en(key), key).not.toBe(key)
      }
    }
  })
})
