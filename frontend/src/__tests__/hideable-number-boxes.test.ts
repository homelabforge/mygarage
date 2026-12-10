import { describe, it, expect } from 'vitest'
import { readFileSync, readdirSync, statSync } from 'node:fs'
import { resolve, join, relative } from 'node:path'

// A number box whose text lives in its form's state can be hidden (a toggle, a
// refresh where the vehicle stops tracking distance) while the text stays. A
// Number format switch then has to move that text, or typed 1.250 comes back
// reading 1250 (#332 F-4, R2-H1, R3-H1). This lists every controlled box under
// a condition in its own file, and each one needs a call below. A new one fails
// here until somebody decides. Boxes in a child component that its parent hides
// (MountEventFields' odometer and hours) are checked by host instead.

const SRC = resolve(__dirname, '..')
const BOX = /<(NumberInput|CurrencyInput|TreadField)\b/
const CONDITION = /&&|\?\s*\(|\? <|\) : /

// file|value expression -> the state that holds its text and is carried on a
// switch, or why it doesn't need to be. A `carried` state is checked below: the
// file declares it with a carrying hook, or a useMarkCarry call sets it.
type Decision = { carried: string } | { not: string }
const DECIDED: Record<string, Decision> = {
  'components/RecurrenceFields.tsx|kmText': { carried: 'kmText' },
  'components/RecurrenceFields.tsx|daysText': {
    not: 'showDays never changes after mount, and days are whole numbers',
  },
  'components/RecurrenceFields.tsx|hours.text': { carried: 'hours' },
  'components/ServiceVisitForm.tsx|numberText.odometer_km': { carried: 'numberText' },
  'components/ServiceVisitForm.tsx|numberText.engine_hours': { carried: 'numberText' },
  'components/LineItemEditor.tsx|costText': { carried: 'costText' },
  'components/ReminderForm.tsx|lastDoneMileageText': { carried: 'lastDoneMileageText' },
  'components/ReminderForm.tsx|lastDoneHoursText': { carried: 'lastDoneHoursText' },
  'components/ReminderForm.tsx|mileageIntervalText': { carried: 'mileageIntervalText' },
  'components/ReminderForm.tsx|hoursIntervalBox.text': { carried: 'hoursIntervalBox' },
  'components/TireList.tsx|readingForm.odometer_km': { carried: 'readingForm' },
  'components/TireList.tsx|readingForm.engine_hours': { carried: 'readingForm' },
  'components/CompleteReminderDialog.tsx|odometerText': { carried: 'odometerText' },
  'components/CompleteReminderDialog.tsx|hours.text': { carried: 'hours' },
  'components/CompleteReminderDialog.tsx|costText': { carried: 'costText' },
  "components/brakes/BrakeJobDrawer.tsx|newThickness[axle] ?? ''": { carried: 'newThickness' },
  'components/brakes/LogBrakeMeasurementsDrawer.tsx|cornerOf(position)[name]': { carried: 'corners' },
  'components/brakes/AxleSetupDrawer.tsx|form.new': { carried: 'forms' },
  'components/brakes/AxleSetupDrawer.tsx|form.min': { carried: 'forms' },
  'components/brakes/AxleSetupDrawer.tsx|form.limit': { carried: 'forms' },
  'components/FuelRecordForm.tsx|outsideTempDisplay': { carried: 'outsideTempDisplay' },
  'components/modals/VehicleRemoveModal.tsx|salePrice': { carried: 'salePrice' },
  'components/modals/BulkArchiveModal.tsx|salePrice': { carried: 'salePrice' },
  'components/tires/TireCheckDrawer.tsx|figures.tread': { carried: 'typed' },
  'components/tires/TireCheckDrawer.tsx|figures.pressure': { carried: 'typed' },
  'components/vehicle-detail/VehicleFieldsDrawer.tsx|value': {
    not: 'a field is a number field for good, the condition is the kind switch',
  },
}

