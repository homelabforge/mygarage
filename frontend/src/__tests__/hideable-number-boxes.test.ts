import { describe, it, expect } from 'vitest'
import { readFileSync, readdirSync, statSync } from 'node:fs'
import { resolve, join, relative } from 'node:path'
import * as ts from 'typescript'

// A number box whose text lives in its form's state can be hidden (a toggle, a
// refresh where the vehicle stops tracking distance) while the text stays. A
// Number format switch then has to move that text, or typed 1.250 comes back
// reading 1250 (#332 F-4, R2-H1, R3-H1). This lists every controlled box under
// a condition in its own file, and each one needs a call below. A new one fails
// here until somebody decides. Boxes in a child component that its parent hides
// (MountEventFields' odometer and hours) are checked by host instead.
//
// What it can't see: a render helper declared above an early return (the return
// isn't above the box in any block the box sits in), and a box whose text lives
// in a parent and comes down through a child other than MountEventFields.

const SRC = resolve(__dirname, '..')
// SettingNumberInput and SupplyUsedPicker's QuantityInput aren't here: they keep
// their own text and take a number from their host, so it goes when they do.
const BOXES = new Set(['NumberInput', 'CurrencyInput', 'TreadField'])

// file|value expression -> the state that holds its text and is carried on a
// switch, or why it doesn't need to be. A `carried` state is checked below in
// the component that shows the box: a carrying hook declares it, or a
// useMarkCarry call moves it. A box that only gets its value by spread is
// listed as `...` and the spread.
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
  'components/TireList.tsx|readingForm.tread_depth_mm': { carried: 'readingForm' },
  'components/TireList.tsx|readingForm.pressure_kpa': { carried: 'readingForm' },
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
  'components/tabs/SettingsSystemTab.tsx|autoArchiveDays': { carried: 'autoArchiveDays' },
  'components/TireList.tsx|form.tread_depth_mm': { carried: 'form' },
  'components/TireList.tsx|form.pressure_kpa': { carried: 'form' },
  'components/TireList.tsx|form.min_tread_mm': { carried: 'form' },
  'components/vehicle-detail/TrailerTowPanel.tsx|form.axle_count': { carried: 'form' },
  'components/brakes/BrakeEditors.tsx|values[name]': { carried: 'values' },
  'components/tires/ReadingEditor.tsx|form.tread_depth_mm': {
    not: 'its one host mounts it open and unmounts it to close, so the text goes with the drawer',
  },
  'components/tires/ReadingEditor.tsx|form.pressure_kpa': {
    not: 'its one host mounts it open and unmounts it to close, so the text goes with the drawer',
  },
  'components/modals/ExternalVehicleModal.tsx|yearText': { not: 'opening reseeds it, and years are whole numbers' },
  'components/vehicle-detail/PricingDrawer.tsx|form.purchase_price': { not: 'opening reseeds the whole form' },
  'components/vehicle-detail/PricingDrawer.tsx|form.sold_price': { not: 'opening reseeds the whole form' },
  'components/vehicle-detail/PricingDrawer.tsx|form.msrp_base': { not: 'opening reseeds the whole form' },
  'components/vehicle-detail/PricingDrawer.tsx|form.msrp_options': { not: 'opening reseeds the whole form' },
  'components/vehicle-detail/PricingDrawer.tsx|form.destination_charge': { not: 'opening reseeds the whole form' },
  'components/vehicle-detail/PricingDrawer.tsx|form.msrp_total': { not: 'opening reseeds the whole form' },
  'components/vehicle-detail/VehicleSpecsPanel.tsx|form.oil_capacity': { not: 'opening reseeds the whole form' },
  'components/vehicle-detail/VehicleSpecsPanel.tsx|form.lug_nut_torque': { not: 'opening reseeds the whole form' },
  "components/livelink/settings/SensorAlerts.tsx|drafts[key] ?? ''": {
    not: 'the drafts reseed whenever the readings change, and only the readings can empty the list',
  },
  'components/WindowStickerUpload.tsx|...reviewBoxProps(key, placeholder)': {
    not: 'the ternary is the field kind, which never changes for a key, and the review stays up once a scan seeds it',
  },
}

