import { useId, useLayoutEffect, useReducer, useRef, useState } from 'react'
import type { ChangeEvent, ComponentProps, FocusEvent } from 'react'
import { useTranslation } from 'react-i18next'
import type {
  FieldPath,
  FieldValues,
  RegisterOptions,
  UseFormRegister,
  UseFormRegisterReturn,
} from 'react-hook-form'
import Input from './Input'
import { getActiveDecimalMark, onDecimalMarkChange, type DecimalMark } from '@/constants/i18n'
import { isPlainDecimal, parseDecimalInput, toInputText, toPaddedInputText, toReadersNotation, withOtherMark, writtenWith } from '@/utils/decimalInput'
import { INVALID_NUMBER } from '@/schemas/shared'

interface NumberInputProps extends Omit<ComponentProps<typeof Input>, 'type' | 'inputMode'> {
  /** Overrides the hint NumberInput works out for itself from what the user typed. */
  ambiguityHint?: string
  /**
   * A controlled caller that parses each change and keeps the number, instead
   * of parsing its text at save. The hint then reads with the decimal mark of that change,
   * and a mark change that moves the number sends it a fresh change event.
   */
  parsedOnChange?: boolean
}

/** How often a visible hint checks the form hasn't overwritten the field. Exported for tests. */
export const OVERWRITE_CHECK_MS = 250

/**
 * The value the user's text was read as, but only when that's the 1000x
 * reading: one separator and three digits after it, and the reader's decimal
 * mark is the other character, so it was taken as grouping.
 */
function groupingReading(text: string, mark: DecimalMark): number | null {
  const result = parseDecimalInput(text, mark)
  // Zero reads the same either way, so there's nothing to warn about.
  if (result.kind !== 'value' || !result.ambiguous || result.value === 0) return null
  // The ambiguous shape has exactly one separator, so whichever is in the text is it.
  const separator = text.includes(',') ? ',' : '.'
  return mark === separator ? null : result.value
}

/**
 * The text the user's last change left in each registerDecimal box, or null
 * once code wrote over it. Keyed by element, so a field-array row that moves
 * takes its own history with it.
 */
const userText = new WeakMap<HTMLInputElement, string | null>()

/** Per form (keyed on `register`, stable for a form's life): the box each field name is in now. */
const boxes = new WeakMap<object, Map<string, HTMLInputElement>>()

/** The decimal mark each registerDecimal box's text was last read with, for its hint. */
const readWith = new WeakMap<HTMLInputElement, DecimalMark>()

/** The unreadable text each box last held, so a moved row keeps its own. */
const unreadableText = new WeakMap<HTMLInputElement, string>()

/**
 * Per form: unreadable text parked under the name its box had when it went
 * away, for the new box a hidden section gets when it's shown again.
 */
const parked = new WeakMap<object, Map<string, string>>()

/** What a box's text reads as: a number, nothing, or unreadable. */
type Reading = number | undefined | typeof INVALID_NUMBER

function readText(text: string, mark: DecimalMark): Reading {
  const result = parseDecimalInput(text, mark)
  if (result.kind === 'invalid') return INVALID_NUMBER
  return result.kind === 'empty' ? undefined : result.value
}

/** A number code wrote into a box: what it handed over, the text that became, and the number. */
interface Written {
  raw: number | string
  text: string
  value: number
}

/**
 * What code last wrote into each registerDecimal box. While the box still
 * shows that text it reads as that number, whatever the mark is by then. The
 * user's first change drops it.
 */
const written = new WeakMap<HTMLInputElement, Written>()

/** What each box's own text was last read as, so a mark change re-reads only a box whose number moves. */
const lastRead = new WeakMap<HTMLInputElement, Reading>()

/** The registerDecimal boxes on screen, each with a way to have RHF read it again. */
const mounted = new Map<HTMLInputElement, () => void>()

/** Boxes whose `value` setter registerDecimal already wraps. */
const wrapped = new WeakSet<HTMLInputElement>()

/** How many decimals, at least, code writes into each money or price box. Plain boxes aren't in here. */
const shownDigits = new WeakMap<HTMLInputElement, () => number | undefined>()

function perForm<V>(store: WeakMap<object, Map<string, V>>, register: object): Map<string, V> {
  let map = store.get(register)
  if (map === undefined) {
    map = new Map()
    store.set(register, map)
  }
  return map
}

/**
 * A value code is putting in a box, as the reader would type it, or null when
 * it isn't a number (blank, unreadable text). `String(n)` text goes the same
 * way as the number, since user-event hands the setter strings; padded text
 * like `45.500` keeps its digits. With `digits` it pads to at least that many
 * places, never rounds.
 */
