import { expect, vi, type MockInstance } from 'vitest'
import { relative, resolve, sep } from 'node:path'

// Fails a test on any React act() warning. setup.ts installs it and runs the
// checks; a warning printed while a test runs fails that test, and one printed
// with no test running fails the file.

const SRC = resolve(__dirname, '..')

// Files that still print act() warnings, relative to src/. Each cleanup task
// takes its files off; nothing new goes on.
export const ACT_WARNING_ALLOWLIST: ReadonlySet<string> = new Set([
  'components/notifications/__tests__/TelegramConfig.test.tsx',
  'components/tabs/__tests__/SettingsSystemTab.test.tsx',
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

// Each ledger keeps everyone its warnings belong to, so an error can name them all.
// The test ledger only ever has the running test; the file ledger can collect several.
interface Ledger {
  warnings: string[]
  owners: Source[]
}

const ledgers: Record<Owner, Ledger> = { test: { warnings: [], owners: [] }, file: { warnings: [], owners: [] } }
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

function addTo(owner: Owner, warnings: string[], source: Source): void {
  const ledger = ledgers[owner]
  const known = ledger.owners.some((o) => o.testPath === source.testPath && o.testName === source.testName)
  if (!known) ledger.owners.push(source)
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

/** Returns the owner's act() warnings and who they belong to, and clears both. */
export function takeActWarnings(owner: Owner): { warnings: string[]; owners: Source[] } {
  const ledger = ledgers[owner]
  return { warnings: ledger.warnings.splice(0), owners: ledger.owners.splice(0) }
}

// Anything still on the test ledger belongs to a test that's over. A test
// file's afterEach that throws skips setup's check, so it lands here.
function fileLeftovers(): void {
  const { warnings, owners } = takeActWarnings('test')
  if (warnings.length > 0) addTo('file', warnings, owners[0])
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
  const { warnings, owners } = takeActWarnings('test')
  const { testPath, testName } = owners[0] ?? {}
  if (warnings.length === 0 || (testPath && isAllowlisted(testPath))) return
  fail(warnings, `in "${testName}"`)
}

// Also picks up a test's leftovers, for when the last test's afterEach threw.
export function checkFileActWarnings(): void {
  fileLeftovers()
  runningTest = null
  const { warnings, owners } = takeActWarnings('file')
  const testPath = owners[0]?.testPath ?? expect.getState().testPath
  if (warnings.length === 0 || (testPath && isAllowlisted(testPath))) return
  const file = testPath ? relative(SRC, testPath) : 'this file'
  const leftFrom = owners.filter((o) => o.testName).map((o) => `"${o.testName}"`)
  const where: string[] = []
  if (owners.some((o) => !o.testName)) where.push(`with no test running in ${file}`)
  if (leftFrom.length > 0) where.push(`left over from ${leftFrom.join(' and ')}, whose afterEach never checked`)
  fail(warnings, where.join(' and '))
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
