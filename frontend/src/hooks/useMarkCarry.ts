import { useCallback, useLayoutEffect, useState, type Dispatch, type SetStateAction } from 'react'
import { EMPTY_ODOMETER, type OdometerFieldValue } from '@/components/tires/MountEventFields'
import { onDecimalMarkChange, type DecimalMark } from '@/constants/i18n'
import { carryText } from '@/utils/decimalInput'

/**
 * For a form that keeps a number box's text in its own state while the box can
 * be hidden: a collapsed section, or an option that swaps one field for another
 * (#332). A Number format switch while the box is hidden would bring typed
 * `1.250` back reading as 1250, since only a box on screen hears the switch.
 *
 * On every switch `carry` gets `move`, which takes one held text to the new mark
 * the way an on-screen box takes it, so a plain setter can use it as is:
 * `useMarkCarry((move) => setText(move))`. A box that's on screen moves the same
 * text too, and either order ends on the same text, so carry every held text,
 * hidden or not. A form that also keeps the number it parsed on each change
 * compares what the text read under `before` with `mark`, and reads it again
 * when that moved (text the old mark read as grouping reads the new way).
 *
 * @param carry Moves every number text the form holds, through `move`; gets the new mark and the old.
 */
export function useMarkCarry(
  carry: (move: (text: string) => string, mark: DecimalMark, before: DecimalMark) => void
): void {
  // Listens again each render, so the switch reaches the latest `carry`.
  useLayoutEffect(
    () => onDecimalMarkChange((mark, before) => carry((text) => carryText(text, mark, before), mark, before)),
    [carry]
  )
}

/**
 * `useState` for one number box's text, carried on a switch. For a box that can
 * go away while the form keeps its text: an option that hides it, or a refresh
 * that does (a vehicle that stops tracking distance hides every odometer box).
 */
export function useCarriedText(
  init: string | (() => string) = ''
): [string, Dispatch<SetStateAction<string>>] {
  const [text, setText] = useState(init)
  useMarkCarry(useCallback((move) => setText(move), []))
  return [text, setText]
}

/** `useState` for a MountEventFields odometer, carried on a switch. The origin stays. */
export function useCarriedOdometer(
  init: OdometerFieldValue | (() => OdometerFieldValue) = EMPTY_ODOMETER
): [OdometerFieldValue, Dispatch<SetStateAction<OdometerFieldValue>>] {
  const [odometer, setOdometer] = useState(init)
  useMarkCarry(useCallback((move) => setOdometer((prev) => ({ ...prev, typed: move(prev.typed) })), []))
  return [odometer, setOdometer]
}

/** Every text in a form's object of box texts, through `move`. */
export function movedTexts<T extends { [K in keyof T]?: string }>(texts: T, move: (text: string) => string): T {
  return Object.fromEntries(
    Object.entries(texts as Record<string, string | undefined>).map(([key, text]) => [
      key,
      text === undefined ? text : move(text),
    ])
  ) as T
}
