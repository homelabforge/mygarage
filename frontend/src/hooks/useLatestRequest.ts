import { useMemo, useRef } from 'react'

export interface LatestRequest {
  /** Number a new request. The check it returns stays true until a newer one begins or `dropAll` runs. */
  begin: () => () => boolean
  /** Make every request still out stale, as leaving the page or a new query does. */
  dropAll: () => void
}

/**
 * Latest request wins: only the newest of a component's overlapping requests
 * gets to touch its state, so a slow answer to an older one can't land on top.
 *
 * The handle is the same object every render, so it's safe in hook deps.
 *
 * @returns `begin` to start a request and `dropAll` to stale everything still out.
 */
export function useLatestRequest(): LatestRequest {
  const counter = useRef(0)
  return useMemo(
    () => ({
      begin: () => {
        const id = ++counter.current
        return () => id === counter.current
      },
      dropAll: () => {
        counter.current += 1
      },
    }),
    [],
  )
}
