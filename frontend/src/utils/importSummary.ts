import type { TFunction } from 'i18next'

/** Per-record-type tallies returned by the JSON import endpoint. */
export type ImportSectionResult = {
  success_count: number
  skipped_count: number
  error_count: number
}

/**
 * The section buckets the JSON import returns, in the order it imports them.
 * vehicle_json.py's _JSON_RESULT_BUCKETS lists them in that order too; keep the two in step by hand.
 */
export const SECTIONS = [
  ['supplies', 'vehicles:detail.misc.supplies'],
  ['service_records', 'vehicles:detail.misc.importServiceRecords'],
  ['fuel_records', 'vehicles:detail.misc.importFuelRecords'],
  ['def_records', 'vehicles:defList.title'],
  ['odometer_records', 'vehicles:detail.misc.importOdometerRecords'],
  ['hours_records', 'vehicles:hoursList.title'],
  ['reminders', 'vehicles:reminderList.title'],
  ['notes', 'vehicles:noteList.title'],
  ['insurance_policies', 'vehicles:insuranceList.title'],
  ['financing_records', 'vehicles:financingList.title'],
  ['tax_records', 'vehicles:taxList.title'],
  ['toll_tags', 'vehicles:tollTagList.title'],
  ['toll_transactions', 'vehicles:tollList.title'],
  ['warranties', 'vehicles:warrantyList.title'],
  ['spot_rentals', 'vehicles:spotRentalList.title'],
  ['maintenance_rules', 'vehicles:detail.misc.importMaintenanceRules'],
  ['recalls', 'vehicles:recallList.title'],
  ['dtcs', 'vehicles:detail.misc.importDtcs'],
  ['tire_sets', 'vehicles:tireList.setsTitle'],
  ['tires', 'vehicles:tireList.title'],
  ['brake_axles', 'vehicles:detail.misc.importBrakeAxles'],
  ['brake_jobs', 'vehicles:detail.misc.importBrakeJobs'],
  ['brake_measurements', 'vehicles:detail.misc.importBrakeMeasurements'],
] as const

type SectionKey = (typeof SECTIONS)[number][0]

/** The JSON import response: a bucket per section, then the rows' messages. */
export type ImportJsonResult = Partial<Record<SectionKey, ImportSectionResult>> & {
  errors?: string[]
  warnings?: string[]
}

/** How many of each list the toast shows before it says how many more. */
const LISTED = 5

/** How long an import toast stays up when it lists errors or warnings. */
export const IMPORT_LIST_TOAST_MS = 10_000

/** An import toast's duration: longer while it lists errors or warnings, else sonner's default. */
export function importToastDuration(errors?: readonly string[], warnings?: readonly string[]): number | undefined {
  return (errors?.length ?? 0) > 0 || (warnings?.length ?? 0) > 0 ? IMPORT_LIST_TOAST_MS : undefined
}

/**
 * Whether the JSON import refused a row. Reads the errors list, as
 * importToastDuration does, so a bucket this table doesn't list still counts.
 */
export function hasRowErrors(result: ImportJsonResult): boolean {
  return (result.errors?.length ?? 0) > 0
}

/**
 * Up to LISTED messages, then how many more there are. One a line by default;
 * the CSV toasts pass ', ' since their text is one sentence.
 */
export function listMessages(messages: readonly string[], t: TFunction, separator = '\n'): string {
  const shown = messages.slice(0, LISTED).join(separator)
  const rest = messages.length - LISTED
  return rest > 0 ? `${shown}${separator}${t('vehicles:detail.misc.importMoreCount', { count: rest })}` : shown
}

/** What a list's own CSV import endpoint answers (odometer, hours, fuel, tires). */
export type CsvImportResult = {
  success_count: number
  skipped_count: number
  error_count: number
  errors?: string[]
  warnings?: string[]
}

/**
 * The count-line keys for a list that keeps one key per clause, so translators
 * can inflect each count. Keys sit in `vehicles`, the namespace the lists bind t to.
 */
export type CsvImportCountKeys = {
  completed: string
  imported: string
  skipped: string
  errored: string
}

/** The keys that hang the errors and the warnings off the count line. */
export type CsvImportListKeys = {
  /** `{{message}}` plus `{{errors}}` */
  errors: string
  /** `{{message}}` plus `{{warnings}}` */
  warnings: string
}

