/**
 * The offline copy of a vehicle that VehicleDetail reads when the network is
 * down. Written on every load AND on every save (#172): a save that changed
 * the vehicle's odometer unit must not leave an offline visit, or the
 * analytics page's fallback, reading entry fields in the old unit.
 *
 * Filed per account (#332): a VIN-only key was read by whoever signed in next.
 * Older VIN-only copies are never read, and the next sign-in drops them.
 */
import type { Vehicle } from '../types/vehicle'
import type { AnalyticsCacheOwner } from './analyticsCache'
import { ownsOfflineData } from './offlineData'

const keyFor = (owner: string, vin: string): string => `vehicle-cache-${owner}-${vin}`

// Bump this when Vehicle gains a field the page can't do without. An older
// copy then reads as missing instead of half a vehicle (#272: a pre-upgrade
// copy has no wheel layout).
const CACHE_VERSION = 2

interface CachedVehicle {
  version?: number
  timestamp?: number
  data?: Vehicle
}

/**
 * Store the vehicle as the owner's offline copy for `vin`. Only while the
 * marker still names the owner: an answer that lands after someone else
 * signed in, here or in another tab, may be theirs.
 *
 * @param owner From the context's `offlineOwner`; null stores nothing.
 * @param vin The VIN as the route spells it (the key VehicleDetail reads).
 * @param vehicle The vehicle to remember.
 */
export function rememberVehicle(owner: AnalyticsCacheOwner, vin: string, vehicle: Vehicle): void {
  if (!ownsOfflineData(owner)) return
  try {
    localStorage.setItem(keyFor(owner as string, vin), JSON.stringify({ version: CACHE_VERSION, timestamp: Date.now(), data: vehicle }))
  } catch {
    // Storage full or blocked: the cache is a convenience, never required.
  }
}

/**
 * The owner's offline copy for `vin`, or null when there is none, it is
 * unreadable, or an older build wrote it.
 *
 * @param owner From the context's `offlineOwner`; null finds nothing.
 * @param vin The VIN as the route spells it.
 * @returns The cached vehicle, or null.
 */
export function readCachedVehicle(owner: AnalyticsCacheOwner, vin: string): Vehicle | null {
  if (owner === null) return null
  try {
    const raw = localStorage.getItem(keyFor(owner, vin))
    if (!raw) return null
    const cached = JSON.parse(raw) as CachedVehicle
    return cached.version === CACHE_VERSION ? (cached.data ?? null) : null
  } catch {
    return null
  }
}

/**
 * Drop the owner's offline copy for `vin`.
 *
 * @param owner From the context's `offlineOwner`; null drops nothing.
 * @param vin The VIN as the route spells it.
 */
export function forgetCachedVehicle(owner: AnalyticsCacheOwner, vin: string): void {
  if (owner === null) return
  try {
    localStorage.removeItem(keyFor(owner, vin))
  } catch {
    // Nothing to do.
  }
}
