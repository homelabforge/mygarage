import { afterEach, describe, expect, it } from 'vitest'
import { readCachedAnalytics, readCachedGarageAnalytics, rememberAnalytics, rememberGarageAnalytics } from '../analyticsCache'
import type { GarageAnalytics, VehicleAnalytics } from '../../types/analytics'

// Whose offline copies these are (utils/offlineData.ts).
const MARKER = 'offline-data-owner'
const analytics = { vin: 'V1' } as unknown as VehicleAnalytics
const garage = { total_vehicles: 2 } as unknown as GarageAnalytics

afterEach(() => {
  localStorage.clear()
})

describe('analyticsCache', () => {
  // Preservation: 983fdd2b already files by owner.
  it('files by owner and hands back only that owner its copy', () => {
    localStorage.setItem(MARKER, '1')
    rememberAnalytics('1', 'V1', analytics)
    rememberGarageAnalytics('1', garage)

    expect(readCachedAnalytics('1', 'V1')).toEqual(analytics)
    expect(readCachedAnalytics('2', 'V1')).toBeNull()
    expect(readCachedGarageAnalytics('1')).toEqual(garage)
    expect(readCachedGarageAnalytics('2')).toBeNull()
  })

  // #332: a tab still showing A could file an answer the server gave for
  // another account's cookie. Once the marker's moved, nothing goes under A.
  it('files nothing while the marker names someone else, or nobody', () => {
    localStorage.setItem(MARKER, '2')
    rememberAnalytics('1', 'V1', analytics)
    rememberGarageAnalytics('1', garage)
    localStorage.removeItem(MARKER)
    rememberAnalytics('1', 'V1', analytics)
    rememberGarageAnalytics('1', garage)

    // red (983fdd2b)
    expect(Object.keys(localStorage).filter((key) => key.includes('analytics-cache'))).toEqual([])
  })
})
