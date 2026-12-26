import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, render, screen, within, waitFor, fireEvent } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { FuelRecord, TankEthanolReading } from '../../types/fuel'

// Query hooks + api mocked so this stays a unit test (no QueryClient/network).
const useFuelRecordsMock = vi.fn()
const useDeleteFuelRecordMock = vi.fn()
const useImportFuelCSVMock = vi.fn()
const useUpdateFuelRecordMock = vi.fn()
const useTankEthanolSuggestionsMock = vi.fn()
const apiGetMock = vi.fn()
const apiPostMock = vi.fn()
const apiPutMock = vi.fn()
const deleteMutate = vi.fn()
const updateMutateAsync = vi.fn()

vi.mock('../../hooks/queries/useFuelRecords', () => ({
  useFuelRecords: () => useFuelRecordsMock(),
  useDeleteFuelRecord: () => useDeleteFuelRecordMock(),
  // The vin is forwarded so the import cases can hand this to the real hook.
  useImportFuelCSV: (vin: string) => useImportFuelCSVMock(vin),
  // The vin is forwarded so the chip race case can hand this to the real hook.
  useUpdateFuelRecord: (vin: string) => useUpdateFuelRecordMock(vin),
  // All three arguments, so a chip case can see which ids it asked about and whether it asked.
  useTankEthanolSuggestions: (vin: string, ids: number[], enabled: boolean) =>
    useTankEthanolSuggestionsMock(vin, ids, enabled),
  // The list's hold on a saving row ends once this settles; FuelTab.tankEthanolChip.test.tsx runs the real one.
  useShowSavedFuelRecord: () => () => Promise.resolve(),
}))
vi.mock('../../services/api', () => ({
  default: {
    get: (...a: unknown[]) => apiGetMock(...a),
    post: (...a: unknown[]) => apiPostMock(...a),
    put: (...a: unknown[]) => apiPutMock(...a),
  },
}))
// Mutable so the unit-aware volume-header test (B7) can toggle metric/imperial;
// every other test leaves it at the metric default set in beforeEach.
const unitPrefMock = vi.hoisted(() => ({
  system: 'metric' as 'metric' | 'imperial',
  showBoth: false,
  // Set to pin an exact resolved set (a `gal_uk` user, say); left null the set
  // follows `system`, the way the real hook derives both on one rung.
  units: null as null | import('@/types/units').UnitSet,
  // The ACCOUNT's set when it differs from the scoped one: a vehicle with its
  // own odometer unit (#172). Left null, the account is the scoped set.
  accountUnits: null as null | import('@/types/units').UnitSet,
}))
vi.mock('../../hooks/useUnitPreference', async () => {
  const { IMPERIAL_UNITS, METRIC_UNITS } = await import('@/__tests__/factories')
  const scoped = () =>
    unitPrefMock.units ?? (unitPrefMock.system === 'imperial' ? IMPERIAL_UNITS : METRIC_UNITS)
  return {
    useUnitPreference: () => ({
      system: unitPrefMock.system,
      showBoth: unitPrefMock.showBoth,
      units: scoped(),
    }),
    useAccountUnitPreference: () => ({
      system: unitPrefMock.system,
      showBoth: unitPrefMock.showBoth,
      units: unitPrefMock.accountUnits ?? scoped(),
    }),
  }
})
// LOCAL i18n mock (same pattern as the plan's DEF/Propane B5 fix — see
// task-3-review.md Important #1): the GLOBAL setup.ts mock is `t: (key) => key`,
// which discards interpolation args, so `t('fuelList.volumeUnit', { unit })` renders
// the identical string regardless of unit — a header test against it can't tell L
// from gal, or from a dropped {{unit}} entirely. This override retains `options.unit`
// for the volume-header assertions below and is otherwise behaviour-identical to the
// global mock (bare key, no unit) so the other 11 tests in this file stay green.
vi.mock('react-i18next', async () => {
  // The tank ethanol keys read the shipped English, so a chip case sees "E40 from
  // LiveLink" and the toast's real action phrase rather than a key.
  const { enT } = await import('@/__tests__/i18nEn')
  const en = enT('vehicles', { strict: true })
  return {
    useTranslation: () => ({
      // `value` as well as `unit`: fix round 1 routed the volume-total and
      // avg-cost captions through `t()` with an interpolated NUMBER, and a mock
      // that dropped it would render the same key for 10.4 gal and 47.3 L.
      // `format` for the import options drawer's title, so a dropped or wrong
      // format name shows. `message` (with `errors`) for the import error toast,
      // which wraps the summary line and the row errors in one key. `warnings`
      // stands in when there are no errors, for the import warnings toast.
      t: (
        key: string,
        options?: {
          unit?: string
          value?: string
          format?: string
          message?: string
          errors?: string | number
          warnings?: string
          count?: number
          fuel?: string
          volume?: string
          pct?: number | null
        },
      ) => {
        // The import lists' separator reads as the English it ships as.
        if (key === 'vehicles:detail.misc.importClauseSeparator') return ', '
        // The fuel line badges read the shipped English too.
        if (key.startsWith('fuelList.tankEthanol') || key.startsWith('fuelList.line')) return en(key, options)
        if (options?.message !== undefined) {
          return `${key} (${options.message} | ${options.errors ?? options.warnings})`
        }
        // count too, so the import lists' "+N more" shows its N.
        const echoed = options?.unit ?? options?.value ?? options?.format ?? options?.count
        return echoed !== undefined ? `${key} (${echoed})` : key
      },
      i18n: { language: 'en', changeLanguage: () => Promise.resolve() },
    }),
    Trans: ({ children }: { children: React.ReactNode }) => children,
    initReactI18next: { type: '3rdParty', init: () => {} },
  }
})
// NOTE: the component imports formatCurrency from utils/formatUtils (NOT from this
// hook), so the REAL formatter runs: formatCurrency(43.75) → "$43.75" and
// formatCurrency(0) → "-" (NEVER "$0.00"). Assertions use the real output; the old
// plan's `getAllByText('$0.00')` was a dead assertion — that string is never rendered.
// Mutable so the rate-digits tests can read the list in yen.
const currencyMock = vi.hoisted(() => ({ code: 'USD' }))
vi.mock('../../hooks/useCurrencyPreference', () => ({
  useCurrencyPreference: () => ({ currencyCode: currencyMock.code, locale: 'en-US' }),
}))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

import { toast } from 'sonner'
import { IMPERIAL_UNITS, METRIC_UNITS, UK_IMPERIAL_UNITS } from '../../__tests__/factories'
import vehiclesEn from '../../locales/en/vehicles.json'
import { binarySystemFor } from '../../types/units'
import FuelRecordList from '../FuelRecordList'
import { answerConfirm, withConfirm } from '../../__tests__/confirmHelpers'
import { installDownloadStubs } from '../../__tests__/downloadStubs'

const record: FuelRecord = {
  id: 1,
  vin: 'TEST12345678901234',
  date: '2026-03-01',
  odometer_km: '80467',
  liters: '47.318',
  propane_liters: null,
  price_per_unit: '0.925',
  price_basis: 'per_volume',
  cost: '43.75',
  l_per_100km: '7.200',        // DISTINCT from the tile average (8.5) → no ambiguous /8.5/ match
  is_full_tank: true,
  is_hauling: true,
  notes: 'topped off',
  lines: [] as FuelRecord['lines'],
} as FuelRecord

const onAddClick = vi.fn()
const onEditClick = vi.fn()
const DEFAULT_PROPS = { vin: 'TEST12345678901234', onAddClick, onEditClick }

// The DataTable renders its caption as the table's accessible name, so this
// scopes every assertion to the row region — the whole point of B1/B2.
const table = () => screen.getByRole('table', { name: 'fuelList.tableCaption' })

beforeEach(() => {
  vi.clearAllMocks()
  unitPrefMock.system = 'metric'
  unitPrefMock.units = null
  unitPrefMock.accountUnits = null
  currencyMock.code = 'USD'
  useFuelRecordsMock.mockReturnValue({
    data: { records: [record], total: 1, average_l_per_100km: '8.5' },
    isLoading: false,
    error: null,
  })
  useDeleteFuelRecordMock.mockReturnValue({ mutate: deleteMutate, isPending: false, variables: undefined })
  useImportFuelCSVMock.mockReturnValue({ mutate: vi.fn(), isPending: false })
  useUpdateFuelRecordMock.mockReturnValue({ mutateAsync: updateMutateAsync, isPending: false, variables: undefined })
  updateMutateAsync.mockResolvedValue({})
  useTankEthanolSuggestionsMock.mockReturnValue(new Map())
  apiGetMock.mockResolvedValue({ data: { fuel_type: 'gasoline' } })
})

