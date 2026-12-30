import { useState } from 'react'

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

function latestRequest(): LatestRequest {
  let counter = 0
  const pending = new Set<number>()
  return {
    begin: (request?: Promise<unknown>) => {
      const id = ++counter
      if (request) {
        pending.add(id)
        const settled = (): void => {
          pending.delete(id)
        }
        void request.then(settled, settled)
      }
      return () => id === counter
    },
    dropAll: () => {
      const newestPending = pending.has(counter)
      counter += 1
      return newestPending
    },
  }
}

/**
 * Latest request wins: only the newest of a component's overlapping requests
 * gets to touch its state, so a slow answer to an older one can't land on top.
 *
 * The handle is the same object every render, so it's safe in hook deps.
 * It's state, not a memo: React may throw a memo away, and a new handle would
 * forget the requests still out.
 *
 * @returns `begin` to start a request and `dropAll` to stale everything still out.
 */
export function useLatestRequest(): LatestRequest {
  const [handle] = useState(latestRequest)
  return handle
}
