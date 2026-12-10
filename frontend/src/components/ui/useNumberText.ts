import { useCallback, useLayoutEffect, useState } from 'react'
import { getActiveDecimalMark, onDecimalMarkChange } from '@/constants/i18n'
import { carryText, parseDecimalInput, toInputText } from '@/utils/decimalInput'

/** A controlled number box's text, plus a reader for its number. */
export interface NumberText {
  /** What the box shows. */
  text: string
  /** The box's onChange text. Once it's more than the untouched number in today's notation, it's the user's. */
  setText: (text: string) => void
  /** Write a number into the box from code (a reseed, a "Use" button). Null or undefined empties it. */
  write: (n: number | null | undefined) => void
  /** The box's number, or undefined when it's blank or not a number. */
  value: () => number | undefined
}

/** What the box shows, and the number code wrote while it still shows that (null once typed). */
interface Box {
  text: string
  written: number | null
}

function codeWrite(n: number | null | undefined, digits: number | undefined): Box {
  if (n == null || !Number.isFinite(n)) return { text: '', written: null }
  const kept = digits === undefined ? n : Number(n.toFixed(digits))
  return { text: toInputText(n, digits), written: kept }
}

/**
 * State for a controlled `NumberInput` that code seeds with a number.
 *
 * The seed shows the reader's way (`1,779` to a comma reader) and, until the
 * user types, `value()` is the seeded number itself, so an untouched box never
 * depends on the decimal mark. A mark switch rewrites an untouched box in the
 * new notation, the same as a `registerDecimal` box. Typed text is the user's
 * and reads with the live mark, like the box's "Read as" hint. A mark switch
 * moves typed `1.779` to `1,779`, so it keeps its number, even while the box is
 * hidden (NumberInput does the same on screen; the two agree).
 *
 * @param seed The stored number, or null/undefined for an empty box.
 * @param digits Fixed decimals for the seed, like `toFixed`. The seeded number is rounded to match.
 * @returns The box's text, its setters and a reader for its number.
 */
export function useNumberText(seed: number | null | undefined, digits?: number): NumberText {
  const [box, setBox] = useState<Box>(() => codeWrite(seed, digits))

  // A layout effect, so a box that mounts in the commit that changes the mark hears it.
  useLayoutEffect(
    () =>
      onDecimalMarkChange((mark, before) => {
        // Same text (a whole number) keeps the same state, so nothing re-renders.
        setBox((now) => {
          if (now.written === null) {
            const text = carryText(now.text, mark, before)
            return text === now.text ? now : { text, written: null }
          }
          const next = codeWrite(now.written, digits)
          return next.text === now.text ? now : next
        })
      }),
    [digits]
  )

  // NumberInput hands an untouched box its own text in the new notation on a mark
  // switch. That isn't an edit, so it keeps the exact number.
  const setText = useCallback(
    (text: string) =>
      setBox((now) => ({
        text,
        written: now.written !== null && text === codeWrite(now.written, digits).text ? now.written : null,
      })),
    [digits]
  )
  const write = useCallback((n: number | null | undefined) => setBox(codeWrite(n, digits)), [digits])
  const value = (): number | undefined => {
    if (box.written !== null) return box.written
    const parsed = parseDecimalInput(box.text, getActiveDecimalMark())
    return parsed.kind === 'value' ? parsed.value : undefined
  }

  return { text: box.text, setText, write, value }
}