describe('FuelRecordList — row cells scoped to the named table', () => {
  it('renders the row economy badge and the row cost INSIDE the table (fails if the economy or cost column is dropped; scoping stops a summary tile from satisfying it)', async () => {
    render(<FuelRecordList {...DEFAULT_PROPS} />, { wrapper: withConfirm })
    await waitFor(() => expect(apiGetMock).toHaveBeenCalled())
    // real formatFuelEconomy(7.2,'metric') → "7.2 L/100km" — 7.2 appears only in the row badge
    expect(within(table()).getByText(/7\.2/)).toBeInTheDocument()
    // real formatCurrency(43.75) → "$43.75"; the Total-Spent tile also shows "$43.75"
    // but lives OUTSIDE the table, so scoping proves the row cost CELL renders.
    expect(within(table()).getByText(/43\.75/)).toBeInTheDocument()
  })

  it('uses the truthful generic price header, not a volume-only one (B8) (fails if the header reverts to a per-volume `fuelList.pricePerUnit`)', async () => {
    render(<FuelRecordList {...DEFAULT_PROPS} />, { wrapper: withConfirm })
    await waitFor(() => expect(apiGetMock).toHaveBeenCalled())
    expect(within(table()).getByRole('columnheader', { name: 'fuelList.unitPrice' })).toBeInTheDocument()
    expect(within(table()).queryByRole('columnheader', { name: 'fuelList.pricePerUnit' })).not.toBeInTheDocument()
  })

  it('renders a per-WEIGHT row price under that SAME generic header (B8) (fails if the per-weight value is dropped or the header is basis-specific)', async () => {
    const perWeight = { ...record, id: 2, price_basis: 'per_weight', price_per_unit: '1.850' } as FuelRecord
    useFuelRecordsMock.mockReturnValue({ data: { records: [perWeight], total: 1, average_l_per_100km: '8.5' }, isLoading: false, error: null })
    render(<FuelRecordList {...DEFAULT_PROPS} />, { wrapper: withConfirm })
    await waitFor(() => expect(apiGetMock).toHaveBeenCalled())
    // metric formatPricePerUnit(per_weight) passes the value through → "$1.85"
    expect(within(table()).getByText(/1\.85/)).toBeInTheDocument()
    expect(within(table()).getByRole('columnheader', { name: 'fuelList.unitPrice' })).toBeInTheDocument()
  })

  it('interpolates the SYSTEM volume unit into the header — L in metric, gal in imperial (fails if the impl omits {{unit}}, hardcodes one system, or reverts to a static key)', async () => {
    unitPrefMock.system = 'metric'
    const metric = render(<FuelRecordList {...DEFAULT_PROPS} />, { wrapper: withConfirm })
    await waitFor(() => expect(apiGetMock).toHaveBeenCalled())
    expect(within(table()).getByRole('columnheader', { name: 'fuelList.volumeUnit (L)' })).toBeInTheDocument()
    metric.unmount()

    unitPrefMock.system = 'imperial'
    render(<FuelRecordList {...DEFAULT_PROPS} />, { wrapper: withConfirm })
    await waitFor(() => expect(apiGetMock).toHaveBeenCalled())
    expect(within(table()).getByRole('columnheader', { name: 'fuelList.volumeUnit (gal)' })).toBeInTheDocument()
  })

  it('shows the Full-tank badge (true) and the towing badge (true) IN-table (fails if either status column is dropped)', async () => {
    render(<FuelRecordList {...DEFAULT_PROPS} />, { wrapper: withConfirm })
    await waitFor(() => expect(apiGetMock).toHaveBeenCalled())
    expect(within(table()).getByText('fuelList.full')).toBeInTheDocument()
    expect(within(table()).getByText('fuelList.towing')).toBeInTheDocument()
  })

  it('renders the FALSE status states — partial badge + no towing badge (fails if the false branch is missing or swapped)', async () => {
    const plain = { ...record, is_full_tank: false, is_hauling: false } as FuelRecord
    useFuelRecordsMock.mockReturnValue({ data: { records: [plain], total: 1, average_l_per_100km: '8.5' }, isLoading: false, error: null })
    render(<FuelRecordList {...DEFAULT_PROPS} />, { wrapper: withConfirm })
    await waitFor(() => expect(apiGetMock).toHaveBeenCalled())
    expect(within(table()).getByText('fuelList.partial')).toBeInTheDocument()
    expect(within(table()).queryByText('fuelList.full')).not.toBeInTheDocument()
    expect(within(table()).queryByText('fuelList.towing')).not.toBeInTheDocument()
  })
})

describe('FuelRecordList — row actions fire the real handlers', () => {
  it('clicking row Edit calls onEditClick with THE WHOLE record (fails if edit is unwired, passes the wrong row, or passes a truncated object)', async () => {
    render(<FuelRecordList {...DEFAULT_PROPS} />, { wrapper: withConfirm })
    await waitFor(() => expect(apiGetMock).toHaveBeenCalled())
    fireEvent.click(within(table()).getByRole('button', { name: 'common:edit' }))
    // Contract is onEditClick(record: FuelRecord) (FuelRecordList.tsx:17); the render passes the
    // row object straight through (onClick={() => onEditClick(r)}), and rows are a filtered (not
    // mapped) view of the fixture, so assert the FULL record. objectContaining({ id }) would have
    // survived a truncated { id: 1 } that opened an edit form missing every other field.
    expect(onEditClick).toHaveBeenCalledWith(record)
  })

  it('clicking row Delete (confirm accepted) calls the delete mutation with the record id (fails if delete is unwired or the confirm gate is dropped)', async () => {
    render(<FuelRecordList {...DEFAULT_PROPS} />, { wrapper: withConfirm })
    await waitFor(() => expect(apiGetMock).toHaveBeenCalled())
    fireEvent.click(within(table()).getByRole('button', { name: 'common:delete' }))
    await answerConfirm('confirm', 'fuelList.confirmDelete')
    expect(deleteMutate).toHaveBeenCalledWith(1, expect.anything())
  })

  it('shows a paperclip with the count', async () => {
    const bare = { ...record, attachment_count: 0 } as FuelRecord
    const withFiles = { ...record, id: 2, attachment_count: 2 } as FuelRecord
    useFuelRecordsMock.mockReturnValue({
      data: { records: [bare, withFiles], total: 2, average_l_per_100km: '8.5' },
      isLoading: false,
      error: null,
    })
    render(<FuelRecordList {...DEFAULT_PROPS} />, { wrapper: withConfirm })
    await waitFor(() => expect(apiGetMock).toHaveBeenCalled())

    // Only the row with something attached, and its count is the one it carries.
    expect(within(table()).getAllByRole('button', { name: /fuelList\.attachmentCount/ })).toHaveLength(1)
    const clip = within(table()).getByRole('button', { name: 'fuelList.attachmentCount (2)' })
    expect(clip).toHaveTextContent('2')
    fireEvent.click(clip)
    expect(onEditClick).toHaveBeenCalledWith(withFiles)
  })

  it('exposes row edit + delete by accessible NAME (not title alone) (fails if IconButton loses aria-label)', async () => {
    render(<FuelRecordList {...DEFAULT_PROPS} />, { wrapper: withConfirm })
    await waitFor(() => expect(apiGetMock).toHaveBeenCalled())
    expect(within(table()).getByRole('button', { name: 'common:edit' })).toBeInTheDocument()
    expect(within(table()).getByRole('button', { name: 'common:delete' })).toBeInTheDocument()
  })
})

describe('FuelRecordList — conditional propane column', () => {
  it('renders the propane column header ONLY for a propane vehicle (fails if the column is always- or never-shown)', async () => {
    apiGetMock.mockResolvedValue({ data: { fuel_type: 'propane' } })
    const propaneRec = { ...record, propane_liters: '39.750' } as FuelRecord
    useFuelRecordsMock.mockReturnValue({ data: { records: [propaneRec], total: 1, average_l_per_100km: null }, isLoading: false, error: null })
    render(<FuelRecordList {...DEFAULT_PROPS} />, { wrapper: withConfirm })
    // header appears only after the async vehicle fetch resolves → findByRole waits.
    // Also carries `{ unit }` (same as the volume header, B7) — the local i18n mock
    // now retains it, so the accessible name is the interpolated form (metric default: L).
    expect(await screen.findByRole('columnheader', { name: 'fuelList.propaneUnit (L)' })).toBeInTheDocument()
  })

  it('labels each octane with its own scale, and a legacy one without (B4)', async () => {
    const rows = [
      { ...record, id: 1, octane: 95, octane_scale: 'RON' },
      { ...record, id: 2, date: '2026-02-01', octane: 91, octane_scale: 'AKI' },
      { ...record, id: 3, date: '2026-01-01', octane: 89, octane_scale: null },
    ] as FuelRecord[]
    useFuelRecordsMock.mockReturnValue({ data: { records: rows, total: 3, average_l_per_100km: null }, isLoading: false, error: null })
    render(<FuelRecordList {...DEFAULT_PROPS} />, { wrapper: withConfirm })
    await waitFor(() => expect(apiGetMock).toHaveBeenCalled())
    expect(within(table()).getByText('95 RON')).toBeInTheDocument()
    expect(within(table()).getByText('91 AKI')).toBeInTheDocument()
    expect(within(table()).getByText('89')).toBeInTheDocument()
  })

  it('omits the propane column for a non-propane vehicle', async () => {
    render(<FuelRecordList {...DEFAULT_PROPS} />, { wrapper: withConfirm })
    await waitFor(() => expect(apiGetMock).toHaveBeenCalled())
    // The real header renders interpolated (`fuelList.propaneUnit (L)` via the file-local
    // {{unit}}-retaining mock), so an exact `name: 'fuelList.propaneUnit'` never matches and
    // would pass even if a bug made the column always-on. Regex matches the interpolated form,
    // so this now FAILS if the propane column ever renders for a non-propane vehicle.
    expect(screen.queryByRole('columnheader', { name: /fuelList\.propaneUnit/ })).not.toBeInTheDocument()
  })
})

