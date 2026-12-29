import { useMemo, useRef } from 'react'

export interface LatestRequest {
  /**
   * Number a new request. The check it returns stays true until a newer one
   * begins or `dropAll` runs. Pass the request itself and it counts as pending
   * until it settles.
   */
  begin: (request?: Promise<unknown>) => () => boolean
  /**
   * Make every request still out stale, as leaving the page or a new query
   * does. Says whether the newest one was still pending.
   */
  dropAll: () => boolean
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
  const pending = useRef(new Set<number>())
  return useMemo(
    () => ({
      begin: (request?: Promise<unknown>) => {
        const id = ++counter.current
        if (request) {
          pending.current.add(id)
          const settled = (): void => {
            pending.current.delete(id)
          }
          void request.then(settled, settled)
        }
        return () => id === counter.current
      },
      dropAll: () => {
        const newestPending = pending.current.has(counter.current)
        counter.current += 1
        return newestPending
      },
    }),
    [],
  )
}
