/**
 * Quick Entry's brake log is the Brakes tab's own drawer, so a trailer gets
 * its own corners there too, never a car's four, and a trailer with no braked
 * axle is told so instead of getting an empty form.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, within } from '@testing-library/react'

const h = vi.hoisted(() => ({ query: {} as Record<string, unknown> }))
const logMock = vi.fn()

vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
vi.mock('../../../hooks/queries/useBrakes', () => ({
  useBrakes: () => h.query,
  useLogBrakeMeasurements: () => ({ mutate: logMock, isPending: false }),
}))
vi.mock('../../../hooks/queries/useOdometerRecords', () => ({
  useNearestOdometer: () => ({ data: undefined, isSuccess: false }),
}))
vi.mock('../../../hooks/queries/useHoursRecords', () => ({
  useNearestHours: () => ({ data: undefined, isSuccess: false }),
}))
vi.mock('../../../hooks/useUnitPreference', async () => {
  const { METRIC_UNITS: units } = await import('../../../__tests__/factories')
  const unitPreference = () => ({ system: 'metric', showBoth: false, gallonStandard: 'us', units })
  return { useUnitPreference: unitPreference, useAccountUnitPreference: unitPreference }
})

import QuickBrakeLog from '../QuickBrakeLog'
import { brakeCorner, brakeOverview, type BrakeAxle, type BrakeOverview } from '../../../__tests__/factories'

const VIN = '4EZFD3821P6080615'

const axle = (name: BrakeAxle['axle'], brake_type: BrakeAxle['brake_type']): BrakeAxle => ({
  axle: name,
  brake_type,
  min_thickness_mm: '1.50',
  new_thickness_mm: '5.00',
  configured: true,
  due_soon_mm: '2.38',
})
const loaded = (data: BrakeOverview): void => {
  h.query = { data, error: null, isError: false, isFetching: false }
}

beforeEach(() => {
  logMock.mockReset()
})

describe('Quick Entry brake log on a trailer', () => {
  it("logs a single axle trailer's two corners, not a car's four", () => {
    loaded(
      brakeOverview({
        wheel_layout: 'trailer_single',
        no_brakes_allowed: true,
        tracks_distance: false,
        axles: [axle('single', 'drum')],
        corners: (['SL', 'SR'] as const).map((p) => brakeCorner(p, { axle: 'single', brake_type: 'drum' })),
      })
    )
    render(<QuickBrakeLog vin={VIN} onClose={vi.fn()} />)

    for (const p of ['SL', 'SR']) expect(document.getElementById(`brake-log-${p}-shoe_mm`)).not.toBeNull()
    for (const p of ['FL', 'FR', 'RL', 'RR']) {
      for (const name of ['inner_pad_mm', 'shoe_mm']) expect(document.getElementById(`brake-log-${p}-${name}`)).toBeNull()
    }
    // A trailer has no odometer to ask for.
    expect(document.getElementById('brake-log-odometer')).toBeNull()

    fireEvent.change(document.getElementById('brake-log-date') as HTMLInputElement, { target: { value: '2026-10-01' } })
    fireEvent.change(document.getElementById('brake-log-SR-shoe_mm') as HTMLInputElement, { target: { value: '3.2' } })
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'common:save' }))
    expect(logMock).toHaveBeenCalledTimes(1)
    expect(logMock.mock.calls[0][0]).toEqual({ recorded_at: '2026-10-01', corners: [{ position: 'SR', shoe_mm: 3.2 }] })
  })

  it('explains a trailer with no braked axle', () => {
    loaded(
      brakeOverview({
        wheel_layout: 'trailer_tandem',
        no_brakes_allowed: true,
        tracks_distance: false,
        axles: [axle('front', 'none'), axle('rear', 'none')],
        corners: [],
      })
    )
    render(<QuickBrakeLog vin={VIN} onClose={vi.fn()} />)

    expect(within(screen.getByRole('dialog')).getByText('brakes.noBrakedAxle')).toBeInTheDocument()
    expect(document.getElementById('brake-log-date')).toBeNull()
  })
})