describe('FuelRecordList — hours usage tracking (Task 13)', () => {
  // Distinct decimals from the distance-side fixtures (7.2 / 8.5 / 43.75) so
  // regex text matches below can't accidentally hit the wrong number.
  const hoursRecord: FuelRecord = { ...record, id: 3, l_per_hr: '3.20', engine_hours: '812.4' } as FuelRecord
  const HOURS_DATA = {
    records: [hoursRecord],
    total: 1,
    average_l_per_100km: null,
    average_l_per_hr: '4.50',
    average_cost_per_hr: '2.75',
  }

  it('shows the Fuel Rate column and per-row fuel rate, and hides Mileage/Fuel Economy, for an hours-tracking vehicle', async () => {
    apiGetMock.mockResolvedValue({ data: { fuel_type: 'gasoline', usage_unit: 'hours', secondary_usage_enabled: false } })
    useFuelRecordsMock.mockReturnValue({ data: HOURS_DATA, isLoading: false, error: null })
    render(<FuelRecordList {...DEFAULT_PROPS} />, { wrapper: withConfirm })

    expect(await screen.findByRole('columnheader', { name: 'fuelList.fuelRate' })).toBeInTheDocument()
    // real formatFuelRate(3.2, 'metric') -> "3.20 L/hr"
    expect(within(table()).getByText(/3\.20/)).toBeInTheDocument()
    expect(within(table()).queryByRole('columnheader', { name: 'fuelList.mileage' })).not.toBeInTheDocument()
    expect(within(table()).queryByRole('columnheader', { name: 'fuelList.fuelEconomy' })).not.toBeInTheDocument()
  })

  it('shows the Avg fuel-rate and Cost/hr stat cards, and hides Avg Fuel Economy, for an hours-tracking vehicle', async () => {
    apiGetMock.mockResolvedValue({ data: { fuel_type: 'gasoline', usage_unit: 'hours', secondary_usage_enabled: false } })
    useFuelRecordsMock.mockReturnValue({ data: HOURS_DATA, isLoading: false, error: null })
    render(<FuelRecordList {...DEFAULT_PROPS} />, { wrapper: withConfirm })
    await waitFor(() => expect(apiGetMock).toHaveBeenCalled())

    // real formatFuelRate(4.5, 'metric') -> "4.50 L/hr"; formatCurrency(2.75) -> "$2.75"
    expect(await screen.findByText('4.50 L/hr')).toBeInTheDocument()
    expect(screen.getByText('$2.75')).toBeInTheDocument()
    expect(screen.queryByText('fuelList.avgFuelEconomy')).not.toBeInTheDocument()
  })

  it('keeps Mileage + Fuel Economy and omits Fuel Rate / hours stats for a pure-distance vehicle (table unchanged)', async () => {
    // apiGetMock default (beforeEach) returns fuel_type only — no usage_unit, defaults to distance.
    render(<FuelRecordList {...DEFAULT_PROPS} />, { wrapper: withConfirm })
    await waitFor(() => expect(apiGetMock).toHaveBeenCalled())

    expect(within(table()).getByRole('columnheader', { name: 'fuelList.mileage' })).toBeInTheDocument()
    expect(within(table()).getByRole('columnheader', { name: 'fuelList.fuelEconomy' })).toBeInTheDocument()
    expect(within(table()).queryByRole('columnheader', { name: 'fuelList.fuelRate' })).not.toBeInTheDocument()
    expect(screen.queryByText('fuelList.costPerHour')).not.toBeInTheDocument()
  })

  it('shows BOTH mileage/economy AND fuel-rate columns/stats for a dual-tracking vehicle', async () => {
    apiGetMock.mockResolvedValue({ data: { fuel_type: 'gasoline', usage_unit: 'distance', secondary_usage_enabled: true } })
    useFuelRecordsMock.mockReturnValue({
      data: { ...HOURS_DATA, average_l_per_100km: '8.5' },
      isLoading: false,
      error: null,
    })
    render(<FuelRecordList {...DEFAULT_PROPS} />, { wrapper: withConfirm })

    expect(await screen.findByRole('columnheader', { name: 'fuelList.mileage' })).toBeInTheDocument()
    expect(within(table()).getByRole('columnheader', { name: 'fuelList.fuelEconomy' })).toBeInTheDocument()
    expect(within(table()).getByRole('columnheader', { name: 'fuelList.fuelRate' })).toBeInTheDocument()
    expect(screen.getByText('fuelList.avgFuelEconomy')).toBeInTheDocument()
    expect(screen.getByText('$2.75')).toBeInTheDocument()
  })

  it('★ the economy badge follows units.consumption, not a system collapsed from volume', async () => {
    // `formatFuelEconomy(l, system)` read `system`, which spec D8 derives from
    // VOLUME. This account keeps litres and chose MPG, so the badge and the
    // tile both answered in L/100km however the preference was set.
    unitPrefMock.units = { ...METRIC_UNITS, consumption: 'mpg_us' }
    render(<FuelRecordList {...DEFAULT_PROPS} />, { wrapper: withConfirm })
    await waitFor(() => expect(apiGetMock).toHaveBeenCalled())

    // 235.2145833... / 7.2 = 32.7 in the row badge; / 8.5 = 27.7 on the tile.
    expect(within(table()).getByText('32.7 MPG')).toBeInTheDocument()
    expect(screen.getByText('27.7 MPG')).toBeInTheDocument()
    expect(within(table()).queryByText('7.20 L/100km')).not.toBeInTheDocument()
  })

  it('★ the fuel-rate column and card name the account\'s own gallon', async () => {
    // `formatFuelRate` divided by a MUTABLE static following the INSTANCE
    // gallon setting, so this UK account read 4.50 L/hr as "1.19 GPH" beside a
    // volume column that had already converted litres on the imperial gallon.
    unitPrefMock.system = 'imperial'
    unitPrefMock.units = { ...IMPERIAL_UNITS, volume: 'gal_uk', secondary_gallon: 'uk' }
    apiGetMock.mockResolvedValue({ data: { fuel_type: 'gasoline', usage_unit: 'hours', secondary_usage_enabled: false } })
    useFuelRecordsMock.mockReturnValue({ data: HOURS_DATA, isLoading: false, error: null })
    render(<FuelRecordList {...DEFAULT_PROPS} />, { wrapper: withConfirm })

    // 4.5 / 4.54609 = 0.99 on the card; 3.2 / 4.54609 = 0.70 in the row.
    expect(await screen.findByText('0.99 gal (UK)/hr')).toBeInTheDocument()
    expect(within(table()).getByText('0.70 gal (UK)/hr')).toBeInTheDocument()
    // The card's LABEL too, through the local i18n mock's `{{unit}}`: a label
    // that lost the `/hr` and read a bare `gal` would otherwise survive, since
    // the value beside it is unchanged.
    expect(screen.getByText('fuelList.avgFuelRate (gal (UK)/hr)')).toBeInTheDocument()
    // What the instance-wide US gallon would have answered for the same rows.
    // 4.5 / 3.785411784 = 1.19, printed by the US adapter.
    expect(screen.queryByText('1.19 gal/hr')).not.toBeInTheDocument()
    expect(screen.queryByText('1.19 GPH')).not.toBeInTheDocument()
  })

  it('hides the cost-per-distance stat for a pure-hours vehicle even when odometer data is present, but keeps it for a distance vehicle', async () => {
    // Two fills with DISTINCT odometers so costPerKm is computable — this proves
    // the stat is gated on tracking MODE, not merely absent because it's null.
    // A pure-hours ATV can still carry odometer values under its fuel rows (older
    // distance data), which is exactly when the leak showed: a Cost/1k-Miles
    // figure on a vehicle you don't track by distance.
    const twoRecords = [
      { ...record, id: 10, odometer_km: '1000', l_per_hr: '3.20', engine_hours: '100.0' },
      { ...record, id: 11, odometer_km: '2000', l_per_hr: '3.30', engine_hours: '150.0' },
    ] as FuelRecord[]

    // ★ THE LABEL IS A TRANSLATED KEY NOW, and the string this case used to look
    // for is the evidence of why. It asserted the literal 'Cost/100 km', which
    // this file's `t` mock returns keys from: the label was never translated at
    // all, it was two hardcoded English strings inside
    // `UnitFormatter.getCostPerDistanceLabel`, shown to every reader of every
    // language. Task 7 routed it through `t('fuelList.costPerDistance', {unit})`
    // in all seven bundles, so the mock now renders `key (unit)` and the unit
    // half comes from the resolved DISTANCE token instead of a system collapsed
    // from volume.
    // Pure-hours: the stat is hidden regardless of what it would have said.
    apiGetMock.mockResolvedValue({ data: { fuel_type: 'gasoline', usage_unit: 'hours', secondary_usage_enabled: false } })
    useFuelRecordsMock.mockReturnValue({
      data: { records: twoRecords, total: 2, average_l_per_100km: null, average_l_per_hr: '4.50', average_cost_per_hr: '2.75' },
      isLoading: false,
      error: null,
    })
    const hours = render(<FuelRecordList {...DEFAULT_PROPS} />, { wrapper: withConfirm })
    await screen.findByText('4.50 L/hr') // hours state applied before asserting absence
    expect(screen.queryByText('fuelList.costPerDistance (100 km)')).not.toBeInTheDocument()
    hours.unmount()

    // Pure-distance, same records: the cost-per-distance stat returns.
    apiGetMock.mockResolvedValue({ data: { fuel_type: 'gasoline', usage_unit: 'distance', secondary_usage_enabled: false } })
    useFuelRecordsMock.mockReturnValue({
      data: { records: twoRecords, total: 2, average_l_per_100km: '8.5' },
      isLoading: false,
      error: null,
    })
    render(<FuelRecordList {...DEFAULT_PROPS} />, { wrapper: withConfirm })
    expect(await screen.findByText('fuelList.costPerDistance (100 km)')).toBeInTheDocument()
  })
})