// A host of MountEventFields holds the odometer and hours it hides.
const HIDING_CHILD = /<MountEventFields\b/
const CARRIES = /useCarried(Text|Odometer)\(|useMarkCarry\(/

function walk(dir: string, out: string[] = []): string[] {
  for (const entry of readdirSync(dir)) {
    if (entry === '__tests__' || entry === 'node_modules') continue
    const full = join(dir, entry)
    if (statSync(full).isDirectory()) walk(full, out)
    else if (/\.tsx$/.test(full) && !/\.test\.tsx$/.test(full)) out.push(full)
  }
  return out
}

/** Every controlled box under a condition in its own file, as `file|value`. */
function conditionedBoxes(rel: string, source: string): string[] {
  const lines = source.split('\n')
  const found: string[] = []
  lines.forEach((line, i) => {
    if (!BOX.test(line)) return
    const rest = lines.slice(i, i + 25).join('\n')
    const end = rest.indexOf('/>')
    const element = end >= 0 ? rest.slice(0, end) : rest
    if (element.includes('registerDecimal')) return
    const value = /value=\{([^}]*)\}/.exec(element)
    if (!value) return
    let indent = line.length - line.trimStart().length
    let conditioned = false
    for (let j = i - 1; j >= 0; j--) {
      const above = lines[j]
      if (!above.trim()) continue
      const depth = above.length - above.trimStart().length
      if (depth >= indent) continue
      indent = depth
      if (CONDITION.test(above)) conditioned = true
      if (depth === 0) break
    }
    if (conditioned) found.push(`${rel}|${value[1]}`)
  })
  return found
}

/** The text of every `useMarkCarry(...)` call's argument. */
function carryBodies(source: string): string[] {
  const bodies: string[] = []
  for (let at = source.indexOf('useMarkCarry('); at >= 0; at = source.indexOf('useMarkCarry(', at + 1)) {
    const open = at + 'useMarkCarry('.length
    let depth = 1
    let i = open
    while (i < source.length && depth > 0) {
      if (source[i] === '(') depth++
      else if (source[i] === ')') depth--
      i++
    }
    bodies.push(source.slice(open, i - 1))
  }
  return bodies
}

/**
 * Whether `state` gets carried for the box showing `value`: a carrying hook
 * declares it, or a useMarkCarry call sets it. When the box shows one field of
 * an object (`form.limit`), that call has to move the field, or move every text.
 */
function isCarried(source: string, state: string, value: string): boolean {
  const hook = new RegExp(
    `const \\[${state}, set\\w+\\] = useCarried(Text|Odometer)\\(|const ${state} = useNumberText\\(`
  )
  if (hook.test(source)) return true
  const setter = `set${state[0].toUpperCase()}${state.slice(1)}(`
  const field = /^\w+\.(\w+)$/.exec(value)?.[1]
  return carryBodies(source).some(
    (body) =>
      body.includes(setter) &&
      (field === undefined || body.includes('movedTexts(') || new RegExp(`move\\([\\w.]*\\.${field}\\)`).test(body))
  )
}

describe('a number box that can be hidden keeps its text on a Number format switch', () => {
  const files = walk(SRC).map((file) => ({ rel: relative(SRC, file), source: readFileSync(file, 'utf8') }))
  const boxes = new Set(files.flatMap(({ rel, source }) => conditionedBoxes(rel, source)))

  it('spots one', () => {
    const sample = [
      'function F() {',
      '  return (',
      '    <div>',
      '      {open && (',
      '        <NumberInput',
      '          value={text}',
      '        />',
      '      )}',
      '      <NumberInput value={always} />',
      '      {open && <NumberInput {...registerDecimal(register, "x")} />}',
      '    </div>',
      '  )',
      '}',
    ].join('\n')
    expect(conditionedBoxes('f.tsx', sample)).toEqual(['f.tsx|text'])
  })

  it('every one has a decision', () => {
    expect([...boxes].filter((box) => !(box in DECIDED))).toEqual([])
  })

  it('every one marked carried is', () => {
    const sources = new Map(files.map(({ rel, source }) => [rel, source]))
    const notCarried = Object.entries(DECIDED).filter(([box, decision]) => {
      if (!('carried' in decision)) return false
      const [rel, value] = [box.slice(0, box.indexOf('|')), box.slice(box.indexOf('|') + 1)]
      const source = sources.get(rel)
      return source === undefined || !isCarried(source, decision.carried, value)
    })
    expect(notCarried.map(([box]) => box)).toEqual([])
  })

  it('tells a carried state from one no carry sets', () => {
    const source = [
      'const [text, setText] = useCarriedText()',
      'const hours = useNumberText(1)',
      'const [form, setForm] = useState(seed)',
      'useMarkCarry((move) => setForm((prev) => ({ ...prev, a: move(prev.a) })))',
      'const [loose, setLoose] = useState("")',
    ].join('\n')
    expect(isCarried(source, 'text', 'text')).toBe(true)
    expect(isCarried(source, 'hours', 'hours.text')).toBe(true)
    expect(isCarried(source, 'form', 'form.a')).toBe(true)
    expect(isCarried(source, 'form', 'form.b')).toBe(false)
    expect(isCarried(source, 'loose', 'loose')).toBe(false)
  })

  it('no decision is left over from a box that is gone', () => {
    expect(Object.keys(DECIDED).filter((box) => !boxes.has(box))).toEqual([])
  })

  it('every MountEventFields host carries what it hides', () => {
    const hosts = files.filter(({ source }) => HIDING_CHILD.test(source))
    expect(hosts.length).toBeGreaterThan(0)
    expect(hosts.filter(({ source }) => !CARRIES.test(source)).map(({ rel }) => rel)).toEqual([])
  })
})
