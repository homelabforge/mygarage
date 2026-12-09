import { afterAll, describe, it, expect, vi } from 'vitest'
import { useEffect, useState, type ReactElement } from 'react'
import { render } from '@testing-library/react'
import { readFileSync, readdirSync, statSync } from 'node:fs'
import { join, relative, resolve } from 'node:path'
import {
  assertActEnvironment,
  beginActWarningTest,
  checkFileActWarnings,
  checkTestActWarnings,
  endActWarningTest,
  isActWarning,
  isActWarningGuardInstalled,
  recordIfActWarning,
  silenceConsoleError,
} from './actWarningGuard'

const SRC = resolve(__dirname, '..')

// Sets state when the test's promise resolves, so the test picks whether
// that update lands inside act or not.
function Late({ until }: { until: Promise<string> }): ReactElement {
  const [text, setText] = useState('waiting')
  useEffect(() => {
    void until.then(setText)
  }, [until])
  return <span>{text}</span>
}

// Lands Late's update outside act, which is exactly one act() warning.
// Callers silence console.error first so nothing prints.
async function updateOutsideAct(): Promise<void> {
  let finish!: (value: string) => void
  const until = new Promise<string>((done) => {
    finish = done
  })
  render(<Late until={until} />)
  finish('done')
  await Promise.resolve()
}

function throws(check: () => void): boolean {
  try {
    check()
    return false
  } catch {
    return true
  }
}

function sourceFiles(dir: string, out: string[] = []): string[] {
  for (const entry of readdirSync(dir)) {
    const full = join(dir, entry)
    if (statSync(full).isDirectory()) sourceFiles(full, out)
    else if (/\.tsx?$/.test(entry)) out.push(full)
  }
  return out
}

const anyOf = (...forms: RegExp[]): RegExp => new RegExp(forms.map((f) => f.source).join('|'), 'g')