describe('FuelRecordList — the cost-per-distance card, label and value together', () => {
  // ★ THE HALF-MIGRATED PAIR THIS CLOSES. Task 6 moved the odometer column onto
  // `units.distance` and left this card on the binary system, which spec D8
  // collapses from VOLUME. A `{volume:'L', distance:'mi'}` account therefore
  // read a miles odometer beside a "Cost/100 km" caption over a per-100-km
  // figure: before task 6 both halves were wrong together, which is less
  // visible and no more correct. Both halves are asserted in every case here,
  // because a label that moves without its value is the same defect inverted.
  const twoFills = [
    { ...record, id: 30, odometer_km: '1000', cost: '10.00' },
    { ...record, id: 31, odometer_km: '2000', cost: '10.00' },
  ] as FuelRecord[]

  beforeEach(() => {
    apiGetMock.mockResolvedValue({
      data: { fuel_type: 'gasoline', usage_unit: 'distance', secondary_usage_enabled: false },
    })
    useFuelRecordsMock.mockReturnValue({
      data: { records: twoFills, total: 2, average_l_per_100km: '8.5' },
      isLoading: false,
      error: null,
    })
  })

  it('★ a mi VEHICLE on a km ACCOUNT keeps the rate on the account, label and value (#172)', async () => {
    // $20.00 over 1000 km is $0.02/km: $2.00 per 100 km on the account's
    // units. The vehicle's miles would have said $32.19 per 1,000 mi.
    unitPrefMock.units = { ...METRIC_UNITS, distance: 'mi', speed: 'mph' }
    unitPrefMock.accountUnits = METRIC_UNITS

    render(<FuelRecordList {...DEFAULT_PROPS} />, { wrapper: withConfirm })
    expect(await screen.findByText('fuelList.costPerDistance (100 km)')).toBeInTheDocument()
    expect(screen.getByText('$2.00')).toBeInTheDocument()
    expect(screen.queryByText('fuelList.costPerDistance (1,000 mi)')).not.toBeInTheDocument()
    expect(screen.queryByText('$32.19')).not.toBeInTheDocument()
  })

  it('★ a LITRES-and-MILES account reads its cost per 1,000 MILES', async () => {
    // $20.00 over 1000 km is $0.02/km; x 1.609344 x 1000 = $32.19 per 1,000 mi.
    // The retired pair read 'metric' off the litres and answered $2.00 under
    // "Cost/100 km", beside an odometer column already reading miles.
    unitPrefMock.units = { ...METRIC_UNITS, distance: 'mi', speed: 'mph' }

    render(<FuelRecordList {...DEFAULT_PROPS} />, { wrapper: withConfirm })
    expect(await screen.findByText('fuelList.costPerDistance (1,000 mi)')).toBeInTheDocument()
    expect(screen.getByText('$32.19')).toBeInTheDocument()
    // The two answers the collapsed decision would have given, named so this
    // cannot pass on a build that merely relabelled the card.
    expect(screen.queryByText('fuelList.costPerDistance (100 km)')).not.toBeInTheDocument()
    expect(screen.queryByText('$2.00')).not.toBeInTheDocument()
    // And the collapse really does disagree, so the case is not a coincidence.
    expect(binarySystemFor(unitPrefMock.units.volume)).toBe('metric')
  })

  it('★ the MIRROR, gallons with kilometres, reads its cost per 100 KILOMETRES', async () => {
    // Without this, everything above is satisfied by code that merely inverted
    // the branch. $0.02/km x 1 x 100 = $2.00 per 100 km.
    unitPrefMock.units = { ...IMPERIAL_UNITS, distance: 'km', speed: 'kmh' }

    render(<FuelRecordList {...DEFAULT_PROPS} />, { wrapper: withConfirm })
    expect(await screen.findByText('fuelList.costPerDistance (100 km)')).toBeInTheDocument()
    expect(screen.getByText('$2.00')).toBeInTheDocument()
    expect(screen.queryByText('$32.19')).not.toBeInTheDocument()
    expect(binarySystemFor(unitPrefMock.units.volume)).toBe('imperial')
  })

  it('leaves both uniform accounts exactly where they were', async () => {
    // The controls. Neither denominator changed in this task, and a fix that
    // moved one would be a different bug rather than a fix.
    unitPrefMock.units = METRIC_UNITS
    const metric = render(<FuelRecordList {...DEFAULT_PROPS} />, { wrapper: withConfirm })
    expect(await screen.findByText('fuelList.costPerDistance (100 km)')).toBeInTheDocument()
    expect(screen.getByText('$2.00')).toBeInTheDocument()
    metric.unmount()

    unitPrefMock.units = IMPERIAL_UNITS
    render(<FuelRecordList {...DEFAULT_PROPS} />, { wrapper: withConfirm })
    expect(await screen.findByText('fuelList.costPerDistance (1,000 mi)')).toBeInTheDocument()
    expect(screen.getByText('$32.19')).toBeInTheDocument()
  })
})

describe('FuelRecordList: CSV export', () => {
  const dl = installDownloadStubs()
  const EXPORT_PATH = `/export/vehicles/${DEFAULT_PROPS.vin}/fuel/csv`

  it('fetches the fuel CSV as a blob and saves it under the server\'s filename', async () => {
    apiGetMock.mockImplementation(async (url: string) =>
      url === EXPORT_PATH
        ? { data: new Blob(['Date\n']), headers: { 'content-disposition': 'attachment; filename="2018_Honda_Accord_fuel_records_20261130.csv"' } }
        : { data: { fuel_type: 'gasoline' } },
    )
    render(<FuelRecordList {...DEFAULT_PROPS} />, { wrapper: withConfirm })
    fireEvent.click(screen.getByRole('button', { name: 'fuelList.exportCSV' }))
    await waitFor(() => expect(dl.downloads).toEqual(['2018_Honda_Accord_fuel_records_20261130.csv']))
    // No `units` param: the backend exports in the caller's own unit set.
    expect(apiGetMock).toHaveBeenCalledWith(EXPORT_PATH, { responseType: 'blob' })
  })

  it('toasts the export action when the download fails', async () => {
    apiGetMock.mockImplementation(async (url: string) => {
      if (url === EXPORT_PATH) throw new Error('boom')
      return { data: { fuel_type: 'gasoline' } }
    })
    render(<FuelRecordList {...DEFAULT_PROPS} />, { wrapper: withConfirm })
    fireEvent.click(screen.getByRole('button', { name: 'fuelList.exportCSV' }))
    await waitFor(() => expect(toast.error).toHaveBeenCalledTimes(1))
    expect(vi.mocked(toast.error).mock.calls[0][0]).toContain('fuelList.exportAction')
    expect(dl.downloads).toEqual([])
  })
})

describe('FuelRecordList — empty state CTA is wired', () => {
  it('shows the "no records" empty state and its add-first CTA fires onAddClick (fails if the CTA is unwired or the title text changes)', async () => {
    useFuelRecordsMock.mockReturnValue({ data: { records: [], total: 0, average_l_per_100km: null }, isLoading: false, error: null })
    render(<FuelRecordList {...DEFAULT_PROPS} />, { wrapper: withConfirm })
    expect(screen.getByText('fuelList.noRecords')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'fuelList.addFirstFillUp' }))
    expect(onAddClick).toHaveBeenCalled()
    // The vehicle fetch only sets a gasoline fuel type, which the empty list never shows.
    await act(async () => {})
  })
})

