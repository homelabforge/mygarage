import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import { forgetCachedVehicle, readCachedVehicle, rememberVehicle } from '../vehicleCache'
import type { Vehicle } from '../../types/vehicle'

const VIN = 'CACHE1234567890AB'
// Whose offline copies these are (utils/offlineData.ts).
const MARKER = 'offline-data-owner'

const vehicle = {
  vin: VIN,
  nickname: 'Cached',
  vehicle_type: 'Motorcycle',
  wheel_layout: null,
  effective_wheel_layout: 'two',
  default_wheel_layout: 'two',
} as unknown as Vehicle

beforeEach(() => {
  localStorage.setItem(MARKER, '1')
})

afterEach(() => {
  localStorage.clear()
})

describe('vehicleCache', () => {
  it('hands back what it remembered', () => {
    rememberVehicle('1', VIN, vehicle)
    expect(readCachedVehicle('1', VIN)?.effective_wheel_layout).toBe('two')
  })

  // #332: a VIN-only key was read by whoever signed in next.
  it("files the copy under the owner, and another owner doesn't see it", () => {
    rememberVehicle('1', VIN, vehicle)

    // red (983fdd2b)
    expect(localStorage.getItem(`vehicle-cache-1-${VIN}`)).not.toBeNull()
    expect(readCachedVehicle('2', VIN)).toBeNull()
  })

  // #332: an answer for A that lands after the marker moved goes nowhere.
  it('files nothing while the marker names someone else, or nobody', () => {
    localStorage.setItem(MARKER, '2')
    rememberVehicle('1', VIN, vehicle)
    localStorage.removeItem(MARKER)
    rememberVehicle('1', VIN, vehicle)

    // red (983fdd2b)
    expect(Object.keys(localStorage).filter((key) => key.startsWith('vehicle-cache-'))).toEqual([])
  })

  it('files and finds nothing with nobody to file under', () => {
    rememberVehicle(null, VIN, vehicle)
    expect(Object.keys(localStorage).filter((key) => key.startsWith('vehicle-cache-'))).toEqual([])
    expect(readCachedVehicle(null, VIN)).toBeNull()
  })

  // Green on 983fdd2b by accident (its reader takes the owner for the VIN);
  // VehicleDetail's offline test is the one that's red there.
  it('never reads a copy an older build filed under the VIN alone', () => {
    localStorage.setItem(`vehicle-cache-${VIN}`, JSON.stringify({ version: 2, timestamp: Date.now(), data: vehicle }))
    expect(readCachedVehicle('1', VIN)).toBeNull()
  })

  // Preservation.
  it('does not serve a copy written before wheel layouts', () => {
    // What a pre-#272 build wrote: no version and no layout fields, so the
    // Details drawer would render "Automatic: " off it.
    localStorage.setItem(
      `vehicle-cache-1-${VIN}`,
      JSON.stringify({ timestamp: Date.now(), data: { vin: VIN, nickname: 'Old', vehicle_type: 'Car' } }),
    )
    expect(readCachedVehicle('1', VIN)).toBeNull()
  })

  // Preservation.
  it('forgets a copy', () => {
    rememberVehicle('1', VIN, vehicle)
    forgetCachedVehicle('1', VIN)
    expect(readCachedVehicle('1', VIN)).toBeNull()
  })
})
