import { useLayoutEffect, useRef } from 'react'

/**
 * A change handler for a controlled value that builds each change on the last
 * one, not on this render's value. A Number format switch hands several boxes
 * their new text in one batch, before a re-render brings the new value, so
 * spreading the render's value would drop all but the last change.
 *
 * @param value The value as the parent holds it now.
 * @param onChange The parent's setter, handed the whole next value.
 * @returns Call with an update from the latest value to the next.
 */
export function useChainedChange<T>(value: T, onChange: (next: T) => void): (update: (latest: T) => T) => void {
  const latest = useRef(value)
  useLayoutEffect(() => {
    latest.current = value
  })
  return (update) => {
    latest.current = update(latest.current)
    onChange(latest.current)
  }
}