interface Found {
  key: string
  /** The text of the component the box (or host) sits in. */
  scope: string
}

function walk(dir: string, out: string[] = []): string[] {
  for (const entry of readdirSync(dir)) {
    if (entry === '__tests__' || entry === 'node_modules') continue
    const full = join(dir, entry)
    if (statSync(full).isDirectory()) walk(full, out)
    else if (/\.tsx$/.test(full) && !/\.test\.tsx$/.test(full)) out.push(full)
  }
  return out
}

function parse(rel: string, source: string): ts.SourceFile {
  return ts.createSourceFile(rel, source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX)
}

type Element = ts.JsxSelfClosingElement | ts.JsxOpeningElement

function elements(sf: ts.SourceFile, names: Set<string>): Element[] {
  const found: Element[] = []
  const visit = (node: ts.Node): void => {
    if ((ts.isJsxSelfClosingElement(node) || ts.isJsxOpeningElement(node)) && names.has(node.tagName.getText(sf))) {
      found.push(node)
    }
    ts.forEachChild(node, visit)
  }
  visit(sf)
  return found
}

/** The expression an attribute is set to, as written. */
function attribute(sf: ts.SourceFile, element: Element, name: string): string | undefined {
  for (const attr of element.attributes.properties) {
    if (ts.isJsxAttribute(attr) && attr.name.getText(sf) === name) {
      const init = attr.initializer
      if (init && ts.isJsxExpression(init) && init.expression) return init.expression.getText(sf)
      return init?.getText(sf)
    }
  }
  return undefined
}

const OVERLAY = /Drawer|Dialog|Modal/

/** Whether `statement` can return, outside any function inside it. */
function returns(statement: ts.Node): boolean {
  if (ts.isReturnStatement(statement)) return true
  if (ts.isFunctionLike(statement)) return false
  return ts.forEachChild(statement, (child) => returns(child) || undefined) ?? false
}

/**
 * Whether a branch, a `&&`/`||`/`??` right side, an if/case, an early return
 * above it, or a drawer or modal that can close decides if `node` renders. A
 * closed drawer drops its boxes, and not every one refills its text on open
 * (TrailerTowPanel's Cancel keeps it).
 */
function conditioned(sf: ts.SourceFile, node: ts.Node): boolean {
  for (let child = node, parent = node.parent; parent; child = parent, parent = parent.parent) {
    if (ts.isJsxElement(parent) && OVERLAY.test(parent.openingElement.tagName.getText(sf))) {
      const open = attribute(sf, parent.openingElement, 'open') ?? attribute(sf, parent.openingElement, 'isOpen')
      if (open !== undefined && open !== 'true') return true
    }
    if (ts.isBlock(parent) && ts.isFunctionLike(parent.parent)) {
      const before = parent.statements.slice(0, parent.statements.indexOf(child as ts.Statement))
      if (before.some((statement) => ts.isIfStatement(statement) && returns(statement))) return true
    }
    if (ts.isConditionalExpression(parent) && child !== parent.condition) return true
    if (
      ts.isBinaryExpression(parent) &&
      child === parent.right &&
      [ts.SyntaxKind.AmpersandAmpersandToken, ts.SyntaxKind.BarBarToken, ts.SyntaxKind.QuestionQuestionToken].includes(
        parent.operatorToken.kind
      )
    ) {
      return true
    }
    if (ts.isIfStatement(parent) && child !== parent.expression) return true
    if (ts.isCaseClause(parent) || ts.isDefaultClause(parent)) return true
  }
  return false
}

/** The outermost function around `node`: the component it sits in. */
function component(sf: ts.SourceFile, node: ts.Node): string {
  let outer: ts.Node | undefined
  for (let at = node.parent; at; at = at.parent) {
    if (ts.isFunctionDeclaration(at) || ts.isFunctionExpression(at) || ts.isArrowFunction(at)) outer = at
  }
  return (outer ?? sf).getText(sf)
}