export const ODOMETER_IMPORT_KEYS: CsvImportCountKeys & CsvImportListKeys = {
  completed: 'odometerRecordList.importCompleted',
  imported: 'odometerRecordList.importImported',
  skipped: 'odometerRecordList.importSkipped',
  errored: 'odometerRecordList.importErrored',
  errors: 'odometerRecordList.importErrors',
  warnings: 'odometerRecordList.importWarnings',
}

export const HOURS_IMPORT_KEYS: CsvImportCountKeys & CsvImportListKeys = {
  completed: 'hoursList.importCompleted',
  imported: 'hoursList.importImported',
  skipped: 'hoursList.importSkipped',
  errored: 'hoursList.importErrored',
  errors: 'hoursList.importErrors',
  warnings: 'hoursList.importWarnings',
}

export const TIRE_IMPORT_KEYS: CsvImportCountKeys & CsvImportListKeys = {
  completed: 'tireList.importCompleted',
  imported: 'tireList.importImported',
  skipped: 'tireList.importSkipped',
  errored: 'tireList.importErrored',
  errors: 'tireList.importErrors',
  warnings: 'tireList.importWarnings',
}

// Fuel's count line is one key with all three counts, so it builds its own.
export const FUEL_IMPORT_KEYS: CsvImportListKeys = {
  errors: 'fuelList.importErrors',
  warnings: 'fuelList.importWarnings',
}

/** A CSV import toast: its text, whether it's the error kind, and how long it stays up. */
export type CsvImportToast = {
  message: string
  isError: boolean
  duration: number | undefined
}

/**
 * "Import completed: 3 imported, 1 skipped": skipped and errored only when there
 * are some. The comma between clauses is the bundle's, so a language can swap it.
 */
export function importCountSummary(result: CsvImportResult, t: TFunction, keys: CsvImportCountKeys): string {
  const parts = [t(keys.imported, { count: result.success_count })]
  if (result.skipped_count > 0) parts.push(t(keys.skipped, { count: result.skipped_count }))
  if (result.error_count > 0) parts.push(t(keys.errored, { count: result.error_count }))
  // Qualified: the lists bind t to vehicles, but this mustn't depend on it.
  return t(keys.completed, { summary: parts.join(t('vehicles:detail.misc.importClauseSeparator')) })
}

/**
 * The toast for a list's CSV import: the count line, then up to five errors
 * and five warnings, errors first. Backend strings go in as-is, never through t().
 */
export function importResultToast(
  result: CsvImportResult,
  t: TFunction,
  summary: string,
  keys: CsvImportListKeys,
): CsvImportToast {
  const errors = result.errors ?? []
  const warnings = result.warnings ?? []
  // The same separator the count line uses, since the toast reads as one sentence.
  const separator = t('vehicles:detail.misc.importClauseSeparator')
  let message = summary
  if (errors.length > 0) message = t(keys.errors, { message, errors: listMessages(errors, t, separator) })
  if (warnings.length > 0) message = t(keys.warnings, { message, warnings: listMessages(warnings, t, separator) })
  return { message, isError: errors.length > 0, duration: importToastDuration(errors, warnings) }
}

/**
 * The toast text for a vehicle JSON import: a heading, one line per section
 * the response carries, then the first errors and warnings (N-3, J2).
 * It's built from \n lines, so the caller has to render it pre-line.
 */
export function buildImportSummary(result: ImportJsonResult, t: TFunction): string {
  // Qualified keys: this runs outside a component, so there's no bound namespace.
  let message = `${t('vehicles:detail.misc.importSummaryHeading')}\n`
  for (const [key, label] of SECTIONS) {
    const section = result[key]
    if (!section) continue
    message += `\n${t(label)}: ✓ ${t('vehicles:detail.misc.importedCount', { count: section.success_count })}`
    if (section.skipped_count > 0) {
      message += `, ○ ${t('vehicles:detail.misc.skippedCount', { count: section.skipped_count })}`
    }
    if (section.error_count > 0) {
      message += `, ✗ ${t('vehicles:detail.misc.errorCount', { count: section.error_count })}`
    }
  }
  // Backend strings go in verbatim, never through t().
  const lists: Array<[string, string[] | undefined]> = [
    [t('vehicles:detail.misc.importErrorsHeading'), result.errors],
    [t('vehicles:detail.misc.importWarningsHeading'), result.warnings],
  ]
  for (const [heading, messages] of lists) {
    if (messages && messages.length > 0) message += `\n\n${heading}\n${listMessages(messages, t)}`
  }
  return message
}