describe('FuelRecordList — one gallon per page, taken from the user', () => {
  // ★ The plan's stated failure mode: fixing `decimalSafe` alone would make a
  // UK user's ROW read $4.55/gal while the summary card on the SAME PAGE still
  // read $3.79/gal, because `formatCostPerVolume` held its own hardcoded
  // 3.78541. The row's volume, the row's price and both volume cards have to
  // come from one resolved set, and the instance's own flavour is not it.
  //
  // These used to pin the instance gallon to the other flavour first. That
  // gallon is deleted, so the user's set is the only one a page can read and
  // there's nothing left to pin.
  it('renders the header, the volume cell, the price cell and both volume cards on the imperial gallon', async () => {
    unitPrefMock.system = 'imperial'
    unitPrefMock.units = UK_IMPERIAL_UNITS

    render(<FuelRecordList {...DEFAULT_PROPS} />, { wrapper: withConfirm })
    await waitFor(() => expect(apiGetMock).toHaveBeenCalled())

    const t = table()
    // 47.318 L is 10.41 imperial gallons; 12.50 US ones.
    expect(within(t).getByRole('columnheader', { name: 'fuelList.volumeUnit (gal (UK))' })).toBeInTheDocument()
    expect(within(t).getByText('10.41 gal (UK)')).toBeInTheDocument()
    // $0.925/L is $4.21/imperial gal, $3.50/US gal.
    expect(within(t).getByText('$4.21')).toBeInTheDocument()
    // Summary cards, OUTSIDE the table, on the same gallon.
    expect(screen.getByText('fuelList.volumeTotal (10.4 gal (UK))')).toBeInTheDocument()
    expect(screen.getByText('fuelList.avgCostPerVolume (gal (UK))')).toBeInTheDocument()
    expect(screen.getByText('$4.20')).toBeInTheDocument()
  })

  // A NULL-basis price beside litres or propane is per litre, as migration 084 and the form read it,
  // so a gallon account sees it per gallon. It showed the per-litre number raw under the gallon.
  it.each([
    ['US gallons', 'litres', IMPERIAL_UNITS, { liters: '17.034', propane_liters: null }, '$3.02'],
    ['UK gallons', 'litres', UK_IMPERIAL_UNITS, { liters: '17.034', propane_liters: null }, '$3.63'],
    ['US gallons', 'propane', IMPERIAL_UNITS, { liters: null, propane_liters: '17.034' }, '$3.02'],
    ['UK gallons', 'propane', UK_IMPERIAL_UNITS, { liters: null, propane_liters: '17.034' }, '$3.63'],
  ] as const)('%s: a NULL-basis price beside %s shows per gallon', async (_set, _amount, units, amounts, shown) => {
    unitPrefMock.system = 'imperial'
    unitPrefMock.units = units
    const nullBasis = { ...record, ...amounts, price_per_unit: '0.7975', price_basis: null, cost: '20.00' } as FuelRecord
    useFuelRecordsMock.mockReturnValue({ data: { records: [nullBasis], total: 1, average_l_per_100km: '8.5' }, isLoading: false, error: null })
    render(<FuelRecordList {...DEFAULT_PROPS} />, { wrapper: withConfirm })
    await waitFor(() => expect(apiGetMock).toHaveBeenCalled())

    expect(within(table()).queryByText('$0.80')).not.toBeInTheDocument()
    expect(within(table()).getByText(shown)).toBeInTheDocument()
  })

  // Regression guard: a NULL basis beside kWh alone is per kWh, which no gallon converts.
  it('a NULL-basis price beside kWh alone shows as stored on a gallon account', async () => {
    unitPrefMock.system = 'imperial'
    unitPrefMock.units = IMPERIAL_UNITS
    const charge = { ...record, liters: null, kwh: '10.000', price_per_unit: '0.35', price_basis: null, cost: '3.50' } as FuelRecord
    useFuelRecordsMock.mockReturnValue({ data: { records: [charge], total: 1, average_l_per_100km: '8.5' }, isLoading: false, error: null })
    render(<FuelRecordList {...DEFAULT_PROPS} />, { wrapper: withConfirm })
    await waitFor(() => expect(apiGetMock).toHaveBeenCalled())

    expect(within(table()).getByText('$0.35')).toBeInTheDocument()
  })

  it('renders litres everywhere for a metric set', async () => {
    unitPrefMock.system = 'metric'
    unitPrefMock.units = null

    render(<FuelRecordList {...DEFAULT_PROPS} />, { wrapper: withConfirm })
    await waitFor(() => expect(apiGetMock).toHaveBeenCalled())

    expect(within(table()).getByRole('columnheader', { name: 'fuelList.volumeUnit (L)' })).toBeInTheDocument()
    expect(within(table()).getByText('47.32 L')).toBeInTheDocument()
    expect(screen.getByText('fuelList.volumeTotal (47.3 L)')).toBeInTheDocument()
    expect(screen.getByText('fuelList.avgCostPerVolume (L)')).toBeInTheDocument()
  })
})

describe('FuelRecordList — the average card and its towing toggle (#181)', () => {
  const toggle = () => screen.queryByRole('checkbox', { name: 'fuelList.inclTowing' })

  it('keeps the toggle when every tank towed, so towing can still be switched on', async () => {
    // No tank without towing, so the default (towing left out) has no average.
    // The card used to vanish with it, taking the only way to switch towing on.
    useFuelRecordsMock.mockReturnValue({
      data: { records: [{ ...record, is_hauling: true }], total: 1, average_l_per_100km: null },
      isLoading: false,
      error: null,
    })
    render(<FuelRecordList {...DEFAULT_PROPS} />, { wrapper: withConfirm })
    await waitFor(() => expect(apiGetMock).toHaveBeenCalled())
    expect(toggle()).toBeInTheDocument()
    expect(screen.getByText('—')).toBeInTheDocument()
  })

  it('shows no average card for a vehicle with neither a figure nor a towing fill-up', async () => {
    useFuelRecordsMock.mockReturnValue({
      data: { records: [{ ...record, is_hauling: false }], total: 1, average_l_per_100km: null },
      isLoading: false,
      error: null,
    })
    render(<FuelRecordList {...DEFAULT_PROPS} />, { wrapper: withConfirm })
    await waitFor(() => expect(apiGetMock).toHaveBeenCalled())
    expect(toggle()).not.toBeInTheDocument()
  })
})

describe('FuelRecordList — a rate keeps its decimals in yen', () => {
  // A unit price and a cost per hour are rates. Yen's own digits are zero,
  // so the plain amount formatter would show ¥170.5/L as ¥171.
  const yenRecord = { ...record, id: 7, price_per_unit: '170.500', cost: '8525.00' } as FuelRecord

  it('shows the unit price with its decimals and the cost as whole yen', async () => {
    currencyMock.code = 'JPY'
    useFuelRecordsMock.mockReturnValue({
      data: { records: [yenRecord], total: 1, average_l_per_100km: '8.5' },
      isLoading: false,
      error: null,
    })
    render(<FuelRecordList {...DEFAULT_PROPS} />, { wrapper: withConfirm })
    await waitFor(() => expect(apiGetMock).toHaveBeenCalled())

    expect(within(table()).getByText('¥170.50')).toBeInTheDocument()
    expect(within(table()).queryByText('¥171')).not.toBeInTheDocument()
    // The cost is an amount, so it stays at yen's own digits.
    expect(within(table()).getByText('¥8,525')).toBeInTheDocument()
  })

  it('shows the average cost per hour with its decimals', async () => {
    currencyMock.code = 'JPY'
    apiGetMock.mockResolvedValue({ data: { fuel_type: 'gasoline', usage_unit: 'hours', secondary_usage_enabled: false } })
    useFuelRecordsMock.mockReturnValue({
      data: { records: [yenRecord], total: 1, average_l_per_100km: null, average_l_per_hr: '4.50', average_cost_per_hr: '170.5' },
      isLoading: false,
      error: null,
    })
    render(<FuelRecordList {...DEFAULT_PROPS} />, { wrapper: withConfirm })

    expect(await screen.findByText('4.50 L/hr')).toBeInTheDocument()
    expect(screen.getAllByText('¥170.50').length).toBeGreaterThan(0)
    expect(screen.queryByText('¥171')).not.toBeInTheDocument()
  })

  it('leaves the dollar unit price where it was', async () => {
    render(<FuelRecordList {...DEFAULT_PROPS} />, { wrapper: withConfirm })
    await waitFor(() => expect(apiGetMock).toHaveBeenCalled())
    // 0.925 at two decimals, as before the currency-digits change.
    expect(within(table()).getByText('$0.93')).toBeInTheDocument()
  })
})

