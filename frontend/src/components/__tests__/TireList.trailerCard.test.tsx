/**
 * A trailer's tire cards, in the English a person reads.
 *
 * A trailer has no odometer (`tracks_distance` and `tracks_hours` both false),
 * so there's no distance on a tire and no wear estimate to give. The cards
 * leave those rows out rather than fill them with "no odometer", and never
 * ask for a minimum to project wear. Tread and replace now stay. A car's
 * cards are as they were.
 */
import { describe, expect, it, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'

import { FOUR_LAYOUT } from '../../__tests__/factories'

vi.mock('react-i18next', async () => (await import('@/__tests__/i18nEn')).reactI18nextEn())

const useTiresMock = vi.fn()
const noop = () => ({ mutate: vi.fn(), isPending: false })

vi.mock('../../hooks/queries/useTires', () => ({
  useTires: () => useTiresMock(),
  useCreateTire: () => noop(),
  useCreateAndMountTire: () => noop(),
  useUpdateTire: () => noop(),
  useMountTire: () => noop(),
  useDismountTire: () => noop(),
  useRestoreTire: () => noop(),
  useRetireTire: () => noop(),
  useRotateTires: () => noop(),
  useAddTireReading: () => noop(),
  useDeleteTire: () => noop(),
  useDeleteTireReading: () => noop(),
  useTireSets: () => ({ data: { sets: [], total: 0 }, isLoading: false, error: null }),
  useCreateTireSet: () => noop(),
  useImportTiresCSV: () => ({ mutate: vi.fn(), isPending: false }),
  useUpdateTireSet: () => noop(),
  useDeleteTireSet: () => noop(),
  useMountTireSet: () => noop(),
}))

vi.mock('../../hooks/queries/useOdometerRecords', () => ({
  useNearestOdometer: () => ({ data: undefined, isSuccess: false }),
}))

vi.mock('@tanstack/react-query', () => ({
  useQueryClient: () => ({ invalidateQueries: vi.fn() }),
}))

vi.mock('../../hooks/useUnitPreference', async () => {
  const { METRIC_UNITS: units } = await import('../../__tests__/factories')
  const unitPreference = () => ({ system: 'metric', showBoth: false, gallonStandard: 'us', units })
  return { useUnitPreference: unitPreference, useAccountUnitPreference: unitPreference }
})

import TireList from '../TireList'
import { withConfirm } from '../../__tests__/confirmHelpers'

const VIN = '1HGCM82633A004352'

const TRAILER = {
  positions: ['SL', 'SR', 'SPARE'],
  rotates: false,
  wheel_layout: 'trailer_single',
  usage_axis: 'distance',
  tracks_distance: false,
  tracks_hours: false,
}
const CAR = { ...FOUR_LAYOUT, usage_axis: 'distance', tracks_distance: true, tracks_hours: false }

const OPEN = {
  id: 21,
  position: 'SL',
  mounted_on: '2026-05-02',
  dismounted_on: null,
  mounted_odometer_km: null,
  dismounted_odometer_km: null,
  mounted_hours: null,
  dismounted_hours: null,
  is_assumed: false,
  observed_active_on: null,
  notes: null,
}

const tire = (overrides: Record<string, unknown> = {}) => ({
  id: 1,
  vin: VIN,
  position: 'SL',
  brand: 'Carlisle',
  model_name: null,
  size: null,
  dot_code: null,
  tread_depth_mm: '7.50',
  pressure_kpa: '240.00',
  min_tread_mm: '3.00',
  notes: null,
  below_threshold: false,
  projected_km_remaining: null,
  projected_wear_date: null,
  usage_axis: 'distance',
  wear_status: 'usage_not_tracked',
  distance_status: 'usage_not_tracked',
  blocking_period_ids: [],
  history_faults: [],
  readings: [],
  mount_periods: [OPEN],
  retired_on: null,
  ...overrides,
})

const show = (tires: unknown[], layout: Record<string, unknown> = TRAILER): void => {
  useTiresMock.mockReturnValue({ data: { tires, total: tires.length, ...layout }, isLoading: false, error: null })
  render(<TireList vin={VIN} />, { wrapper: withConfirm })
}
const row = (label: string): string | null | undefined => screen.getByText(label).nextElementSibling?.textContent

const NOTHING_ABOUT_DISTANCE = [
  'Wear Estimate',
  'Distance on tire',
  'No odometer on a trailer, so no wear estimate',
  'No odometer on a trailer',
  'Set a minimum tread to project wear',
]
const expectNoDistanceOrProjection = (): void => {
  for (const text of NOTHING_ABOUT_DISTANCE) expect(screen.queryAllByText(text)).toHaveLength(0)
}

describe("a trailer's tire cards", () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('a mounted tire has no wear estimate or distance row, and keeps its tread', () => {
    show([tire()])
    expectNoDistanceOrProjection()
    expect(row('Tread')).toBe('7.50 mm')
  })

  it('a tire with its minimum cleared never asks for one to project wear', () => {
    show([tire({ min_tread_mm: null, wear_status: 'no_minimum_set' })])
    expectNoDistanceOrProjection()
    expect(row('Tread')).toBe('7.50 mm')
  })

  it('a worn tire still says replace now', () => {
    show([
      tire({
        tread_depth_mm: '2.50',
        below_threshold: true,
        wear_status: 'at_or_below_minimum',
        distance_status: 'no_periods',
        mount_periods: [],
      }),
    ])
    expect(row('Wear Estimate')).toBe('Replace now')
    expect(screen.getByText('Low Tread')).toBeInTheDocument()
    expect(screen.queryByText('Distance on tire')).toBeNull()
  })

  it('a stored or retired tire has no distance row either', () => {
    show([
      tire({ id: 2, position: null, mount_periods: [{ ...OPEN, dismounted_on: '2026-09-01' }] }),
      tire({
        id: 3,
        position: null,
        retired_on: '2026-10-01',
        mount_periods: [{ ...OPEN, id: 22, dismounted_on: '2026-10-01' }],
      }),
    ])
    fireEvent.click(screen.getByLabelText('Show retired'))
    expect(screen.getByText('Retired')).toBeInTheDocument()
    expect(screen.getAllByText('Tread')).toHaveLength(2)
    expectNoDistanceOrProjection()
  })

  it("a car's card keeps both rows, as it always has", () => {
    // Guard for the anti-goal: the rows follow the tracking flags, not the status.
    show(
      [
        tire({
          position: 'FL',
          wear_status: 'no_minimum_set',
          distance_status: 'no_periods',
          mount_periods: [],
        }),
      ],
      CAR,
    )
    expect(row('Wear Estimate')).toBe('Set a minimum tread to project wear')
    expect(row('Distance on tire')).toBe('Not recorded yet')
  })
})