/** Every controlled box under a condition, as `file|value` and the component it's in. */
function conditionedBoxes(rel: string, source: string): Found[] {
  const sf = parse(rel, source)
  return elements(sf, BOXES).flatMap((element) => {
    if (!conditioned(sf, element)) return []
    const value = attribute(sf, element, 'value')
    if (value !== undefined) return [{ key: `${rel}|${value}`, scope: component(sf, element) }]
    const spreads = element.attributes.properties.filter(ts.isJsxSpreadAttribute).map((s) => s.expression.getText(sf))
    // registerDecimal boxes keep their text in the form library, which carries it.
    if (spreads.length === 0 || spreads.some((s) => s.includes('registerDecimal'))) return []
    return [{ key: `${rel}|...${spreads.join(' ...')}`, scope: component(sf, element) }]
  })
}

/** Each odometer and hours a MountEventFields shows, as `file|expression` and its host. */
function hostedMeters(rel: string, source: string): Found[] {
  const sf = parse(rel, source)
  return elements(sf, new Set(['MountEventFields'])).flatMap((element) =>
    ['odometer', 'hours'].flatMap((name) => {
      const value = attribute(sf, element, name)
      return value === undefined ? [] : [{ key: `${rel}|${value}`, scope: component(sf, element) }]
    })
  )
}

/** The text inside the parentheses that start at `open`. */
function parenthesized(source: string, open: number): string {
  let depth = 1
  let i = open
  while (i < source.length && depth > 0) {
    if (source[i] === '(') depth++
    else if (source[i] === ')') depth--
    i++
  }
  return source.slice(open, i - 1)
}

/** The argument of every call to `callee` in `source`. */
function callArguments(source: string, callee: string): string[] {
  const call = new RegExp(`(?<![\\w$.])${callee}\\(`, 'g')
  return [...source.matchAll(call)].map((match) => parenthesized(source, match.index + match[0].length))
}

/**
 * Whether `state` gets carried for the box showing `value`: a carrying hook
 * declares it, or a useMarkCarry call sets it. When the box shows one field of
 * an object (`form.limit`), that set has to move the field, or move every text.
 */
function isCarried(source: string, state: string, value: string): boolean {
  const hook = new RegExp(
    `const \\[${state}, set\\w+\\] = useCarried(Text|Odometer)\\(|const ${state} = useNumberText\\(`
  )
  if (hook.test(source)) return true
  const setter = `set${state[0].toUpperCase()}${state.slice(1)}`
  const field = /^\w+\.(\w+)$/.exec(value)?.[1]
  return callArguments(source, 'useMarkCarry').some((body) =>
    callArguments(body, setter).some((argument) => field === undefined || movesInto(argument, field))
  )
}

/**
 * Whether a setter's argument moves every text, or sets `field` to its own moved
 * text: `field: move(prev.field)`, or `field: { ...prev.field, typed:
 * move(prev.field.typed) }`. Nothing else around the move, so `prev.field ||
 * move(prev.field)` doesn't count.
 */