describe('FuelRecordList: third-party imports ask for units and decimals (G5a-82)', () => {
  // The importers take odometer_unit and decimal_separator, and the list never
  // sent either: a miles export landed as km, 38% short, and "35,2" read as 352.
  // These run the REAL import hook against a mocked api.post, so the path and
  // the FormData asserted are exactly what ships.
  const VIN = DEFAULT_PROPS.vin
  const MILES_VEHICLE = { ...METRIC_UNITS, distance: 'mi' as const, speed: 'mph' as const }
  const csvFile = (): File => new File(['Date,Odometer\n2026-01-01,1000\n'], 'export.csv', { type: 'text/csv' })
  const fileInput = (): HTMLInputElement => {
    const el = document.querySelector<HTMLInputElement>('input[type="file"]')
    if (!el) throw new Error('the hidden file input is gone')
    return el
  }
  const formatSelect = (): HTMLElement => screen.getByRole('combobox', { name: 'fuelList.importFormat' })
  const optionsDrawer = (): HTMLElement | null =>
    screen.queryByRole('dialog', { name: /^fuelList\.importOptions\.title/ })
  // The title names the picked format, through the local mock's `format` echo.
  const FORMAT_LABEL_KEY = {
    fuelio: 'fuelList.importFormatFuelio',
    drivvo: 'fuelList.importFormatDrivvo',
    tesla: 'fuelList.importFormatTesla',
    external: 'fuelList.importFormatAuto',
  } as const
  const posted = (): { path: string; form: FormData } => {
    expect(apiPostMock).toHaveBeenCalledTimes(1)
    const [path, form] = apiPostMock.mock.calls[0] as [string, FormData]
    return { path, form }
  }
  const renderList = (): void => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
    render(
      <QueryClientProvider client={client}>
        <FuelRecordList {...DEFAULT_PROPS} />
      </QueryClientProvider>,
      { wrapper: withConfirm },
    )
  }

  beforeEach(async () => {
    const actual = await vi.importActual<typeof import('../../hooks/queries/useFuelRecords')>(
      '../../hooks/queries/useFuelRecords',
    )
    useImportFuelCSVMock.mockImplementation((vin: string) => actual.useImportFuelCSV(vin))
    apiPostMock.mockResolvedValue({ data: { success_count: 1, skipped_count: 0, error_count: 0, errors: [] } })
  })

  it('Fuelio on a miles vehicle: choosing a file opens the drawer instead of posting, and Import posts mi and dot', async () => {
    // Litres with miles, so the default has to come from the vehicle's
    // distance unit and not from a system collapsed off the volume. The
    // account stays on km, so the mi can only come from the vehicle scope.
    unitPrefMock.units = MILES_VEHICLE
    unitPrefMock.accountUnits = METRIC_UNITS
    const user = userEvent.setup()
    renderList()
    await waitFor(() => expect(apiGetMock).toHaveBeenCalled())

    fireEvent.change(formatSelect(), { target: { value: 'fuelio' } })
    const file = csvFile()
    await user.upload(fileInput(), file)

    const drawer = optionsDrawer()
    expect(drawer).toBeInTheDocument()
    expect(drawer).toHaveAccessibleName(`fuelList.importOptions.title (${FORMAT_LABEL_KEY.fuelio})`)
    // The mock echoes the option, so the English has to keep its slot too.
    expect(vehiclesEn.fuelList.importOptions.title).toContain('{{format}}')
    expect(apiPostMock).not.toHaveBeenCalled()

    await user.click(within(drawer!).getByRole('button', { name: 'fuelList.importOptions.confirm' }))

    await waitFor(() => expect(apiPostMock).toHaveBeenCalled())
    const { path, form } = posted()
    expect(path).toBe(`/import/vehicles/${VIN}/fuel/fuelio`)
    expect(form.get('file')).toBe(file)
    expect(form.get('skip_duplicates')).toBe('true')
    expect(form.get('odometer_unit')).toBe('mi')
    expect(form.get('decimal_separator')).toBe('dot')
    await waitFor(() => expect(optionsDrawer()).not.toBeInTheDocument())
  })

  it.each(['drivvo', 'tesla', 'external'] as const)(
    '%s on a km vehicle with a miles account posts km and the comma picked in the drawer',
    async (format) => {
      // The mirror of the Fuelio case: the vehicle's km has to beat the account's mi.
      unitPrefMock.units = METRIC_UNITS
      unitPrefMock.accountUnits = IMPERIAL_UNITS
      const user = userEvent.setup()
      renderList()
      await waitFor(() => expect(apiGetMock).toHaveBeenCalled())

      fireEvent.change(formatSelect(), { target: { value: format } })
      const file = csvFile()
      await user.upload(fileInput(), file)

      const drawer = optionsDrawer()
      expect(drawer).toBeInTheDocument()
      expect(drawer).toHaveAccessibleName(`fuelList.importOptions.title (${FORMAT_LABEL_KEY[format]})`)
      expect(apiPostMock).not.toHaveBeenCalled()
      await user.selectOptions(within(drawer!).getByLabelText('fuelList.importOptions.decimalsLabel'), 'comma')
      await user.click(within(drawer!).getByRole('button', { name: 'fuelList.importOptions.confirm' }))

      await waitFor(() => expect(apiPostMock).toHaveBeenCalled())
      const { path, form } = posted()
      expect(path).toBe(`/import/vehicles/${VIN}/fuel/${format}`)
      expect(form.get('file')).toBe(file)
      expect(form.get('skip_duplicates')).toBe('true')
      expect(form.get('odometer_unit')).toBe('km')
      expect(form.get('decimal_separator')).toBe('comma')
    },
  )

  it('a double click on Import posts once', async () => {
    // The drawer stays clickable through its slide-out, after the file has
    // already been handed off.
    const user = userEvent.setup()
    renderList()
    await waitFor(() => expect(apiGetMock).toHaveBeenCalled())

    fireEvent.change(formatSelect(), { target: { value: 'fuelio' } })
    await user.upload(fileInput(), csvFile())
    await user.dblClick(within(optionsDrawer()!).getByRole('button', { name: 'fuelList.importOptions.confirm' }))

    await waitFor(() => expect(optionsDrawer()).not.toBeInTheDocument())
    expect(apiPostMock).toHaveBeenCalledTimes(1)
  })

  it('an import with row errors toasts the summary and the errors through fuelList.importErrors', async () => {
    // The errors used to be glued on with a hardcoded English ' - Errors: '.
    apiPostMock.mockResolvedValue({
      data: { success_count: 2, skipped_count: 0, error_count: 2, errors: ['Row 3: bad date', 'Row 7: no odometer'] },
    })
    const user = userEvent.setup()
    renderList()
    await waitFor(() => expect(apiGetMock).toHaveBeenCalled())

    await user.upload(fileInput(), csvFile())

    await waitFor(() => expect(toast.error).toHaveBeenCalled())
    expect(toast.error).toHaveBeenCalledWith(
      'fuelList.importErrors (fuelList.importCompleted | Row 3: bad date, Row 7: no odometer)',
      { duration: 10_000 },
    )
    expect(toast.success).not.toHaveBeenCalled()
    // And the English keeps both slots, so neither half can fall out of the bundle.
    expect(vehiclesEn.fuelList.importErrors).toContain('{{message}}')
    expect(vehiclesEn.fuelList.importErrors).toContain('{{errors}}')
  })

  it('an import with warnings toasts them through fuelList.importWarnings', async () => {
    apiPostMock.mockResolvedValue({
      data: {
        success_count: 1,
        skipped_count: 0,
        error_count: 0,
        errors: [],
        warnings: ['Row 2: station not in this address book, kept as text'],
      },
    })
    const user = userEvent.setup()
    renderList()
    await waitFor(() => expect(apiGetMock).toHaveBeenCalled())

    await user.upload(fileInput(), csvFile())

    await waitFor(() => expect(toast.success).toHaveBeenCalled())
    // main: 'fuelList.importCompleted', the warning dropped
    expect(toast.success).toHaveBeenCalledWith(
      'fuelList.importWarnings (fuelList.importCompleted | Row 2: station not in this address book, kept as text)',
      { duration: 10_000 },
    )
    expect(vehiclesEn.fuelList.importWarnings).toContain('{{message}}')
    expect(vehiclesEn.fuelList.importWarnings).toContain('{{warnings}}')
  })

  it('a clean import toast keeps the default duration (control: passes on c304a690)', async () => {
    apiPostMock.mockResolvedValue({
      data: { success_count: 1, skipped_count: 0, error_count: 0, errors: [], warnings: [] },
    })
    const user = userEvent.setup()
    renderList()
    await waitFor(() => expect(apiGetMock).toHaveBeenCalled())

    await user.upload(fileInput(), csvFile())

    await waitFor(() => expect(toast.success).toHaveBeenCalled())
    expect(vi.mocked(toast.success).mock.calls[0][1]?.duration).toBeUndefined()
  })

  it('caps each list at five plus a more-count, errors before warnings', async () => {
    apiPostMock.mockResolvedValue({
      data: {
        success_count: 7,
        skipped_count: 0,
        error_count: 1,
        errors: ['Row 9: bad date'],
        warnings: ['w1', 'w2', 'w3', 'w4', 'w5', 'w6', 'w7'],
      },
    })
    const user = userEvent.setup()
    renderList()
    await waitFor(() => expect(apiGetMock).toHaveBeenCalled())

    await user.upload(fileInput(), csvFile())

    await waitFor(() => expect(toast.error).toHaveBeenCalled())
    // Before: every warning joined, and the warnings wrapped inside the errors.
    expect(toast.error).toHaveBeenCalledWith(
      'fuelList.importWarnings (fuelList.importErrors (fuelList.importCompleted | Row 9: bad date)' +
        ' | w1, w2, w3, w4, w5, vehicles:detail.misc.importMoreCount (2))',
      { duration: 10_000 },
    )
  })

  it('MyGarage CSV still posts at once with no drawer and no unit fields (control: passes on main)', async () => {
    // Its headers carry their own units, so there is nothing to ask.
    unitPrefMock.units = MILES_VEHICLE
    const user = userEvent.setup()
    renderList()
    await waitFor(() => expect(apiGetMock).toHaveBeenCalled())
    expect(formatSelect()).toHaveValue('csv')

    const file = csvFile()
    await user.upload(fileInput(), file)

    await waitFor(() => expect(apiPostMock).toHaveBeenCalled())
    expect(optionsDrawer()).not.toBeInTheDocument()
    const { path, form } = posted()
    expect(path).toBe(`/import/vehicles/${VIN}/fuel/csv`)
    expect(form.get('file')).toBe(file)
    expect(form.get('skip_duplicates')).toBe('true')
    expect(form.has('odometer_unit')).toBe(false)
    expect(form.has('decimal_separator')).toBe(false)
  })

  it.each([
    ['Cancel', async (user: ReturnType<typeof userEvent.setup>, drawer: HTMLElement) =>
      user.click(within(drawer).getByRole('button', { name: 'common:cancel' }))],
    ['Escape', async (user: ReturnType<typeof userEvent.setup>) => user.keyboard('{Escape}')],
    // The backdrop hands its MouseEvent to onClose; the close has to ignore it.
    ['the backdrop', async (user: ReturnType<typeof userEvent.setup>) =>
      user.click(screen.getByTestId('drawer-backdrop'))],
  ] as const)(
    '%s closes the drawer, posts nothing, and clears the file input so the same file can be picked again',
    async (_route, close) => {
      const user = userEvent.setup()
      renderList()
      await waitFor(() => expect(apiGetMock).toHaveBeenCalled())

      fireEvent.change(formatSelect(), { target: { value: 'fuelio' } })
      await user.upload(fileInput(), csvFile())
      const drawer = optionsDrawer()
      expect(drawer).toBeInTheDocument()
      // Still holding the pick, and a browser fires no `change` for the same
      // file again until this is cleared.
      expect(fileInput().value).not.toBe('')

      await close(user, drawer!)

      await waitFor(() => expect(optionsDrawer()).not.toBeInTheDocument())
      expect(fileInput().value).toBe('')
      expect(apiPostMock).not.toHaveBeenCalled()
    },
  )
})

