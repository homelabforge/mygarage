import { expect, vi, type MockInstance } from 'vitest'
import { relative, resolve, sep } from 'node:path'

// Fails a test on any React act() warning. setup.ts installs it and runs the
// checks; a warning printed while a test runs fails that test, and one printed
// with no test running fails the file.

const SRC = resolve(__dirname, '..')

// Files that still print act() warnings, relative to src/. Each cleanup task
// takes its files off; nothing new goes on.
export const ACT_WARNING_ALLOWLIST: ReadonlySet<string> = new Set([
  'components/__tests__/DocumentUpload.test.tsx',
  'components/__tests__/FuelRecordList.test.tsx',
  'components/__tests__/LineItemEditor.combobox.test.tsx',
  'components/__tests__/PhotoUpload.test.tsx',
  'components/__tests__/RecallList.linkedVisit.test.tsx',
  'components/__tests__/RecallList.test.tsx',
  'components/__tests__/ReminderForm.test.tsx',
  'components/__tests__/ServiceVisitForm.lineItemValidation.test.tsx',
  'components/__tests__/ServiceVisitForm.supplies.test.tsx',
  'components/__tests__/ServiceVisitForm.typedNumbers.test.tsx',
  'components/__tests__/ServiceVisitList.recallWarranty.test.tsx',
  'components/__tests__/ServiceVisitList.test.tsx',
  'components/__tests__/TaxRecordForm.country.test.tsx',
  // Races: Drawer's rAF update sometimes lands inside the test's setTimeout(0).
  'components/__tests__/TollTagForm.test.tsx',
  'components/__tests__/VehicleStatisticsCard.test.tsx',
  'components/__tests__/VehicleWizard.test.tsx',
  'components/__tests__/VendorSearch.test.tsx',
  'components/__tests__/VINInput.test.tsx',
  'components/brakes/__tests__/BrakeList.test.tsx',
  'components/livelink/settings/__tests__/DeviceRow.test.tsx',
  'components/livelink/settings/__tests__/LiveLinkSettingsNames.test.tsx',
  'components/modals/__tests__/KeyMgmtModals.test.tsx',
  'components/notifications/__tests__/TelegramConfig.test.tsx',
  'components/tabs/__tests__/LiveLinkLiveTab.test.tsx',
  'components/tabs/__tests__/LiveLinkSessionsTab.test.tsx',
  'components/tabs/__tests__/SettingsSystemTab.test.tsx',
  'components/vehicle-detail/__tests__/TrailerTowPanel.test.tsx',
  'components/vehicle-detail/__tests__/VehicleOverviewTab.test.tsx',
  'hooks/__tests__/useUnitPreference.precedence.test.tsx',
  // Races: TireAnalyticsSection's load can land after the test's last wait. Only seen under full-suite load.
  'pages/__tests__/Analytics.consumptionUnits.test.tsx',
  'pages/__tests__/Dashboard.defaultSort.test.tsx',
  'pages/__tests__/Dashboard.test.tsx',
  'pages/__tests__/Login.test.tsx',
  'pages/__tests__/POIFinder.providers.test.tsx',
  'pages/__tests__/POIFinder.radius.test.tsx',
  'pages/__tests__/Settings.secretsBanner.test.tsx',
])