function codeWrite(raw: unknown, digits?: number): Written | null {
  const asText = (n: number): string => (digits === undefined ? toInputText(n) : toPaddedInputText(n, digits))
  if (typeof raw === 'number') return { raw, text: asText(raw), value: raw }
  if (typeof raw !== 'string' || raw === '') return null
  const value = Number(raw)
  if (String(value) === raw) return { raw, text: asText(value), value }
  return isPlainDecimal(raw) ? { raw, text: toReadersNotation(raw), value } : null
}

/** True while the mark listener puts the user's own text back, so the setter doesn't pad it. */
let writingTyped = false

/**
 * Wrap this box's `value` setter, React's value tracker included, so whatever
 * code writes lands in the reader's notation: RHF puts 1.779 in as `1,779`
 * for someone who types a comma, and the box remembers that text is 1.779.
 * Typing goes round the setter, so only code comes through here.
 *
 * A box RHF re-registers (a hidden section shown again) gets the INVALID_NUMBER
 * symbol for unreadable text, which throws on the way into `value`, so that
 * goes in as the text this box last held.
 */
function writeInReadersNotation(box: HTMLInputElement): void {
  if (wrapped.has(box)) return
  const own = Object.getOwnPropertyDescriptor(box, 'value')
  const base = own ?? Object.getOwnPropertyDescriptor(Object.getPrototypeOf(box), 'value')
  if (base?.get === undefined || base.set === undefined) return
  const { get, set } = base
  Object.defineProperty(box, 'value', {
    configurable: true,
    enumerable: base.enumerable,
    get(this: HTMLInputElement) {
      return get.call(this)
    },
    set(this: HTMLInputElement, value: unknown) {
      if (typeof value === 'symbol') {
        // The user's own unreadable text, back in its box.
        const text = unreadableText.get(this) ?? ''
        written.delete(this)
        userText.set(this, text)
        lastRead.set(this, INVALID_NUMBER)
        set.call(this, text)
        return
      }
      userText.set(this, null)
      const code = codeWrite(value, writingTyped ? undefined : shownDigits.get(this)?.())
      if (code === null) {
        written.delete(this)
        lastRead.set(this, readText(String(value ?? ''), getActiveDecimalMark()))
        set.call(this, value)
        return
      }
      written.set(this, code)
      set.call(this, code.text)
    },
  })
  wrapped.add(box)
}

/**
 * One listener for every registerDecimal box, started by the first one. It
 * subscribes before that box's NumberInput does, so the hints see what RHF
 * holds after the change.
 *
 * Every box keeps its number. Only text like `1.779` reads differently under
 * the new mark, and that's swapped to `1,779` without telling RHF, which
 * already holds that number. The exception is typed text the "Read as" hint
 * was up for: switching is what the hint told them to do, so it's read again.
 */
let listening = false
function listenForMarkChanges(): void {
  if (listening) return
  listening = true
  onDecimalMarkChange((mark, before) => {
    for (const [box, reread] of [...mounted]) {
      const text = box.value
      const mine = written.get(box)
      if (mine !== undefined && mine.text === text) {
        // Untouched: the same number, in the new notation.
        box.value = String(mine.raw)
        continue
      }
      const held = lastRead.get(box)
      if (readText(text, mark) !== held) {
        if (userText.get(box) !== text) {
          // Code's text nobody typed (comma text from setValue): the number it stood for, written
          // again. Blank and unreadable text read the same either way, so this one is a number.
          if (typeof held === 'number') box.value = String(held)
        } else if (groupingReading(text, readWith.get(box) ?? before) !== null) {
          // setValueAs stamps the new mark as it reads it.
          reread()
          continue
        } else {
          // The setter keeps this text as it is: its separator is the new mark now.
          // It's still the user's text, so it goes in with no padding.
          const swapped = withOtherMark(text)
          writingTyped = true
          box.value = swapped
          writingTyped = false
          written.delete(box)
          userText.set(box, swapped)
          lastRead.set(box, readText(swapped, mark))
        }
      }
      readWith.set(box, mark)
    }
  })
}