describe('FuelRecordList: tank ethanol column and the LiveLink chip (ethanol blend)', () => {
  const VIN = DEFAULT_PROPS.vin
  // Page order newest first, ids NOT ascending, so the batch's sort shows. Each is a lined
  // fill (#344), so the chip's save is shown to work there too.
  const LINES: FuelRecord['lines'] = [
    { fuel_type: 'e85', ethanol_pct: 70, liters: '26.500', price_per_unit: '1.0000', cost: '26.50' },
    { fuel_type: 'gasoline', ethanol_pct: 10, liters: '20.818', price_per_unit: '0.8250', cost: '17.25' },
  ]
  const A = { ...record, id: 21, date: '2026-03-01', notes: null, tank_ethanol_pct: null, lines: LINES } as unknown as FuelRecord
  const B = { ...record, id: 15, date: '2026-02-01', notes: null, tank_ethanol_pct: 42, lines: LINES } as unknown as FuelRecord
  const C = { ...record, id: 9, date: '2026-01-01', notes: null, tank_ethanol_pct: null, lines: LINES } as unknown as FuelRecord

  function reading(ethanol_pct: number): TankEthanolReading {
    return {
      ethanol_pct,
      first_read_at: '2026-03-02T15:20:00',
      minutes_after_fill: null,
      reading_count: 5,
      param_key: '52-EthanolFuel',
      same_day_as_fill: false,
    }
  }

  function showRows(rows: FuelRecord[]): void {
    useFuelRecordsMock.mockReturnValue({
      data: { records: rows, total: rows.length, average_l_per_100km: null },
      isLoading: false,
      error: null,
    })
  }

  function vehicleAnswers(vehicle: Record<string, unknown>): void {
    apiGetMock.mockResolvedValue({ data: { fuel_type: 'e85', ...vehicle } })
  }

  /** Renders the list and lets the vehicle fetch land. */
  async function renderList(): Promise<void> {
    render(<FuelRecordList {...DEFAULT_PROPS} />, { wrapper: withConfirm })
    await waitFor(() => expect(apiGetMock).toHaveBeenCalledWith(`/vehicles/${VIN}`))
    await act(async () => {})
  }

  const tankHeader = (): HTMLElement | null => within(table()).queryByRole('columnheader', { name: 'Tank E%' })

  /** The Tank E% cell of the nth row on the page. */
  function tankCell(row: number): HTMLElement {
    const headers = within(table()).getAllByRole('columnheader')
    const column = headers.findIndex((header) => header.textContent === 'Tank E%')
    expect(column).toBeGreaterThanOrEqual(0)
    return within(within(table()).getAllByRole('row')[row + 1]).getAllByRole('cell')[column]
  }

  const chips = (): HTMLElement[] => within(table()).queryAllByRole('button', { name: /from LiveLink/ })

  describe('the column', () => {
    it('stays away on a non-flex vehicle while no loaded record has a reading', async () => {
      vehicleAnswers({ is_flex_fuel: false })
      showRows([A, C])
      await renderList()
      expect(tankHeader()).not.toBeInTheDocument()
    })

    it('shows on a non-flex vehicle once a loaded record has a reading, 0 included', async () => {
      vehicleAnswers({ is_flex_fuel: false })
      showRows([A, { ...C, tank_ethanol_pct: 0 } as unknown as FuelRecord])
      await renderList()
      expect(tankHeader()).toBeInTheDocument()
      expect(tankCell(0)).toHaveTextContent(/^-$/)
      expect(tankCell(1)).toHaveTextContent(/^0$/)
      // A stored 0 is a figure, so that row is never put up for a suggestion.
      expect(useTankEthanolSuggestionsMock).toHaveBeenLastCalledWith(VIN, [A.id], false)
    })
  })

  describe('the chip', () => {
    it('a flex row with no figure and a suggestion gets the chip; a stored figure and a bare row do not', async () => {
      vehicleAnswers({ is_flex_fuel: true })
      showRows([A, B, C])
      useTankEthanolSuggestionsMock.mockReturnValue(new Map([[A.id, reading(40)]]))
      await renderList()

      // Asked once the vehicle says flex, about the null rows only, ascending.
      expect(useTankEthanolSuggestionsMock).toHaveBeenLastCalledWith(VIN, [C.id, A.id], true)
      const chip = within(tankCell(0)).getByRole('button', {
        name: "Save E40 from LiveLink as this fill-up's tank ethanol",
      })
      expect(chip).toHaveTextContent(/^E40 from LiveLink$/)
      expect(chip).toHaveAttribute('title', "Save E40 from LiveLink as this fill-up's tank ethanol")
      expect(tankCell(1)).toHaveTextContent(/^42$/)
      expect(tankCell(2)).toHaveTextContent(/^-$/)
      expect(chips()).toHaveLength(1)
    })

    it('a suggestion of 0 is a chip too', async () => {
      vehicleAnswers({ is_flex_fuel: true })
      showRows([A, B, C])
      useTankEthanolSuggestionsMock.mockReturnValue(new Map([[A.id, reading(0)]]))
      await renderList()
      expect(within(tankCell(0)).getByRole('button', { name: /from LiveLink/ })).toHaveTextContent(/^E0 from LiveLink$/)
    })

    it('shows the column on a flex vehicle for a chip alone', async () => {
      vehicleAnswers({ is_flex_fuel: true })
      showRows([A, C])
      useTankEthanolSuggestionsMock.mockReturnValue(new Map([[C.id, reading(40)]]))
      await renderList()
      expect(tankHeader()).toBeInTheDocument()
      expect(tankCell(0)).toHaveTextContent(/^-$/)
      expect(within(tankCell(1)).getByRole('button', { name: /from LiveLink/ })).toHaveTextContent('E40 from LiveLink')
    })

    it.each([
      ['answers is_flex_fuel: false', { is_flex_fuel: false }],
      ['leaves is_flex_fuel out', {}],
    ])('a vehicle that %s never asks and shows no chip, even with a suggestion in hand', async (_case, vehicle) => {
      vehicleAnswers(vehicle)
      showRows([A, B, C])
      useTankEthanolSuggestionsMock.mockReturnValue(new Map([[A.id, reading(40)], [C.id, reading(41)]]))
      await renderList()

      expect(useTankEthanolSuggestionsMock).toHaveBeenLastCalledWith(VIN, [C.id, A.id], false)
      expect(useTankEthanolSuggestionsMock).not.toHaveBeenCalledWith(expect.anything(), expect.anything(), true)
      expect(chips()).toHaveLength(0)
      // B's own figure still shows, and the rows it would have offered stay bare.
      expect(tankCell(0)).toHaveTextContent(/^-$/)
      expect(tankCell(1)).toHaveTextContent(/^42$/)
    })

    it('no column on a non-flex vehicle with no figure, even with a suggestion in hand', async () => {
      vehicleAnswers({ is_flex_fuel: false })
      showRows([A, C])
      useTankEthanolSuggestionsMock.mockReturnValue(new Map([[A.id, reading(40)]]))
      await renderList()
      expect(tankHeader()).not.toBeInTheDocument()
    })

    it('no column on a flex vehicle with no figure and nothing suggested', async () => {
      vehicleAnswers({ is_flex_fuel: true })
      showRows([A, C])
      await renderList()
      expect(useTankEthanolSuggestionsMock).toHaveBeenLastCalledWith(VIN, [C.id, A.id], true)
      expect(tankHeader()).not.toBeInTheDocument()
    })

    it('a suggestion for a row that already has a figure leaves the figure and no chip', async () => {
      vehicleAnswers({ is_flex_fuel: true })
      showRows([A, B, C])
      useTankEthanolSuggestionsMock.mockReturnValue(new Map([[B.id, reading(40)]]))
      await renderList()
      expect(tankCell(1)).toHaveTextContent(/^42$/)
      expect(chips()).toHaveLength(0)
    })
  })

  describe('a tap', () => {
    const chipIn = (row: number): HTMLElement => within(tankCell(row)).getByRole('button', { name: /from LiveLink/ })

    it('saves that figure alone, through the update', async () => {
      vehicleAnswers({ is_flex_fuel: true })
      showRows([A, B, C])
      useTankEthanolSuggestionsMock.mockReturnValue(new Map([[A.id, reading(40)], [C.id, reading(41)]]))
      await renderList()

      fireEvent.click(chipIn(0))
      await act(async () => {})

      expect(updateMutateAsync).toHaveBeenCalledTimes(1)
      // One argument: no per-call callbacks, which TanStack only runs for the latest call.
      expect(updateMutateAsync.mock.calls[0]).toHaveLength(1)
      const [sent] = updateMutateAsync.mock.calls[0] as [Record<string, unknown>]
      // Exactly these two keys: anything else in the body would be a second edit.
      expect(Object.keys(sent).sort()).toEqual(['id', 'tank_ethanol_pct'])
      expect(sent.id).toBe(A.id)
      expect(sent.tank_ethanol_pct).toBe(40)
    })

    it('a refused save says so with the action, and the chip stays', async () => {
      vehicleAnswers({ is_flex_fuel: true })
      showRows([A, B, C])
      useTankEthanolSuggestionsMock.mockReturnValue(new Map([[A.id, reading(40)]]))
      updateMutateAsync.mockRejectedValueOnce(new Error('boom'))
      await renderList()

      fireEvent.click(chipIn(0))

      await waitFor(() => expect(toast.error).toHaveBeenCalledTimes(1))
      expect(vi.mocked(toast.error).mock.calls[0][0]).toContain('save the tank ethanol figure')
      await waitFor(() => expect(chipIn(0)).toBeEnabled())
    })

    // The real update hook: two quick taps share one mutation, and TanStack tracks only the latest.
    it('two quick taps each hold their own chip, and a refused first one still says so', async () => {
      const actual = await vi.importActual<typeof import('../../hooks/queries/useFuelRecords')>(
        '../../hooks/queries/useFuelRecords',
      )
      useUpdateFuelRecordMock.mockImplementation((vin: string) => actual.useUpdateFuelRecord(vin))
      const settles: { resolve: () => void; reject: (err: Error) => void }[] = []
      apiPutMock.mockImplementation(
        () => new Promise((resolve, reject) => settles.push({ resolve: () => resolve({ data: {} }), reject })),
      )
      vehicleAnswers({ is_flex_fuel: true })
      showRows([A, B, C])
      useTankEthanolSuggestionsMock.mockReturnValue(new Map([[A.id, reading(40)], [C.id, reading(41)]]))
      const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
      render(
        <QueryClientProvider client={client}>
          <FuelRecordList {...DEFAULT_PROPS} />
        </QueryClientProvider>,
        { wrapper: withConfirm },
      )
      await waitFor(() => expect(apiGetMock).toHaveBeenCalledWith(`/vehicles/${VIN}`))
      await act(async () => {})

      fireEvent.click(chipIn(0))
      await waitFor(() => expect(chipIn(0)).toBeDisabled())
      fireEvent.click(chipIn(2))
      await waitFor(() => expect(chipIn(2)).toBeDisabled())
      expect(apiPutMock).toHaveBeenCalledTimes(2)
      // A's save is still out, so A still holds.
      expect(chipIn(0)).toBeDisabled()

      // A fails after C was tapped: its toast still shows and its chip comes back.
      await act(async () => settles[0].reject(new Error('boom')))
      await waitFor(() => expect(toast.error).toHaveBeenCalledTimes(1))
      expect(vi.mocked(toast.error).mock.calls[0][0]).toContain('save the tank ethanol figure')
      await waitFor(() => expect(chipIn(0)).toBeEnabled())
      expect(chipIn(2)).toBeDisabled()

      await act(async () => settles[1].resolve())
      await waitFor(() => expect(chipIn(2)).toBeEnabled())
      expect(toast.error).toHaveBeenCalledTimes(1)
    })
  })
})