// Ways to swap console.error out from under the guard. An alias (const c = console)
// is beyond any regex, so this only catches the plain forms.
const RAW_CONSOLE = anyOf(
  /spyOn\(\s*[^,]*\bconsole\b[^,]*,\s*['"`]error['"`]/,
  /(?:definePropert(?:y|ies)|Reflect\.set)\(\s*[^,]*\bconsole\b[^,]*,/,
  /(?:defineProperty|Reflect\.set)\(\s*[^,]+,\s*['"`]console['"`]/,
  /console\s*(?:\.\s*error|\[\s*['"`]error['"`]\s*\])\s*(?:&&|\|\||\?\?)?=(?!=)/,
  /Object\.assign\(\s*(?:[\w.]+\.)?console\b/,
  /\bconsole\s*(?:&&|\|\||\?\?)?=(?!=)/,
  /\[\s*['"`]console['"`]\s*\]\s*(?:&&|\|\||\?\?)?=(?!=)/,
  /stubGlobal\(\s*['"`]console['"`]/,
  // console as a key in an object literal, as Object.assign or defineProperties take it.
  /(?:[{,]|\n)\s*['"`]?console['"`]?\s*:/,
)

// Ways to turn the act environment off, which leaves React nothing to warn about.
const ACT_ENV_WRITE = anyOf(
  /IS_REACT_ACT_ENVIRONMENT['"`]?\s*\]?\s*(?:&&|\|\||\?\?)?=(?!=)/,
  /stubGlobal\(\s*['"`]IS_REACT_ACT_ENVIRONMENT['"`]/,
  /(?:defineProperty|deleteProperty|Reflect\.set)\(\s*[^,]+,\s*['"`]IS_REACT_ACT_ENVIRONMENT['"`]/,
  /\bdelete\s+[^;\n]*\bIS_REACT_ACT_ENVIRONMENT/,
  // The flag as a key in an object literal, as Object.assign or defineProperties take it.
  /(?:[{,]|\n)\s*['"`]?IS_REACT_ACT_ENVIRONMENT['"`]?\s*:/,
)

// Each match as file:line. It runs over the whole file, so a call split over lines still counts.
function hits(pattern: RegExp, rel: string, text: string): string[] {
  return [...text.matchAll(pattern)].map((m) => `${rel}:${text.slice(0, m.index).split('\n').length}`)
}

// The guard's own check of assertActEnvironment is the one test allowed to flip it.
// Blanked rather than cut, so other hits keep their line numbers. Renamed, it stops
// matching and its writes get flagged, which is the safe way round. The leading
// newline keeps this line itself from matching.
const ACT_ENV_SELF_TEST = "\n  it('refuses to run without the act environment', () => {\n"
function withoutActEnvSelfTest(rel: string, text: string): string {
  const start = rel === '__tests__/actWarningGuard.test.tsx' ? text.indexOf(ACT_ENV_SELF_TEST) : -1
  if (start < 0) return text
  const end = text.indexOf('\n  })\n', start)
  return text.slice(0, start) + text.slice(start, end).replace(/[^\n]/g, ' ') + text.slice(end)
}

describe('isActWarning', () => {
  it('knows every act() warning React prints', () => {
    // The format strings in the installed React 19.3 and React DOM builds.
    const warnings: unknown[][] = [
      ['An update to %s inside a test was not wrapped in act(...).', 'Late'],
      ['A suspended resource finished loading inside a test, but the event was not wrapped in act(...).'],
      ['The current testing environment is not configured to support act(...)'],
      ['You seem to have overlapping act() calls, this is not supported. Be sure to await previous act() calls before making a new one. '],
      ['A component suspended inside an `act` scope, but the `act` call was not awaited.'],
      ['You called act(async () => ...) without await. This could lead to unexpected testing behaviour.'],
    ]
    for (const args of warnings) expect(isActWarning(args), String(args[0])).toBe(true)
  })

  it('leaves other console errors alone', () => {
    expect(isActWarning(['Warning: Each child in a list should have a unique "key" prop.'])).toBe(false)
    expect(isActWarning([new Error('An update to Late inside a test was not wrapped in act(...).')])).toBe(false)
  })
})

// it.fails turns any failure into a pass, the guard's included, so its warnings
// go to the file check. The afterAll here runs as soon as this describe is done
// and takes them, before the next describe's tests start.
describe('an it.fails test', () => {
  afterAll(() => {
    expect(() => checkFileActWarnings()).toThrow(
      /^1 act\(\) warning in it\.fails test ".*fails the file on an act\(\) warning", where a failure counts as a pass\. First: An update to Late /,
    )
    // Once: setup's own file check finds nothing left.
    expect(() => checkFileActWarnings()).not.toThrow()
  })

  it.fails('fails the file on an act() warning', async () => {
    const spy = silenceConsoleError()
    await updateOutsideAct()
    spy.mockRestore()
    throw new Error('the failure this test is meant to have')
  })
})

describe('the act-warning guard', () => {
  it('fails a test whose component updates after it stopped waiting', async () => {
    const spy = silenceConsoleError()
    await updateOutsideAct()

    expect(() => checkTestActWarnings()).toThrow(/^1 act\(\) warning in/)
    spy.mockRestore()
  })

  it('keeps a warning a test silenced and then restored', async () => {
    const spy = silenceConsoleError()
    await updateOutsideAct()
    spy.mockRestore()

    expect(() => checkTestActWarnings()).toThrow(/^1 act\(\) warning in/)
  })

  it('keeps feeding the guard when a test swaps what the silenced console does', async () => {
    const spy = silenceConsoleError()
    const swaps = [
      () => spy.mockImplementation(() => {}),
      () => spy.mockImplementationOnce(() => {}),
      () => vi.mocked(console.error).mockReturnValue(undefined),
    ]
    for (const swap of swaps) {
      swap()
      await updateOutsideAct()
    }
    await spy.withImplementation(() => {}, updateOutsideAct)
    spy.mockRestore()

    expect(() => checkTestActWarnings()).toThrow(/^4 act\(\) warnings in/)
  })

  it('reports a warning once', async () => {
    const spy = silenceConsoleError()
    await updateOutsideAct()

    expect(() => checkTestActWarnings()).toThrow(/^1 act\(\) warning in/)
    expect(() => checkTestActWarnings()).not.toThrow()
    spy.mockRestore()
  })

  // The ones below stand in for setup's hooks, so each ends by handing the
  // owner back (checkFileActWarnings clears it).
  it('fails the file for a warning with no test running', async () => {
    const spy = silenceConsoleError()
    endActWarningTest()
    await updateOutsideAct()
    beginActWarningTest()

    expect(() => checkTestActWarnings()).not.toThrow()
    expect(() => checkFileActWarnings()).toThrow(/^1 act\(\) warning with no test running/)
    expect(() => checkFileActWarnings()).not.toThrow()
    beginActWarningTest()
    spy.mockRestore()
  })

  it('charges a warning its test never checked to the file, not the next test', async () => {
    const spy = silenceConsoleError()
    await updateOutsideAct()
    // Stand-in for the next test's beforeEach, as if this test's afterEach threw.
    beginActWarningTest()

    expect(() => checkTestActWarnings()).not.toThrow()
    expect(() => checkFileActWarnings()).toThrow(/^1 act\(\) warning left over from ".+", whose afterEach never checked/)
    beginActWarningTest()
    spy.mockRestore()
  })

  it("charges the last test's unchecked warning to the file", async () => {
    const spy = silenceConsoleError()
    await updateOutsideAct()

    // No next test comes along to pick it up, so the file check has to.
    expect(() => checkFileActWarnings()).toThrow(/^1 act\(\) warning left over from/)
    beginActWarningTest()
    spy.mockRestore()
  })

  it('names every test that left warnings behind', async () => {
    const spy = silenceConsoleError()
    const thisTest = expect.getState().currentTestName
    try {
      await updateOutsideAct()
      // Stand-in for a second test starting after this one's afterEach threw,
      // and then its own afterEach throwing too.
      expect.setState({ currentTestName: 'the next test' })
      beginActWarningTest()
      await updateOutsideAct()

      expect(() => checkFileActWarnings()).toThrow(
        `2 act() warnings left over from "${thisTest}" and "the next test", whose afterEach never checked. First: `,
      )
    } finally {
      expect.setState({ currentTestName: thisTest })
      beginActWarningTest()
      spy.mockRestore()
    }
  })

  it('names a leftover next to a warning with no test running', async () => {
    const spy = silenceConsoleError()
    endActWarningTest()
    await updateOutsideAct()
    beginActWarningTest()
    await updateOutsideAct()

    expect(() => checkFileActWarnings()).toThrow(
      /^2 act\(\) warnings with no test running in __tests__\/actWarningGuard\.test\.tsx and left over from ".+", whose afterEach never checked\. First: /,
    )
    beginActWarningTest()
    spy.mockRestore()
  })

  it('fails any file, with no exceptions left', () => {
    const { testPath, currentTestName } = expect.getState()
    const warning = ['An update to %s inside a test was not wrapped in act(...).', 'Probe']
    const letThrough: string[] = []
    try {
      // Every test file gets a warning in a test and one with no test running.
      for (const file of sourceFiles(SRC).filter((f) => /\.test\.tsx?$/.test(f))) {
        expect.setState({ testPath: file, currentTestName: 'a test' })
        beginActWarningTest()
        recordIfActWarning(warning)
        if (!throws(checkTestActWarnings)) letThrough.push(`${relative(SRC, file)} (test)`)
        endActWarningTest()
        recordIfActWarning(warning)
        if (!throws(checkFileActWarnings)) letThrough.push(`${relative(SRC, file)} (file)`)
      }
    } finally {
      expect.setState({ testPath, currentTestName })
      beginActWarningTest()
    }

    expect(letThrough).toEqual([])
  })

  it('stays installed after vi.restoreAllMocks()', () => {
    silenceConsoleError()
    vi.restoreAllMocks()

    expect(isActWarningGuardInstalled()).toBe(true)
    expect(vi.isMockFunction(console.error)).toBe(false)
  })

  it('refuses to run without the act environment', () => {
    const env = globalThis as { IS_REACT_ACT_ENVIRONMENT?: unknown }
    const was = env.IS_REACT_ACT_ENVIRONMENT
    expect(() => assertActEnvironment()).not.toThrow()
    // The one place a test flips this. Synchronous on purpose, so nothing
    // renders while React thinks it isn't under test.
    try {
      env.IS_REACT_ACT_ENVIRONMENT = false
      expect(() => assertActEnvironment()).toThrow(/IS_REACT_ACT_ENVIRONMENT/)
    } finally {
      env.IS_REACT_ACT_ENVIRONMENT = was
    }
  })

  it('allows no raw console.error spy', () => {
    // silenceConsoleError() is the only way to quiet console.error: a raw spy
    // swallows act() warnings before the guard sees them.
    const exempt = new Set(['__tests__/actWarningGuard.ts', '__tests__/actWarningGuard.test.tsx'])
    const offenders = sourceFiles(SRC).flatMap((file) => {
      const rel = relative(SRC, file)
      return exempt.has(rel) ? [] : hits(RAW_CONSOLE, rel, readFileSync(file, 'utf8'))
    })
    expect(offenders).toEqual([])
  })

  it('allows no write to the act environment', () => {
    // Flip it off for a moment and an update can land outside act with nothing
    // printed, and setup only checks it before each test.
    const offenders = sourceFiles(SRC).flatMap((file) => {
      const rel = relative(SRC, file)
      return hits(ACT_ENV_WRITE, rel, withoutActEnvSelfTest(rel, readFileSync(file, 'utf8')))
    })
    expect(offenders).toEqual([])
  })

  it('catches every form those two scans look for', () => {
    // Spelled through ENV so this file's own text has no write for the scan to find.
    const ENV = 'IS_REACT_ACT_ENVIRONMENT'
    const consoleForms = [
      "vi.spyOn(\n  console,\n  'error',\n)",
      "vi.spyOn(globalThis.console, 'error')",
      "console['error'] = vi.fn()",
      'console["error"] = vi.fn()',
      'console.error = vi.fn()',
      "Object.defineProperty(console, 'error', { value: vi.fn() })",
      "Object.defineProperty(globalThis, 'console', { value: quiet })",
      'Object.assign(console, { error: vi.fn() })',
      'globalThis.console = quiet',
      'window.console = quiet',
      "globalThis['console'] = quiet",
      "vi.stubGlobal('console', quiet)",
      'console.error &&= vi.fn()',
      "vi.spyOn(globalThis.console as Console, 'error')",
      'Object.defineProperties(console, { error: { value: vi.fn() } })',
      "Reflect.set(console, 'error', vi.fn())",
      "Reflect.set(globalThis, 'console', quiet)",
      'Object.assign(globalThis, { console: quiet })',
      'Object.assign(window, {\n  ...rest,\n  console: quiet,\n})',
    ]
    const envForms = [
      `globalThis.${ENV} = false`,
      `globalThis['${ENV}'] = false`,
      `vi.stubGlobal('${ENV}', false)`,
      `Object.defineProperty(globalThis, '${ENV}', { value: false })`,
      `Object.assign(globalThis, { ${ENV}: false })`,
      `Object.assign(globalThis, { a: f(1), ${ENV}: false })`,
      `Object.defineProperties(globalThis, { ${ENV}: { value: false } })`,
      `globalThis.${ENV} &&= false`,
      `delete globalThis.${ENV}`,
      `delete (globalThis as { ${ENV}?: boolean }).${ENV}`,
      `Reflect.deleteProperty(globalThis, '${ENV}')`,
      `Reflect.set(globalThis, '${ENV}', false)`,
    ]
    const missed = [
      ...consoleForms.filter((form) => hits(RAW_CONSOLE, 'form', form).length === 0),
      ...envForms.filter((form) => hits(ACT_ENV_WRITE, 'form', form).length === 0),
    ]
    expect(missed).toEqual([])
    // Reading or comparing them is fine.
    expect(hits(RAW_CONSOLE, 'form', 'if (console.error !== guard) print(console.error)')).toEqual([])
    expect(hits(ACT_ENV_WRITE, 'form', `if (globalThis.${ENV} === true) run()`)).toEqual([])
    expect(hits(RAW_CONSOLE, 'form', 'const out = quiet ? console : fallback')).toEqual([])
    expect(hits(ACT_ENV_WRITE, 'form', `const flag = (globalThis as { ${ENV}?: unknown }).${ENV}`)).toEqual([])
  })
})
