/**
 * The no-amount message names the box the user has to check, which reads
 * "Missed Charging Session" on an EV and "Missed Fill-up" on anything else.
 * Real English here, since the global mock drops the filled-in label.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, waitFor, fireEvent } from '@testing-library/react'
import { render } from '../../__tests__/test-utils'
import type { Vehicle } from '../../types/vehicle'

vi.mock('react-i18next', async () => (await import('@/__tests__/i18nEn')).reactI18nextEn())

const mockedApiGet = vi.fn()
const mockedApiPost = vi.fn().mockResolvedValue({ data: {} })
vi.mock('../../services/api', () => ({
  default: {
    get: (...args: unknown[]) => mockedApiGet(...args),
    post: (...args: unknown[]) => mockedApiPost(...args),
    put: vi.fn().mockResolvedValue({ data: {} }),
  },
}))
vi.mock('../../hooks/useUnitPreference', async () => {
  const { METRIC_UNITS } = await import('@/__tests__/factories')
  const unitPreference = () => ({ system: 'metric', showBoth: false, units: METRIC_UNITS })
  return { useUnitPreference: unitPreference, useAccountUnitPreference: unitPreference }
})
vi.mock('../../contexts/AuthContext', () => ({ useAuth: () => ({ user: null }) }))
vi.mock('../../hooks/useTimeFormat', () => ({ useTimeFormat: () => ({ timeFormat: '24h' }) }))

import FuelRecordForm from '../FuelRecordForm'

const vehicle = (fuel_type: string): Vehicle =>
  ({
    vin: 'TEST12345678901234', nickname: 'Test', vehicle_type: 'Car', year: 2024,
    created_at: '2024-01-15T00:00:00Z', archived_visible: true, fuel_type,
  }) as Vehicle
const control = (id: string): HTMLInputElement | null => document.getElementById(id) as HTMLInputElement | null
const drawerForm = (): HTMLFormElement => screen.getByRole('dialog').querySelector('form') as HTMLFormElement

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
})

describe.each([
  ['gasoline', 'Enter the amount, or check "Missed Fill-up"'],
  ['electric', 'Enter the amount, or check "Missed Charging Session"'],
])('a %s fill-up with no amount', (fuelType, expected) => {
  it('names the missed box the form shows', async () => {
    mockedApiGet.mockImplementation((url: string) =>
      Promise.resolve({ data: String(url).includes('/fuel') ? { records: [] } : vehicle(fuelType) })
    )
    render(<FuelRecordForm vin="TEST12345678901234" onClose={vi.fn()} onSuccess={vi.fn()} />)
    await waitFor(() => expect(control('odometer_km')).not.toBeNull())
    fireEvent.change(control('date')!, { target: { value: '2026-03-01' } })
    fireEvent.change(control('odometer_km')!, { target: { value: '72420' } })
    fireEvent.submit(drawerForm())

    expect(await screen.findByText(expected)).toBeInTheDocument()
    expect(mockedApiPost).not.toHaveBeenCalled()
  })
})