/**
 * Register a numeric field so the raw text is parsed with the reader's decimal
 * mark instead of the browser's `valueAsNumber`.
 *
 * `valueAsNumber` accepts only a dot and yields NaN otherwise, which the schema
 * layer swallowed as "empty". This routes the field through parseDecimalInput
 * and emits a sentinel the schema rejects.
 *
 * `options` passes through any other RHF rules — SupplyHistoryModal keeps
 * `required` inside `register` (no zod resolver on those two inline forms),
 * and dropping it would delete real validation.
 *
 * `min`/`max` are excluded from `options` on purpose, not just left
 * undocumented: RHF's native min/max check (`validateField`) coerces the
 * field value with unary `+` to compare it, which throws a TypeError on the
 * `INVALID_NUMBER` symbol this function can emit for unparseable text — this
 * is exactly what happened to SupplyHistoryModal's `quantity`/`total_cost`
 * fields before they were moved to an equivalent `validate` function instead.
 * On a resolver-based form `min`/`max` here would be silently inert anyway
 * (RHF skips `validateField` entirely whenever a `resolver` is configured),
 * so there's no case where passing them helps — better a compile error than
 * either dead code or a stack trace.
 *
 * A number the form writes (defaultValues, reset, setValue) shows in the
 * reader's notation, `1,779` for someone who types a comma, and reads back as
 * the number it was until the user changes the box. Their text reads with the
 * mark. So an edit form can't save a 1.779 price as 1779, whether it's left
 * alone or has a digit changed.
 *
 * `minFractionDigits`, a count or a getter asked at each write, pads what code
 * writes to at least that many places (a seeded 11.6 shows `11.60`), never
 * what the user types, and the form still holds the number.
 *
 * When the mark changes with the form open, every box keeps its number: an
 * untouched one moves to the new notation, and typed `1.779` becomes `1,779`.
 * Typed text the "Read as" hint was up for is read again instead, since that's
 * the switch the hint asked for. RHF reports that read as a user edit, so only
 * that box re-totals.
 */
export function registerDecimal<T extends FieldValues>(
  register: UseFormRegister<T>,
  name: FieldPath<T>,
  decimalOptions?: Omit<RegisterOptions<T, FieldPath<T>>, 'setValueAs' | 'valueAsNumber' | 'valueAsDate' | 'min' | 'max'> & {
    minFractionDigits?: number | (() => number | undefined)
  }
): UseFormRegisterReturn {
  const { minFractionDigits, ...options } = decimalOptions ?? {}
  listenForMarkChanges()
  const boxOf = perForm(boxes, register)
  const parkedText = perForm(parked, register)
  const registered = register(name, {
    ...options,
    setValueAs: (raw: unknown) => {
      const box = boxOf.get(name)
      // Unreadable text held over a remount comes back as the sentinel; keep it unreadable.
      if (raw === INVALID_NUMBER) {
        if (box !== undefined) lastRead.set(box, INVALID_NUMBER)
        return INVALID_NUMBER
      }
      // The form wrote a number (defaults, reset, setValue): whatever the user typed is gone.
      if (typeof raw === 'number') {
        if (box !== undefined) {
          userText.set(box, null)
          unreadableText.delete(box)
        }
        return raw
      }
      const text = String(raw ?? '')
      // RHF reads a box with the box's own text, so other text is code's, on its way
      // in (RHF parses before it writes the box). It's the number code meant.
      if (box === undefined || text !== box.value) {
        const code = codeWrite(text)
        if (code !== null) {
          if (box !== undefined) unreadableText.delete(box)
          return code.value
        }
      }
      // Still the text code wrote, so still its number, whatever the mark is now.
      const mine = box === undefined ? undefined : written.get(box)
      if (mine !== undefined && mine.text === text) return mine.value
      const mark = getActiveDecimalMark()
      const reading = readText(text, mark)
      if (box !== undefined) {
        // NumberInput's hint reads the text with the same mark, and a mark change compares with this.
        readWith.set(box, mark)
        lastRead.set(box, reading)
        if (reading === INVALID_NUMBER) unreadableText.set(box, text)
        else unreadableText.delete(box)
      }
      return reading
    },
  })
  return {
    ...registered,
    onChange: (event) => {
      // A real change is the user's text, even if code once wrote the same characters.
      if (event.target instanceof HTMLInputElement) {
        userText.set(event.target, event.target.value)
        written.delete(event.target)
      }
      return registered.onChange(event)
    },
    ref: (instance: HTMLInputElement | null) => {
      if (instance === null) {
        // Park the leaving box's unreadable text under the name it has now, not the one it started with.
        const leaving = boxOf.get(name)
        const text = leaving === undefined ? undefined : unreadableText.get(leaving)
        if (text === undefined) parkedText.delete(name)
        else parkedText.set(name, text)
        if (leaving !== undefined) mounted.delete(leaving)
        boxOf.delete(name)
      } else {
        if (!userText.has(instance)) userText.set(instance, null)
        // A fresh box for this name (a section shown again) takes what was parked; a box that has its own keeps it.
        const waiting = parkedText.get(name)
        if (waiting !== undefined && !unreadableText.has(instance)) unreadableText.set(instance, waiting)
        parkedText.delete(name)
        boxOf.set(name, instance)
        if (minFractionDigits === undefined) shownDigits.delete(instance)
        else shownDigits.set(instance, typeof minFractionDigits === 'number' ? () => minFractionDigits : minFractionDigits)
        // Read again the way a change reads it, for a mark change that moves its number.
        mounted.set(instance, () => void registered.onChange({ target: instance, type: 'change' }))
        writeInReadersNotation(instance)
      }
      registered.ref(instance)
    },
  }
}


