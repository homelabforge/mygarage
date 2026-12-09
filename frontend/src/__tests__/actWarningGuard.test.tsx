import { describe, it, expect, vi } from 'vitest'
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
    const RAW =
      /spyOn\(\s*(?:\w+\.)?console\s*,\s*['"`]error['"`]|defineProperty\(\s*(?:\w+\.)?console\b|console\.error\s*=(?!=)|stubGlobal\(\s*['"`]console['"`]/
    const exempt = new Set(['__tests__/actWarningGuard.ts', '__tests__/actWarningGuard.test.tsx'])
    const offenders: string[] = []
    for (const file of sourceFiles(SRC)) {
      const rel = relative(SRC, file)
      if (exempt.has(rel)) continue
      readFileSync(file, 'utf8')
        .split('\n')
        .forEach((line, i) => {
          if (RAW.test(line)) offenders.push(`${rel}:${i + 1}`)
        })
    }
    expect(offenders).toEqual([])
  })
})
