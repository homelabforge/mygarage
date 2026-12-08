/**
 * The history drawer on a trailer, which reads neither an odometer nor an hour
 * meter: a bound with nothing saved is its date alone, and a figure saved back
 * when it was a car or a tractor is history, so it stays. Real English here,
 * since the global mock drops the values a bound is built from.
 */
import { describe, expect, it, vi } from 'vitest'
import { render, screen, within } from '@testing-library/react'

vi.mock('react-i18next', async () => (await import('@/__tests__/i18nEn')).reactI18nextEn({ strict: true }))

vi.mock('../../../hooks/queries/useTires', () => ({
  useDeleteTireReading: () => ({ mutate: vi.fn(), isPending: false }),
}))

vi.mock('../../../hooks/useUnitPreference', () => ({
  useUnitPreference: () => ({
    system: 'metric',
    showBoth: false,
    gallonStandard: 'us',
    units: {
      consumption: 'l_100km',
      distance: 'km',
      length: 'm',
      mass: 'kg',
      pressure: 'kpa',
      secondary_gallon: 'us',
      speed: 'kmh',
      temperature: 'c',
      torque: 'nm',
      tread: 'mm',
      volume: 'L',
    },
  }),
}))

import TireHistoryDrawer from '../TireHistoryDrawer'
import { withConfirm } from '../../../__tests__/confirmHelpers'
import { formatDateForDisplay } from '../../../utils/dateUtils'

const VIN = '1HGCM82633A004352'
const labelFor = (p: string | null | undefined) => (p == null ? 'stored' : `pos-${p}`)
const day = (iso: string): string => formatDateForDisplay(iso)

const period = (id: number, overrides: Record<string, unknown>) => ({
  id,
  position: 'FL',
  mounted_on: '2026-01-15',
  dismounted_on: null,
  mounted_odometer_km: null,
  dismounted_odometer_km: null,
  mounted_hours: null,
  dismounted_hours: null,
  is_assumed: false,
  observed_active_on: null,
  notes: null,
  ...overrides,
})
const tire = (overrides: Record<string, unknown> = {}) => ({
  id: 9,
  vin: VIN,
  position: 'FL',
  brand: 'Nokian',
  min_tread_mm: '2.0',
  below_threshold: false,
  installed_date: null,
  blocking_period_ids: [],
  mount_periods: [],
  readings: [],
  created_at: '2026-01-01T00:00:00',
  ...overrides,
})

const drawer = () => within(screen.getByRole('dialog'))
const show = (shown: ReturnType<typeof tire>, tracks = { tracksDistance: false, tracksHours: false }): void => {
  render(
    <TireHistoryDrawer tire={shown as never} open onClose={vi.fn()} onEditPeriod={vi.fn()} onEditReading={vi.fn()} onAddPeriod={vi.fn()} labelFor={labelFor} vin={VIN} {...tracks} />,
    { wrapper: withConfirm },
  )
}

describe('TireHistoryDrawer on a trailer', () => {
  it('a period without an odometer shows its date alone', () => {
    const closed = period(1, { mounted_on: '2026-03-01', dismounted_on: '2026-04-01' })
    const current = period(2, { mounted_on: '2026-04-02' })
    show(tire({ installed_date: '2026-03-01', mount_periods: [closed, current] }))
    expect(within(drawer().getByTestId('period-1')).getByText(`${day('2026-03-01')} to ${day('2026-04-01')}`)).toBeInTheDocument()
    expect(within(drawer().getByTestId('period-2')).getByText(`since ${day('2026-04-02')}`)).toBeInTheDocument()
    expect(drawer().getByText(`First installed ${day('2026-03-01')}`)).toBeInTheDocument()
    expect(drawer().queryByText(/@|unknown/)).toBeNull()
  })

  it('a period from back when it was a car keeps its odometer', () => {
    // That reading is history, so it stays. Only a missing one goes quiet.
    show(tire({ installed_date: '2026-01-15', mount_periods: [period(2, { mounted_odometer_km: '30000.00' })] }))
    expect(drawer().getByText(`since ${day('2026-01-15')} @ 30,000 km`)).toBeInTheDocument()
    expect(drawer().getByText(`First installed ${day('2026-01-15')} @ 30,000 km`)).toBeInTheDocument()
  })

  it('a period from back when it was a tractor keeps its hours and asks for no odometer', () => {
    show(tire({ mount_periods: [period(2, { mounted_hours: '120.0' })] }))
    expect(drawer().getByText(`since ${day('2026-01-15')} @ 120.0 hr`)).toBeInTheDocument()
    expect(drawer().queryByText(/odometer/i)).toBeNull()
  })

  it('a car still says which bound is unknown', () => {
    // Guard, passes before the change: only a vehicle with nothing to read goes quiet.
    show(tire({ installed_date: '2026-04-02', mount_periods: [period(2, { mounted_on: '2026-04-02' })] }), { tracksDistance: true, tracksHours: false })
    expect(drawer().getByText(`since ${day('2026-04-02')} @ odometer unknown`)).toBeInTheDocument()
    expect(drawer().getByText(`First installed ${day('2026-04-02')} @ odometer unknown`)).toBeInTheDocument()
  })
})