// The five act() warnings in React 19.3 and React DOM, by their format strings.
// "not wrapped in act(" covers both the state-update and suspended-resource ones.
const ACT_WARNING =
  /not wrapped in act\(|not configured to support act\(|overlapping act\(\) calls|suspended inside an `act` scope|You called act\(async \(\) => \.\.\.\) without await/

type Owner = 'test' | 'file'

interface Source {
  testPath?: string
  testName?: string
}

// Each ledger keeps who its first warning belongs to; that's all an error names.
interface Ledger extends Source {
  warnings: string[]
}

const ledgers: Record<Owner, Ledger> = { test: { warnings: [] }, file: { warnings: [] } }
let runningTest: Source | null = null
let guard: ((...args: unknown[]) => void) | null = null

export function isActWarning(args: unknown[]): boolean {
  return typeof args[0] === 'string' && ACT_WARNING.test(args[0])
}

// React passes the component name as a %s argument. One line is plenty for an error message.
function describeWarning(args: unknown[]): string {
  let next = 1
  const text = String(args[0]).replace(/%s/g, () => String(args[next++]))
  return text.split('\n')[0]
}

function addTo(owner: Owner, warnings: string[], { testPath, testName }: Source): void {
  const ledger = ledgers[owner]
  if (ledger.warnings.length === 0) Object.assign(ledger, { testPath, testName })
  ledger.warnings.push(...warnings)
}

/** Files an act() warning under the running test, or under the file when no test is running. */
export function recordIfActWarning(args: unknown[]): void {
  if (!isActWarning(args)) return
  const text = describeWarning(args)
  if (runningTest) {
    addTo('test', [text], runningTest)
  } else {
    addTo('file', [text], { testPath: expect.getState().testPath })
  }
}

/** Returns the owner's act() warnings and clears them. */
export function takeActWarnings(owner: Owner): string[] {
  return ledgers[owner].warnings.splice(0)
}

// Anything still on the test ledger belongs to a test that's over. A test
// file's afterEach that throws skips setup's check, so it lands here.
function fileLeftovers(): void {
  const { testPath, testName } = ledgers.test
  const leftovers = takeActWarnings('test')
  if (leftovers.length > 0) addTo('file', leftovers, { testPath, testName })
}

/** setup.ts's beforeEach: warnings from here until the check belong to this test. */
export function beginActWarningTest(): void {
  fileLeftovers()
  const { testPath, currentTestName } = expect.getState()
  runningTest = { testPath, testName: currentTestName }
}

/** setup.ts's afterEach, once the check ran (or threw). */
export function endActWarningTest(): void {
  runningTest = null
}

export function isAllowlisted(testPath: string): boolean {
  return ACT_WARNING_ALLOWLIST.has(relative(SRC, testPath).split(sep).join('/'))
}

function fail(warnings: string[], owner: string): never {
  const count = `${warnings.length} act() warning${warnings.length === 1 ? '' : 's'}`
  throw new Error(`${count} ${owner}. First: ${warnings[0]}`)
}

export function checkTestActWarnings(): void {
  const { testPath, testName } = ledgers.test
  const warnings = takeActWarnings('test')
  if (warnings.length === 0 || (testPath && isAllowlisted(testPath))) return
  fail(warnings, `in "${testName}"`)
}

// Also picks up a test's leftovers, for when the last test's afterEach threw.
export function checkFileActWarnings(): void {
  fileLeftovers()
  runningTest = null
  const { testPath = expect.getState().testPath, testName } = ledgers.file
  const warnings = takeActWarnings('file')
  if (warnings.length === 0 || (testPath && isAllowlisted(testPath))) return
  const file = testPath ? relative(SRC, testPath) : 'this file'
  fail(warnings, testName ? `left over from "${testName}", whose afterEach never checked` : `with no test running in ${file}`)
}

/**
 * Wraps console.error once. Plain assignment, not a vitest spy, so
 * vi.restoreAllMocks() puts spies back onto the wrapper instead of removing it.
 */
export function installActWarningGuard(): void {
  if (guard) return
  const print = console.error
  guard = (...args: unknown[]): void => {
    recordIfActWarning(args)
    print.apply(console, args)
  }
  console.error = guard
}

export function isActWarningGuardInstalled(): boolean {
  return guard !== null && console.error === guard
}

/**
 * The only way to quiet console.error in a test. It still hands act() warnings
 * to the guard, so a test can't hide one by silencing and restoring.
 */
export function silenceConsoleError(): MockInstance<typeof console.error> {
  return vi.spyOn(console, 'error').mockImplementation((...args: unknown[]) => {
    recordIfActWarning(args)
  })
}

export function assertActEnvironment(): void {
  const flag = (globalThis as { IS_REACT_ACT_ENVIRONMENT?: unknown }).IS_REACT_ACT_ENVIRONMENT
  if (flag !== true) {
    throw new Error(
      `IS_REACT_ACT_ENVIRONMENT is ${String(flag)}, so React prints no act() warnings and the guard would pass blind. RTL turns it on in a beforeAll; something turned it off.`,
    )
  }
}