/**
 * Whether code wrote over the text a registerDecimal box's user typed. Null
 * for a box registerDecimal doesn't own, so callers fall back to the text.
 */
function codeWroteOver(box: HTMLInputElement, typed: string): boolean | null {
  if (!userText.has(box)) return null
  return userText.get(box) !== typed
}

/** What was typed, the box it's in, and the mark it was typed (or last read) under. */
interface Typed {
  text: string
  mark: DecimalMark
  box: HTMLInputElement
}

/**
 * The grouping reading the hint shows for what was typed, read the way its
 * owner reads it. RHF (or a parsedOnChange caller) already parsed it under
 * its stamp; a plain controlled caller parses at save, with today's mark.
 */
function hintReading(current: Typed | null, controlled: boolean, parsedOnChange: boolean): number | null {
  if (current === null || current.text === '') return null
  const mark = controlled
    ? parsedOnChange
      ? current.mark
      : getActiveDecimalMark()
    : (readWith.get(current.box) ?? current.mark)
  return groupingReading(current.text, mark)
}

/** A change event for a box, as a parsedOnChange caller reads it: just `target.value`. */
function changeOf(box: HTMLInputElement): ChangeEvent<HTMLInputElement> {
  const event: Pick<ChangeEvent<HTMLInputElement>, 'target' | 'currentTarget' | 'type'> = {
    target: box,
    currentTarget: box,
    type: 'change',
  }
  return event as ChangeEvent<HTMLInputElement>
}

/** A change event that hands a controlled caller `text`, on a box of its own. */
function changeTo(text: string): ChangeEvent<HTMLInputElement> {
  const box = document.createElement('input')
  box.value = text
  return changeOf(box)
}

/**
 * Text input for decimals.
 *
 * Deliberately NOT `type="number"`: that clears its own value when the content
 * is unparseable, so the user's separator never reaches the handler.
 * `inputMode="decimal"` keeps the numeric keypad on mobile.
 *
 * When what the user typed got the grouping reading ("1,234" in en is 1234,
 * not 1.234) it says so underneath, so a 1000x odometer is caught before save.
 * It keys off the typed text, so a default nobody touched stays quiet.
 *
 * The hint reads the text the way its owner does. A registerDecimal field is
 * parsed by RHF on change and blur. A controlled caller holds the text and
 * parses it at save (or render) with whatever mark is active, so its hint
 * follows the live mark, unless it says `parsedOnChange`: then it reads with
 * the mark of the last change.
 *
 * On a mark change a box keeps its number. A controlled caller gets a change
 * to the new notation for typed text that would read differently (`1.779` to
 * `1,779`) and for any decimal code put there (a seed). Typed text the hint was
 * up for is read the new way instead: a parsedOnChange caller gets a fresh
 * change event for it.
 *
 * A plain decimal placeholder (`45.500`) shows in the reader's notation, so
 * typing the example gives the example.
 */
