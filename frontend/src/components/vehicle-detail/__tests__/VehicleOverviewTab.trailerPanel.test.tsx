import { describe, it, expect, vi } from 'vitest'
import { screen, fireEvent } from '@testing-library/react'
import { render } from '../../../__tests__/test-utils'
import type { Vehicle } from '../../../types/vehicle'

// The tab reads unit and currency prefs through useAuth, same mock as VehicleOverviewTab.test.tsx.
vi.mock('../../../contexts/AuthContext', () => ({
  useAuth: () => ({ user: null, isAuthenticated: false, defaultUnitPrefs: null }),
}))

const fresh = vi.hoisted(() => ({ vin: '4EZFD3821P6080615', effective_wheel_layout: 'trailer_triple' }))

// The panel's own save and refetch are pinned in TrailerTowPanel.test.tsx. This
// stub only stands in for "the panel handed a refetched vehicle up".
vi.mock('../TrailerTowPanel', () => ({
  default: (p: { onVehicleUpdated?: (v: unknown) => void }) => (
    <button onClick={() => p.onVehicleUpdated?.(fresh)}>trailer-save</button>
  ),
}))

// The other panels load on mount and have nothing to do with this wire.
vi.mock('../../TransferHistorySection', () => ({ default: () => null }))
vi.mock('../VehicleCompliancePanel', () => ({ default: () => null }))
vi.mock('../VehicleSpecsPanel', () => ({ default: () => null }))
vi.mock('../GarageAssistantPanel', () => ({ default: () => null }))

import VehicleOverviewTab from '../VehicleOverviewTab'

const trailer = {
  vin: '4EZFD3821P6080615',
  nickname: 'KZ-Durango',
  vehicle_type: 'FifthWheel',
  usage_unit: 'distance',
  secondary_usage_enabled: false,
  effective_wheel_layout: 'trailer_tandem',
} as unknown as Vehicle

describe('VehicleOverviewTab, the trailer panel', () => {
  it('passes onVehicleUpdated to the trailer panel', () => {
    // Without this the panel's refetch goes nowhere and the Tires and Brakes tabs keep the old layout.
    const onVehicleUpdated = vi.fn()
    render(
      <VehicleOverviewTab
        vin={trailer.vin}
        vehicle={trailer}
        lastLocation={null}
        onVehicleUpdated={onVehicleUpdated}
      />,
    )

    fireEvent.click(screen.getByText('trailer-save'))

    expect(onVehicleUpdated).toHaveBeenCalledTimes(1)
    expect(onVehicleUpdated).toHaveBeenCalledWith(fresh)
  })
})
