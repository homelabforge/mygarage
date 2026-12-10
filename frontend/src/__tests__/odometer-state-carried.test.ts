import { describe, it, expect } from 'vitest'
import { readFileSync, readdirSync, statSync } from 'node:fs'
import { resolve, join, relative } from 'node:path'

// A MountEventFields odometer lives in its form's state, and a refresh can hide
// its box (the vehicle stops tracking distance) while the text stays. A Number
// format switch then has to move that text, or typed 1.250 comes back as 1250
// (#332 review R2-H1). useCarriedOdometer does that; a plain useState doesn't.
// A form holding the odometer inside a bigger state object carries it with its
// own useMarkCarry, which this can't see.

const SRC = resolve(__dirname, '..')
const HOOK = 'hooks/useMarkCarry.ts'
const PLAIN = /useState\s*<\s*OdometerFieldValue\s*>|useState\s*\(\s*EMPTY_ODOMETER\s*\)/

function walk(dir: string, out: string[] = []): string[] {
  for (const entry of readdirSync(dir)) {
    if (entry === '__tests__' || entry === 'node_modules') continue
    const full = join(dir, entry)
    if (statSync(full).isDirectory()) walk(full, out)
    else if (/\.tsx?$/.test(full) && !/\.test\.tsx?$/.test(full)) out.push(full)
  }
  return out
}

describe('odometer state is carried on a Number format switch', () => {
  it('spots a plain one', () => {
    expect(PLAIN.test('const [o, setO] = useState<OdometerFieldValue>(EMPTY_ODOMETER)')).toBe(true)
    expect(PLAIN.test('const [o, setO] = useState(EMPTY_ODOMETER)')).toBe(true)
    expect(PLAIN.test('const [o, setO] = useCarriedOdometer()')).toBe(false)
  })

  it('no form keeps an odometer in a plain useState', () => {
    const found = walk(SRC)
      .map((file) => relative(SRC, file))
      .filter((rel) => rel !== HOOK)
      .flatMap((rel) =>
        readFileSync(join(SRC, rel), 'utf8')
          .split('\n')
          .flatMap((line, i) => (PLAIN.test(line) ? [`${rel}:${i + 1}`] : []))
      )
    expect(found).toEqual([])
  })
})