export default function NumberInput({
  mono = true,
  ambiguityHint,
  parsedOnChange = false,
  id,
  placeholder,
  'aria-describedby': ariaDescribedBy,
  onChange,
  onBlur,
  ...rest
}: NumberInputProps) {
  const { t } = useTranslation('common')
  const fallbackId = useId()
  const [typed, setTyped] = useState<Typed | null>(null)
  const [, rerender] = useReducer((n: number) => n + 1, 0)
  const inputRef = useRef<HTMLInputElement | null>(null)
  const controlled = rest.value !== undefined

  const handleChange = (event: ChangeEvent<HTMLInputElement>): void => {
    // Grabbed from the event so the caller's ref (RHF's register) goes through untouched.
    inputRef.current = event.currentTarget
    setTyped({ text: event.currentTarget.value, mark: getActiveDecimalMark(), box: event.currentTarget })
    onChange?.(event)
  }

  const handleBlur = (event: FocusEvent<HTMLInputElement>): void => {
    // RHF re-reads the box on blur too, so restamp with the mark it'll use.
    if (!controlled) {
      const mark = getActiveDecimalMark()
      setTyped(prev => (prev === null || prev.mark === mark ? prev : { ...prev, mark }))
    }
    onBlur?.(event)
  }

  // A controlled caller's value wins, but only while it's still what was typed.
  const current = typed !== null && (!controlled || rest.value === typed.text) ? typed : null
  const reading = hintReading(current, controlled, parsedOnChange)
  // A plain integer, so the hint can't look like the "1,234" that was typed.
  const hint =
    ambiguityHint ??
    (reading === null ? undefined : t('numberInput.groupingHint', { value: String(reading) }))
  const hintId = hint ? `${id ?? fallbackId}-ambiguity` : undefined
  const example = placeholder === undefined ? undefined : toReadersNotation(placeholder)

  // What this render showed, for the mark listener below.
  const snapshot = { current, controlled, parsedOnChange, onChange, reading, placeholder, example, value: rest.value }
  const shown = useRef(snapshot)
  useLayoutEffect(() => {
    shown.current = snapshot
  })

  // The app re-renders on a mark change anyway (it comes with languageChanged), but
  // a controlled caller has to be handed its text in the new notation, and a hint
  // or placeholder that reads differently now has to show it. Nothing else
  // re-renders, so a switch doesn't wake boxes that look the same. A layout
  // effect, so a box that mounts in the commit that changes the mark hears it.
  useLayoutEffect(
    () =>
      onDecimalMarkChange((mark, previous) => {
        const was = shown.current
        const before = was.current
        const placeholderMoved = (): boolean =>
          was.placeholder !== undefined && toReadersNotation(was.placeholder) !== was.example
        if (!was.controlled) {
          // RHF reads it under the new mark from now on. Text registerDecimal moved to
          // the new notation counts as written over, so the check below drops it.
          const next = before === null ? null : { ...before, mark }
          if (hintReading(next, false, false) !== was.reading) setTyped(next)
          else if (placeholderMoved()) rerender()
          return
        }
        const text = typeof was.value === 'string' ? was.value : ''
        const old = was.parsedOnChange && before !== null ? before.mark : previous
        const moved = readText(text, old) !== readText(text, mark)
        if (moved && before !== null && was.reading !== null) {
          // The hint was up: this is the switch it asked for, so it reads the new way.
          setTyped({ ...before, mark })
          if (was.parsedOnChange) was.onChange?.(changeOf(before.box))
          return
        }
        if (moved && before === null && groupingReading(text, old) !== null) {
          // A box shown again has forgotten its typing, but code never writes text the
          // old mark reads as grouping: it was typed with the hint up, so it reads the
          // new way here too, as useMarkCarry and useNumberText decide it.
          if (was.parsedOnChange) was.onChange?.(changeTo(text))
          return
        }
        // The same number in the new notation: typed text when its number would move,
        // and code's text (a seed) always, so a digit typed after the switch reads right.
        if (moved || (before === null && writtenWith(text, old))) {
          const swapped = withOtherMark(text)
          if (before !== null) setTyped({ ...before, text: swapped, mark })
          was.onChange?.(changeTo(swapped))
        } else if (placeholderMoved()) {
          rerender()
        }
      }),
    []
  )

  // Forms write fields too (reset, a recalculated cost), and RHF's setValue
  // fires no event and often no render here. So while a hint is up, check the
  // box still holds what was typed: now, and every OVERWRITE_CHECK_MS.
  useLayoutEffect(() => {
    const input = inputRef.current
    if (reading === null || input === null) return
    const dropIfOverwritten = (): void => {
      // A code write can leave the very same characters, so ask the box too.
      if (input.value !== typed?.text || codeWroteOver(input, typed.text) === true) setTyped(null)
    }
    dropIfOverwritten()
    const timer = window.setInterval(dropIfOverwritten, OVERWRITE_CHECK_MS)
    return () => window.clearInterval(timer)
  })

  return (
    <>
      <Input
        id={id}
        type="text"
        inputMode="decimal"
        mono={mono}
        placeholder={example}
        aria-describedby={[ariaDescribedBy, hintId].filter(Boolean).join(' ') || undefined}
        onChange={handleChange}
        onBlur={handleBlur}
        {...rest}
      />
      {hint ? (
        <p id={hintId} className="mt-1 text-xs text-text-mute">
          {hint}
        </p>
      ) : null}
    </>
  )
}