describe('FuelRecordList: a fill-up with more than one fuel (#344)', () => {
  const VIN = DEFAULT_PROPS.vin

  function showRows(rows: FuelRecord[]): void {
    useFuelRecordsMock.mockReturnValue({
      data: { records: rows, total: rows.length, average_l_per_100km: null },
      isLoading: false,
      error: null,
    })
  }

  async function renderList(): Promise<void> {
    render(<FuelRecordList {...DEFAULT_PROPS} />, { wrapper: withConfirm })
    await waitFor(() => expect(apiGetMock).toHaveBeenCalledWith(`/vehicles/${VIN}`))
    await act(async () => {})
  }

  /** The Volume cell of the nth row on the page. */
  function volumeCell(row: number): HTMLElement {
    const headers = within(table()).getAllByRole('columnheader')
    const column = headers.findIndex((header) => header.textContent?.startsWith('fuelList.volumeUnit'))
    expect(column).toBeGreaterThanOrEqual(0)
    return within(within(table()).getAllByRole('row')[row + 1]).getAllByRole('cell')[column]
  }

  const badges = (cell: HTMLElement): string[] =>
    Array.from(within(cell).getByRole('group', { name: 'Fuels in this fill-up' }).children, (badge) => badge.textContent ?? '')

  const lined = (lines: FuelRecord['lines']): FuelRecord =>
    ({ ...record, id: 31, liters: '46.400', is_hauling: false, lines }) as unknown as FuelRecord

  it('shows one badge per fuel under the total, in pump order', async () => {
    showRows([
      lined([
        { fuel_type: 'e85', ethanol_pct: 70, liters: '26.500', price_per_unit: '1.0000', cost: '26.50' },
        { fuel_type: 'gasoline', ethanol_pct: 10, liters: '19.900', price_per_unit: '1.0000', cost: '19.90' },
      ]),
    ])
    await renderList()
    expect(volumeCell(0)).toHaveTextContent(/^46\.40 L/)
    expect(badges(volumeCell(0))).toEqual(['E70 26.5 L', 'E10 19.9 L'])
  })

  it('names a fuel with no ethanol figure by its fuel', async () => {
    showRows([
      lined([
        { fuel_type: 'e85', ethanol_pct: null, liters: '26.500', price_per_unit: '1.0000', cost: '26.50' },
        { fuel_type: 'gasoline', ethanol_pct: null, liters: '19.900', price_per_unit: '1.0000', cost: '19.90' },
      ]),
    ])
    await renderList()
    expect(badges(volumeCell(0))).toEqual(['E85 26.5 L', 'Gasoline 19.9 L'])
  })

  it('reads the litres in the reader\'s gallon', async () => {
    unitPrefMock.units = UK_IMPERIAL_UNITS
    showRows([
      lined([
        { fuel_type: 'e85', ethanol_pct: 70, liters: '27.277', price_per_unit: '1.0000', cost: '27.28' },
        { fuel_type: 'gasoline', ethanol_pct: 10, liters: '18.184', price_per_unit: '1.0000', cost: '18.18' },
      ]),
    ])
    await renderList()
    expect(badges(volumeCell(0))).toEqual(['E70 6.0 gal (UK)', 'E10 4.0 gal (UK)'])
  })

  // Regression guards, these two: nothing drew badges before Task 8.
  it('a single fill shows no badge', async () => {
    showRows([{ ...record, lines: [] } as FuelRecord])
    await renderList()
    expect(volumeCell(0)).toHaveTextContent(/^47\.32 L$/)
    expect(within(volumeCell(0)).queryByRole('group')).not.toBeInTheDocument()
  })

  it('a record with no lines key, cached from before, reads as a single fill', async () => {
    const { lines: _lines, ...older } = record
    showRows([older as FuelRecord])
    await renderList()
    expect(volumeCell(0)).toHaveTextContent(/^47\.32 L$/)
    expect(within(volumeCell(0)).queryByRole('group')).not.toBeInTheDocument()
  })
})