function movesInto(argument: string, field: string): boolean {
  if (/movedTexts\(/.test(argument)) return true
  const sf = ts.createSourceFile('carry.ts', `(${argument})`, ts.ScriptTarget.Latest, true)
  const isMoveOf = (node: ts.Expression, path: RegExp): boolean =>
    ts.isCallExpression(node) &&
    node.expression.getText(sf) === 'move' &&
    node.arguments.length === 1 &&
    path.test(node.arguments[0].getText(sf))
  const own = new RegExp(`^[\\w.]*\\.${field}$`)
  const typed = new RegExp(`^[\\w.]*\\.${field}\\.typed$`)
  let found = false
  const visit = (node: ts.Node): void => {
    if (ts.isPropertyAssignment(node) && node.name.getText(sf) === field) {
      const value = node.initializer
      if (
        isMoveOf(value, own) ||
        (ts.isObjectLiteralExpression(value) &&
          value.properties.some(
            (prop) => ts.isPropertyAssignment(prop) && prop.name.getText(sf) === 'typed' && isMoveOf(prop.initializer, typed)
          ))
      ) {
        found = true
      }
    }
    ts.forEachChild(node, visit)
  }
  visit(sf)
  return found
}

describe('a number box that can be hidden keeps its text on a Number format switch', () => {
  const files = walk(SRC).map((file) => ({ rel: relative(SRC, file), source: readFileSync(file, 'utf8') }))
  const boxes = files.flatMap(({ rel, source }) => conditionedBoxes(rel, source))
  const keys = new Set(boxes.map((box) => box.key))

  it('spots one', () => {
    const sample = [
      'function E() {',
      '  if (mode === "a") return <NumberInput value={early} />',
      '  return <NumberInput value={afterEarly} />',
      '}',
      'function F() {',
      '  return (',
      '    <div>',
      '      {open && (',
      '        <NumberInput',
      '          value={text}',
      '        />',
      '      )}',
      '      {open && <NumberInput value={sameLine} />}',
      '      {open ? <CurrencyInput value={inlineYes} /> : <CurrencyInput value={inlineNo} />}',
      '      {open ? (',
      '        <span />',
      '      ) : (',
      '        <TreadField value={elseBranch} />',
      '      )}',
      '      {rows.map((row) => (row.on ? <NumberInput value={texts[row.id]} /> : null))}',
      '      {open && <NumberInput {...boxProps(key)} />}',
      '      <NumberInput value={always} />',
      '      {open && <NumberInput {...registerDecimal(register, "x")} />}',
      '      {open && <NumberInput defaultValue="1" />}',
      '      <Drawer open={picked !== null}>',
      '        <NumberInput value={picked} />',
      '      </Drawer>',
      '      <Drawer open={drawerOpen}>',
      '        <NumberInput value={flagged} />',
      '      </Drawer>',
      '      <FormModalWrapper isOpen={worked}>',
      '        <NumberInput value={viaConst} />',
      '      </FormModalWrapper>',
      '      <Drawer open>',
      '        <NumberInput value={alwaysOpen} />',
      '      </Drawer>',
      '      <Drawer open={true}>',
      '        <NumberInput value={literalTrue} />',
      '      </Drawer>',
      '    </div>',
      '  )',
      '}',
      'function G({ shown }) {',
      '  const [text, setText] = useState("")',
      '  if (!shown) return null',
      '  return <NumberInput value={afterReturn} />',
      '}',
      'function I() {',
      '  if (ready) rows.forEach((row) => { return row })',
      '  return <NumberInput value={callbackReturn} />',
      '}',
      'function H() {',
      '  const worked = picked !== null',
      '  return <FormModalWrapper isOpen={worked}><NumberInput value={derivedFlag} /></FormModalWrapper>',
      '}',
    ].join('\n')
    expect(conditionedBoxes('f.tsx', sample).map((box) => box.key)).toEqual([
      'f.tsx|early',
      'f.tsx|afterEarly',
      'f.tsx|text',
      'f.tsx|sameLine',
      'f.tsx|inlineYes',
      'f.tsx|inlineNo',
      'f.tsx|elseBranch',
      'f.tsx|texts[row.id]',
      'f.tsx|...boxProps(key)',
      'f.tsx|picked',
      'f.tsx|flagged',
      'f.tsx|viaConst',
      'f.tsx|afterReturn',
      'f.tsx|derivedFlag',
    ])
  })

  it('every one has a decision', () => {
    expect([...keys].filter((key) => !(key in DECIDED))).toEqual([])
  })

  it('every one marked carried is, in the component that shows it', () => {
    const notCarried = boxes.filter(({ key, scope }) => {
      const decision = DECIDED[key]
      if (decision === undefined || !('carried' in decision)) return false
      return !isCarried(scope, decision.carried, key.slice(key.indexOf('|') + 1))
    })
    expect(notCarried.map(({ key }) => key)).toEqual([])
  })

  it('tells a carried state from one no carry sets', () => {
    const source = [
      'const [text, setText] = useCarriedText()',
      'const hours = useNumberText(1)',
      'const [form, setForm] = useState(seed)',
      'useMarkCarry((move) => setForm((prev) => ({ ...prev, a: move(prev.a) })))',
      'const [loose, setLoose] = useState("")',
      'const [all, setAll] = useState(seed)',
      'const [other, setOther] = useState(seed)',
      'useMarkCarry((move) => { setAll((prev) => prev); setOther((prev) => movedTexts(prev, move)) })',
      'const [box, setBox] = useState(seed)',
      'useMarkCarry((move) => setBox((prev) => ({ ...prev, b: move(prev.a), a: prev.a })))',
      'const [either, setEither] = useState(seed)',
      'useMarkCarry((move) => setEither((prev) => ({ ...prev, a: prev.a || move(prev.a) })))',
      'const [meter, setMeter] = useState(seed)',
      'useMarkCarry((move) => setMeter((prev) => ({ ...prev, m: { ...prev.m, typed: move(prev.m.typed) } })))',
      'const [loose2, setLoose2] = useState(seed)',
      'useMarkCarry((move) => setLoose2((prev) => ({ ...prev, m: { ...prev.m, typed: prev.m.typed ?? move(prev.m.typed) } })))',
    ].join('\n')
    expect(isCarried(source, 'text', 'text')).toBe(true)
    expect(isCarried(source, 'hours', 'hours.text')).toBe(true)
    expect(isCarried(source, 'form', 'form.a')).toBe(true)
    expect(isCarried(source, 'form', 'form.b')).toBe(false)
    expect(isCarried(source, 'loose', 'loose')).toBe(false)
    // movedTexts in the same carry, but for another state.
    expect(isCarried(source, 'all', 'all.x')).toBe(false)
    expect(isCarried(source, 'other', 'other.x')).toBe(true)
    // a's moved text written into b leaves a as it was.
    expect(isCarried(source, 'box', 'box.a')).toBe(false)
    // Only kept when the old text is empty, so a typed one never moves.
    expect(isCarried(source, 'either', 'either.a')).toBe(false)
    expect(isCarried(source, 'meter', 'meter.m')).toBe(true)
    expect(isCarried(source, 'loose2', 'loose2.m')).toBe(false)
  })

  it('no decision is left over from a box that is gone', () => {
    expect(Object.keys(DECIDED).filter((key) => !keys.has(key))).toEqual([])
  })

  it('every MountEventFields host carries the odometer and hours it hides', () => {
    const meters = files.flatMap(({ rel, source }) => hostedMeters(rel, source))
    expect(meters.length).toBeGreaterThan(0)
    const notCarried = meters.filter(({ key, scope }) => {
      const value = key.slice(key.indexOf('|') + 1)
      return !isCarried(scope, value.split('.')[0], value)
    })
    expect(notCarried.map(({ key }) => key)).toEqual([])
  })

  it('checks each host on its own', () => {
    const sample = [
      'function A() {',
      '  const [odometer, setOdometer] = useCarriedOdometer()',
      '  const [hours, setHours] = useCarriedText()',
      '  return <MountEventFields odometer={odometer} hours={hours} />',
      '}',
      'function B() {',
      '  const [odometer, setOdometer] = useCarriedOdometer()',
      '  const [hours, setHours] = useState("")',
      '  return <MountEventFields odometer={odometer} hours={hours} />',
      '}',
    ].join('\n')
    const loose = hostedMeters('h.tsx', sample).filter(({ key, scope }) => {
      const value = key.slice(key.indexOf('|') + 1)
      return !isCarried(scope, value.split('.')[0], value)
    })
    expect(loose).toEqual([expect.objectContaining({ key: 'h.tsx|hours', scope: expect.stringContaining('function B') })])
  })
})
