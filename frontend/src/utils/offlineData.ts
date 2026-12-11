/**
 * The offline copies of account data this browser keeps, and whose they are.
 *
 * Pages stash server data in localStorage for offline use, and the service
 * worker keeps `/api/` responses. None of that is filed per account, so it all
 * belongs to whoever the owner marker names. Logout drops it, and a different
 * account (or an unmarked leftover from an older build) drops it before the
 * user is set. Preferences like theme and units aren't account data and stay.
 */

import type { AnalyticsCacheOwner } from './analyticsCache'

// Every localStorage copy of server data. analyticsCache.ts writes the first
// two, vehicleCache.ts the third, PhotoGallery the last.
const COPY_PREFIXES = ['analytics-cache-', 'garage-analytics-cache', 'vehicle-cache-', 'photos-cache-'] as const

// sw.js names its runtime cache this plus a version. Its static cache holds
// only the app shell, so it stays.
const RUNTIME_CACHE_PREFIX = 'mygarage-runtime-'

const OWNER_KEY = 'offline-data-owner'

// How long a sign-in waits on a sweep that's stuck. Cache Storage can hang.
// The sweep keeps going after this, but the claim has failed by then.
const SWEEP_WAIT_MS = 15_000

function readOwner(): string | null {
  try {
    return localStorage.getItem(OWNER_KEY)
  } catch {
    // Can't tell whose it is, so treat it as nobody's.
    return null
  }
}

function forgetStoredCopies(): void {
  const doomed: string[] = []
  try {
    for (let i = 0; i < localStorage.length; i++) {
      const key = localStorage.key(i)
      if (key !== null && COPY_PREFIXES.some((prefix) => key.startsWith(prefix))) doomed.push(key)
    }
  } catch {
    // Storage we can't read is storage we can't leak from. Still drop
    // whatever we found before it threw.
  }
  for (const key of doomed) {
    try {
      localStorage.removeItem(key)
    } catch {
      // Keep going, one stuck key shouldn't save the rest.
    }
  }
}

async function forgetCachedResponses(untilClaimed: boolean): Promise<void> {
  try {
    // Not there in an insecure context or an old browser.
    if (typeof caches === 'undefined') return
    const names = (await caches.keys()).filter((name) => name.startsWith(RUNTIME_CACHE_PREFIX))
    await Promise.all(
      names.map(async (name) => {
        try {
          const cache = await caches.open(name)
          const requests = await cache.keys()
          const api = requests.filter((request) => new URL(request.url).pathname.includes('/api/'))
          // Someone signed in while this was out, so what's cached now is theirs.
          if (untilClaimed && readOwner() !== null) return
          await Promise.all(api.map((request) => cache.delete(request)))
        } catch {
          // One cache we can't open shouldn't stop the others.
        }
      }),
    )
  } catch {
    // Same as above, nothing to report from a logout.
  }
}

export interface ForgetOptions {
  /** Leave the cached responses alone once someone claims the copies. For a logout, whose sweep can run late. */
  untilClaimed?: boolean
  /** Resolve after this many ms even if the sweep's still out. It keeps going. */
  waitAtMost?: number
}

/**
 * Drop every offline copy of account data: the localStorage copies first, in
 * one synchronous pass, then the service worker's `/api/` responses. Never throws.
 *
 * @returns False when `waitAtMost` ran out with the sweep still out, else true.
 */
export async function forgetOfflineData({ untilClaimed = false, waitAtMost }: ForgetOptions = {}): Promise<boolean> {
  // Before any await, so a tab closed mid-logout still loses them.
  forgetStoredCopies()
  const sweep = forgetCachedResponses(untilClaimed).then(() => true)
  if (waitAtMost === undefined) return sweep
  let bound: ReturnType<typeof setTimeout> | undefined
  const finished = await Promise.race([
    sweep,
    new Promise<boolean>((resolve) => {
      bound = setTimeout(() => resolve(false), waitAtMost)
    }),
  ])
  clearTimeout(bound)
  return finished
}

/**
 * File the offline copies under `owner`, dropping them first if someone else
 * (or nobody we know of) left them. Run it before the user gets set.
 *
 * @param owner From `analyticsCacheOwner`; null does nothing.
 * @param stillCurrent Asked after the sweep. False skips the marker, since a
 *   logout may have landed while the sweep was out.
 * @returns False when the last owner's copies couldn't be cleared in time, and
 *   then the user mustn't go up: the service worker hands those out offline.
 */
export async function claimOfflineData(
  owner: AnalyticsCacheOwner,
  stillCurrent: () => boolean = () => true,
): Promise<boolean> {
  if (owner === null) return true
  if (readOwner() !== owner) {
    // Nobody's while the sweep's out, so one that outlives this claim stops
    // at the next claim instead of eating that account's cache.
    releaseOfflineData()
    if (!(await forgetOfflineData({ untilClaimed: true, waitAtMost: SWEEP_WAIT_MS }))) return false
  }
  // Whatever ended this claim gets to decide the marker, not us.
  if (!stillCurrent()) return true
  try {
    localStorage.setItem(OWNER_KEY, owner)
  } catch {
    // No marker means the next claim wipes again, which is the safe side.
  }
  return true
}

/** Forget whose the copies are, so the next sign-in wipes whatever's left. */
export function releaseOfflineData(): void {
  try {
    localStorage.removeItem(OWNER_KEY)
  } catch {
    // Nothing stored, nothing to release.
  }
}

/**
 * Call `onChange` when another tab moves the owner marker (a sign-in, a
 * switch, a logout). This tab's own writes don't fire it.
 *
 * @param onChange Gets the new owner, or null when the marker was removed.
 * @returns A function that stops listening.
 */
export function watchOfflineOwner(onChange: (owner: string | null) => void): () => void {
  const onStorage = (event: StorageEvent): void => {
    // A null key is a clear() of the whole store, which takes the marker too.
    if (event.key !== null && event.key !== OWNER_KEY) return
    try {
      // sessionStorage fires these too, and that's not where the marker lives.
      if (event.storageArea !== null && event.storageArea !== localStorage) return
    } catch {
      return
    }
    onChange(event.key === null ? null : event.newValue)
  }
  window.addEventListener('storage', onStorage)
  return () => window.removeEventListener('storage', onStorage)
}
