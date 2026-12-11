/**
 * The offline copies of account data this browser keeps, and whose they are.
 *
 * Pages stash server data in localStorage for offline use, filed under the
 * owner marker. Logout drops it, and a different account (or an unmarked
 * leftover from an older build) drops it before the user is set. Preferences
 * like theme and units aren't account data and stay.
 *
 * This release's service worker keeps no account data (#332). An older one
 * still in charge of the page does, so under one of those the claim clears its
 * `/api/` responses too.
 */

import type { AnalyticsCacheOwner } from './analyticsCache'
import { controllerKeepsNoAccountData } from './swCapability'

// Every localStorage copy of server data. analyticsCache.ts writes the first
// two, vehicleCache.ts the third, PhotoGallery the last.
const COPY_PREFIXES = ['analytics-cache-', 'garage-analytics-cache', 'vehicle-cache-', 'photos-cache-'] as const

// An older sw.js kept /api/ responses in this plus a version. Its static
// cache holds only the app shell, so it stays.
const RUNTIME_CACHE_PREFIX = 'mygarage-runtime-'

const OWNER_KEY = 'offline-data-owner'

// How long a sign-in waits on an older worker's cache being cleared. A Cache
// Storage that hangs can't serve those answers either, so it goes ahead after.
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

/**
 * Drop every offline copy of account data, in one synchronous pass. Under an
 * older worker its `/api/` responses go too, in the background: logout holds
 * the cookie queue, and a late sweep stops once someone else claims the copies.
 * Never throws.
 */
export function forgetOfflineData(): void {
  // Before anything async, so a tab closed mid-logout still loses them.
  forgetStoredCopies()
  void (async () => {
    if (await controllerKeepsNoAccountData()) return
    await forgetCachedResponses(true)
  })()
}

/** True only while the owner marker names `owner`: a copy may be filed under it. */
export function ownsOfflineData(owner: AnalyticsCacheOwner): boolean {
  return owner !== null && readOwner() === owner
}

/**
 * File the offline copies under `owner`, dropping them first if someone else
 * (or nobody we know of) left them. Run it before the user gets set.
 *
 * @param owner From `analyticsCacheOwner`; null does nothing.
 * @param stillCurrent Asked before the marker goes up. False skips it, since a
 *   logout may have landed while this was asking or sweeping.
 */
export async function claimOfflineData(
  owner: AnalyticsCacheOwner,
  stillCurrent: () => boolean = () => true,
): Promise<void> {
  if (owner === null) return
  if (readOwner() !== owner) {
    // Nobody's from here until the marker goes up, so nothing gets filed under
    // the last owner meanwhile. Before any await.
    releaseOfflineData()
    forgetStoredCopies()
    if (!(await controllerKeepsNoAccountData())) {
      // An older worker hands its cached answers out on a network blip.
      let bound: ReturnType<typeof setTimeout> | undefined
      await Promise.race([
        forgetCachedResponses(false),
        new Promise<void>((resolve) => {
          bound = setTimeout(resolve, SWEEP_WAIT_MS)
        }),
      ])
      clearTimeout(bound)
    }
  }
  // Whatever ended this claim gets to decide the marker, not us.
  if (!stillCurrent()) return
  try {
    localStorage.setItem(OWNER_KEY, owner)
  } catch {
    // No marker means the next claim wipes again, which is the safe side.
  }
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
