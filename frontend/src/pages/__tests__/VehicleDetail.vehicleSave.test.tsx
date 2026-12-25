/**
 * Every vehicle save on the vehicle page goes through one handler (#172).
 *
 * Each of the five sidecars hands VehicleDetail the server's fresh row, which
 * can carry an odometer unit changed on another device. That row must reach
 * the offline copy and the Quick Entry list, or the NEXT form opens in the old
 * unit. A unit change repaints the page in place; an open form keeps the unit
 * it opened with, and its draft (R4).
 *
 * The sidecars and the overview tab are replaced by buttons that call their
 * save callback with the vehicle they were given plus `writer.next`, and the
 * odometer tab by a probe holding local state next to the REAL odometer form.
 * The REAL `useUnitPreference` runs (only `AuthContext` is mocked), so both
 * read the true scope.
 */
import { describe, it, expect, vi, beforeEach, type MockInstance } from 'vitest'
import { act, render, screen, fireEvent, waitFor } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { METRIC_UNITS } from '../../__tests__/factories'

const writer = vi.hoisted(() => ({
  next: { distance_unit: 'mi', nickname: 'Test Car' } as Partial<Vehicle>,
}))

// Whose offline data this render was for, and whose it is now. A test flips
// `live` to play an account switch the page hasn't caught up with yet (#332).
// `current` is one function for the whole file, like the real context's.
const owner = vi.hoisted(() => {
  const o = { rendered: '1' as string | null, live: '1' as string | null, current: () => o.live }
  return o
})

// The equipment drawer's save callback from the last render, for a test that
// fires it after the page has gone.
const lastSave = vi.hoisted(() => ({ onUpdated: null as ((v: unknown) => void) | null }))

type WriterProps = {
  vehicle: Record<string, unknown>
  onUpdated?: (v: unknown) => void
  onVehicleUpdated?: (v: unknown) => void
  onUploadWindowSticker?: () => void
  onImportRegistrationCertificate?: () => void
}

// What the page handed the sticker upload last time it rendered.
type StickerProps = { hasExistingSticker?: boolean; onClose: (uploaded: boolean) => void }
const sticker = vi.hoisted(() => ({ props: null as StickerProps | null }))

vi.mock('../../components/vehicle-detail/EquipmentDrawer', () => ({
  default: (p: WriterProps) => {
    lastSave.onUpdated = p.onUpdated ?? null
    return <button onClick={() => p.onUpdated?.({ ...p.vehicle, ...writer.next })}>save-equipment</button>
  },
}))
vi.mock('../../components/vehicle-detail/PricingDrawer', () => ({
  default: (p: WriterProps) => (
    <button onClick={() => p.onUpdated?.({ ...p.vehicle, ...writer.next })}>save-pricing</button>
  ),
}))
vi.mock('../../components/vehicle-detail/VehicleFieldsDrawer', () => ({
  default: (p: WriterProps) => (
    <button onClick={() => p.onUpdated?.({ ...p.vehicle, ...writer.next })}>save-fields</button>
  ),
}))
vi.mock('../../components/vehicle-detail/VehicleEditDrawer', () => ({
  default: (p: WriterProps) => (
    <>
      <button onClick={() => p.onUpdated?.({ ...p.vehicle, ...writer.next })}>save-edit</button>
      <button onClick={() => p.onUploadWindowSticker?.()}>open-sticker</button>
      <button onClick={() => p.onImportRegistrationCertificate?.()}>open-certificate</button>
    </>
  ),
}))
// The certificate drawer answers with whatever outcome the test sets here.
const certificate = vi.hoisted(() => ({ result: null as unknown }))
vi.mock('../../components/RegistrationCertificateImport', () => ({
  RegistrationCertificateDrawer: (p: { onImported: (result: unknown) => void }) => (
    <button onClick={() => p.onImported(certificate.result)}>import-certificate</button>
  ),
}))
vi.mock('../../components/vehicle-detail/VehicleOverviewTab', () => ({
  default: (p: WriterProps) => (
    <button onClick={() => p.onVehicleUpdated?.({ ...p.vehicle, ...writer.next })}>save-specs</button>
  ),
}))
const odometerCreate = vi.hoisted(() => vi.fn().mockResolvedValue({}))
vi.mock('../../hooks/queries/useOdometerRecords', () => ({
  useCreateOdometerRecord: () => ({ mutateAsync: odometerCreate }),
  useUpdateOdometerRecord: () => ({ mutateAsync: vi.fn() }),
}))
vi.mock('../../components/tabs/OdometerTab', async () => {
  const { useState } = await import('react')
  const { useUnitPreference } = await import('../../hooks/useUnitPreference')
  const { default: OdometerRecordForm } = await import('../../components/OdometerRecordForm')
  return {
    default: function OdometerProbe() {
      const [count, setCount] = useState(0)
      const unit = useUnitPreference().units.distance
      return (
        <div>
          <span data-testid="probe-unit">{unit}</span>
          <span data-testid="probe-count">{count}</span>
          <button onClick={() => setCount((n) => n + 1)}>bump</button>
          <OdometerRecordForm vin="TEST12345678901234" onClose={() => {}} onSuccess={() => {}} />
        </div>
      )
    },
  }
})

vi.mock('../../components/tabs/ServiceTab', () => ({ default: () => <div>ServiceTab</div> }))
vi.mock('../../components/tabs/FuelTab', () => ({ default: () => <div>FuelTab</div> }))
vi.mock('../../components/tabs/HoursTab', () => ({ default: () => <div>HoursTab</div> }))
vi.mock('../../components/tabs/PhotosTab', () => ({ default: () => <div>PhotosTab</div> }))
vi.mock('../../components/tabs/DocumentsTab', () => ({ default: () => <div>DocumentsTab</div> }))
vi.mock('../../components/tabs/NotesTab', () => ({ default: () => <div>NotesTab</div> }))
vi.mock('../../components/tabs/WarrantiesTab', () => ({ default: () => <div>WarrantiesTab</div> }))
vi.mock('../../components/tabs/InsuranceTab', () => ({ default: () => <div>InsuranceTab</div> }))
vi.mock('../../components/tabs/ReportsTab', () => ({ default: () => <div>ReportsTab</div> }))
vi.mock('../../components/tabs/TollsTab', () => ({ default: () => <div>TollsTab</div> }))
vi.mock('../../components/tabs/SafetyTab', () => ({ default: () => <div>SafetyTab</div> }))
vi.mock('../../components/tabs/SpotRentalsTab', () => ({ default: () => <div>SpotRentalsTab</div> }))
vi.mock('../../components/tabs/PropaneTab', () => ({ default: () => <div>PropaneTab</div> }))
vi.mock('../../components/tabs/DEFTab', () => ({ default: () => <div>DEFTab</div> }))
vi.mock('../../components/ReminderList', () => ({ default: () => <div>ReminderList</div> }))
vi.mock('../../components/tabs/LiveLinkLiveTab', () => ({ default: () => <div>LiveLinkLiveTab</div> }))
vi.mock('../../components/tabs/LiveLinkDTCsTab', () => ({ default: () => <div>LiveLinkDTCsTab</div> }))
vi.mock('../../components/tabs/LiveLinkSessionsTab', () => ({ default: () => <div>LiveLinkSessionsTab</div> }))
vi.mock('../../components/tabs/LiveLinkChartsTab', () => ({ default: () => <div>LiveLinkChartsTab</div> }))
vi.mock('../../components/TaxRecordList', () => ({ default: () => <div>TaxRecordList</div> }))
vi.mock('../../components/WindowStickerUpload', () => ({
  default: (p: StickerProps) => {
    sticker.props = p
    return <div>WindowStickerUpload</div>
  },
}))
vi.mock('../../components/modals/VehicleRemoveModal', () => ({ default: () => null }))
vi.mock('../../components/modals/VehicleTransferWizard', () => ({ default: () => null }))
vi.mock('../../components/modals/VehicleSharingModal', () => ({ default: () => null }))
vi.mock('../../components/TransferHistorySection', () => ({ default: () => <div>TransferHistory</div> }))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
vi.mock('../../services/vehicleService', () => ({
  default: {
    get: vi.fn(),
    getDetailStats: vi.fn(),
    list: vi.fn().mockResolvedValue({ vehicles: [] }),
    getTrailerDetails: vi.fn().mockResolvedValue({}),
    listTowedTrailers: vi.fn().mockResolvedValue([]),
  },
}))
vi.mock('../../services/livelinkService', () => ({
  livelinkService: { getVehicleStatus: vi.fn() },
}))
vi.mock('../../services/api', () => ({
  default: {
    get: vi.fn().mockResolvedValue({ data: {} }),
    post: vi.fn(),
    interceptors: { request: { use: vi.fn() }, response: { use: vi.fn() } },
    defaults: { headers: { common: {} } },
  },
}))
vi.mock('../../hooks/useOnlineStatus', () => ({ useOnlineStatus: vi.fn(() => true) }))
vi.mock('../../contexts/AuthContext', () => ({
  useAuth: vi.fn(() => ({
    user: { id: 1, unit_preference: 'metric', show_both_units: false, resolved_units: METRIC_UNITS },
    isAuthenticated: true,
    isAdmin: false,
    defaultUnitPrefs: null,
    householdTimeZone: null,
    refreshUser: vi.fn(),
    refreshPublicSettings: vi.fn(),
    offlineOwner: owner.rendered,
    currentOwner: owner.current,
  })),
}))

import vehicleService from '../../services/vehicleService'
import { livelinkService } from '../../services/livelinkService'
import type { Vehicle, VehicleType } from '../../types/vehicle'
import type { QuickEntryVehicle } from '../../hooks/queries/useQuickEntryVehicles'
import type { RegistrationImportResponse } from '../../services/registrationCertificateService'
import { vehicleQueryKey } from '../../hooks/queries/useVehicle'
import { readCachedVehicle } from '../../utils/vehicleCache'
import VehicleDetail from '../VehicleDetail'
import { withConfirm } from '../../__tests__/confirmHelpers'

const VIN = 'TEST12345678901234'
const vehicle: Vehicle = {
  vin: VIN,
  identifier_type: 'vin',
  has_vin: true,
  is_flex_fuel: false,
  nickname: 'Test Car',
  vehicle_type: 'Car' as VehicleType,
  usage_unit: 'distance',
  secondary_usage_enabled: false,
  created_at: '2024-01-15T00:00:00Z',
  archived_visible: true,
  location_tracking_enabled: true,
  distance_unit: null,
  wheel_layout: null,
  effective_wheel_layout: 'four',
  default_wheel_layout: 'four',
  brakes_tracked: true,
}

const qeRow = (vin: string): QuickEntryVehicle => ({
  vin,
  nickname: vin,
  year: null,
  make: null,
  model: null,
  vehicle_type: 'Car',
  usage_unit: 'distance',
  secondary_usage_enabled: false,
  thumbnail_url: null,
  distance_unit: null,
  wheel_layout: null,
  effective_wheel_layout: 'four',
  brakes_tracked: true,
})

function pageTree(client: QueryClient, path = `/vehicles/${VIN}`) {
  return (
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/vehicles/:vin" element={<VehicleDetail />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>
  )
}

function renderPage(client: QueryClient, path = `/vehicles/${VIN}`) {
  return render(pageTree(client, path), { wrapper: withConfirm })
}

/** Account 2 takes over this tab's offline data. */
function switchToAccount2(): void {
  owner.rendered = '2'
  owner.live = '2'
  localStorage.setItem('offline-data-owner', '2')
}

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  localStorage.setItem('offline-data-owner', '1')
  owner.rendered = '1'
  owner.live = '1'
  lastSave.onUpdated = null
  sticker.props = null
  writer.next = { distance_unit: 'mi', nickname: 'Test Car' }
  vi.mocked(vehicleService.get).mockResolvedValue(vehicle)
  vi.mocked(vehicleService.getDetailStats).mockRejectedValue(new Error('no stats'))
  vi.mocked(livelinkService.getVehicleStatus).mockResolvedValue({
    vin: VIN,
    device_id: null,
    capabilities: [],
    device_status: 'offline',
    online: false,
    ecu_status: 'unknown',
    latest_values: [],
  } as never)
})

describe('one save handler for every vehicle writer', () => {
  it.each(['equipment', 'pricing', 'fields', 'edit', 'specs'])(
    'a %s save refreshes the offline copy and the Quick Entry row',
    async (name) => {
      const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
      client.setQueryData<QuickEntryVehicle[]>(['quickEntryVehicles'], [qeRow(VIN), qeRow('OTHERVIN000000001')])
      renderPage(client)

      fireEvent.click(await screen.findByText(`save-${name}`))

      await waitFor(() => expect(readCachedVehicle('1', VIN)?.distance_unit).toBe('mi'))
      const rows = client.getQueryData<QuickEntryVehicle[]>(['quickEntryVehicles'])!
      expect(rows.find((r) => r.vin === VIN)?.distance_unit).toBe('mi')
      expect(rows.find((r) => r.vin === 'OTHERVIN000000001')?.distance_unit).toBeNull()
    },
  )

  it('a wheel layout change reaches the Quick Entry row before its refetch', async () => {
    // Quick Entry serves the cached row first, and its tire check and brakes
    // follow the layout, so a `none` override must not offer them meanwhile.
    writer.next = { distance_unit: 'mi', wheel_layout: 'none', effective_wheel_layout: 'none' }
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    client.setQueryData<QuickEntryVehicle[]>(['quickEntryVehicles'], [qeRow(VIN)])
    renderPage(client)

    fireEvent.click(await screen.findByText('save-fields'))

    await waitFor(() => expect(readCachedVehicle('1', VIN)?.distance_unit).toBe('mi'))
    const row = client.getQueryData<QuickEntryVehicle[]>(['quickEntryVehicles'])![0]
    expect([row.wheel_layout, row.effective_wheel_layout]).toEqual(['none', 'none'])
  })

  it('a brakes change reaches the Quick Entry row before its refetch', async () => {
    // Same deal for brakes: a trailer switched to Brake Type None must not
    // offer them from the cached row.
    vi.mocked(vehicleService.get).mockResolvedValue({
      ...vehicle,
      vehicle_type: 'Trailer',
      effective_wheel_layout: 'trailer_single',
      default_wheel_layout: 'trailer_single',
    })
    writer.next = { distance_unit: 'mi', brakes_tracked: false }
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    client.setQueryData<QuickEntryVehicle[]>(['quickEntryVehicles'], [
      { ...qeRow(VIN), vehicle_type: 'Trailer', effective_wheel_layout: 'trailer_single' },
    ])
    renderPage(client)

    fireEvent.click(await screen.findByText('save-fields'))

    await waitFor(() => expect(readCachedVehicle('1', VIN)?.distance_unit).toBe('mi'))
    const row = client.getQueryData<QuickEntryVehicle[]>(['quickEntryVehicles'])![0]
    expect(row.brakes_tracked).toBe(false)
  })

  it('never creates a Quick Entry list that was not cached', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    renderPage(client)

    fireEvent.click(await screen.findByText('save-edit'))

    await waitFor(() => expect(readCachedVehicle('1', VIN)?.distance_unit).toBe('mi'))
    expect(client.getQueryData(['quickEntryVehicles'])).toBeUndefined()
  })
})

describe('a unit change repaints the page in place', () => {
  const odometerLabel = (): string =>
    document.querySelector('label[for="odometer_km"]')?.textContent ?? ''
  const odometerField = (): HTMLInputElement =>
    document.getElementById('odometer_km') as HTMLInputElement

  it('an open tab re-reads the new unit and keeps its state; so does a same-unit save', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    renderPage(client, `/vehicles/${VIN}?tab=odometer`)

    expect(await screen.findByTestId('probe-unit')).toHaveTextContent('km')
    fireEvent.click(screen.getByText('bump'))
    expect(screen.getByTestId('probe-count')).toHaveTextContent('1')

    // A save that lands with a new unit repaints; nothing remounts.
    fireEvent.click(screen.getByText('save-edit'))
    await waitFor(() => expect(screen.getByTestId('probe-unit')).toHaveTextContent('mi'))
    expect(screen.getByTestId('probe-count')).toHaveTextContent('1')

    writer.next = { distance_unit: 'mi', nickname: 'Renamed' }
    fireEvent.click(screen.getByText('save-edit'))
    await waitFor(() => expect(readCachedVehicle('1', VIN)?.nickname).toBe('Renamed'))
    expect(screen.getByTestId('probe-count')).toHaveTextContent('1')
  })

  it('an open record form keeps its draft and its unit through a vehicle unit change', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    renderPage(client, `/vehicles/${VIN}?tab=odometer`)
    await screen.findByTestId('probe-unit')
    expect(odometerLabel()).toMatch(/\(km\)/)
    fireEvent.change(document.getElementById('date')!, { target: { value: '2026-03-01' } })
    fireEvent.change(odometerField(), { target: { value: '50000' } })

    // Another device switched this vehicle to miles; the save lands mid-entry.
    fireEvent.click(screen.getByText('save-edit'))
    await waitFor(() => expect(screen.getByTestId('probe-unit')).toHaveTextContent('mi'))

    expect(odometerField().value).toBe('50000')
    expect(odometerLabel()).toMatch(/\(km\)/)
    fireEvent.click(screen.getByRole('button', { name: 'common:create' }))
    await waitFor(() => expect(odometerCreate).toHaveBeenCalledTimes(1))
    // Typed as km, stored as km.
    expect(odometerCreate.mock.calls[0][0].odometer_km).toBe(50000)
  })
})

describe('the window sticker upload', () => {
  const openSticker = async (): Promise<StickerProps> => {
    fireEvent.click(await screen.findByText('open-sticker'))
    await screen.findByText('WindowStickerUpload')
    return sticker.props!
  }

  it('is told a sticker is on file when the vehicle has one', async () => {
    vi.mocked(vehicleService.get).mockResolvedValue({
      ...vehicle,
      window_sticker_file_path: '/data/documents/TEST/window_sticker_a.pdf',
    })
    renderPage(new QueryClient({ defaultOptions: { queries: { retry: false } } }))

    expect((await openSticker()).hasExistingSticker).toBe(true)
  })

  it('is told there is none when the vehicle has no sticker path', async () => {
    renderPage(new QueryClient({ defaultOptions: { queries: { retry: false } } }))

    expect((await openSticker()).hasExistingSticker).toBe(false)
  })

  it('reloads the vehicle on a close after an upload, and only then', async () => {
    renderPage(new QueryClient({ defaultOptions: { queries: { retry: false } } }))

    const first = await openSticker()
    act(() => first.onClose(false))
    await waitFor(() => expect(screen.queryByText('WindowStickerUpload')).not.toBeInTheDocument())
    expect(vehicleService.get).toHaveBeenCalledTimes(1)

    // The upload committed before the review, so the page has to catch up.
    const second = await openSticker()
    act(() => second.onClose(true))
    await waitFor(() => expect(vehicleService.get).toHaveBeenCalledTimes(2))
    expect(screen.queryByText('WindowStickerUpload')).not.toBeInTheDocument()
  })
})

describe('a vehicle save refreshes the tire and brake lists (#217, #202)', () => {
  it.each(['tires', 'brakes'])(
    'so switching distance or hours tracking reaches the %s dialogs and figures',
    async (key) => {
      const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
      const invalidate = vi.spyOn(client, 'invalidateQueries')
      renderPage(client)
      fireEvent.click(await screen.findByText('save-edit'))
      await waitFor(() => expect(invalidate).toHaveBeenCalledWith({ queryKey: [key, VIN] }))
    }
  )
})

describe('every vehicle save refreshes the reminders and the hero', () => {
  // The server can close, raise or re-date reminders in any save: the brake ones
  // on a move into or out of a trailer, the inspection one on a date, country,
  // type or fuel. Which keys the drawer sent decides that, so the page doesn't guess.
  const saveAndWatch = async (
    from: string,
    next: Partial<Vehicle>,
  ): Promise<MockInstance<QueryClient['invalidateQueries']>> => {
    vi.mocked(vehicleService.get).mockResolvedValue({ ...vehicle, vehicle_type: from as VehicleType })
    writer.next = next
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const invalidate = vi.spyOn(client, 'invalidateQueries')
    renderPage(client)

    fireEvent.click(await screen.findByText('save-fields'))

    await waitFor(() => expect(readCachedVehicle('1', VIN)).toMatchObject(next))
    return invalidate
  }

  it.each([
    ['FifthWheel', 'Car'],
    ['Car', 'Trailer'],
  ])('%s to %s, which moves the brakes', async (from, to) => {
    const invalidate = await saveAndWatch(from, { vehicle_type: to as VehicleType })
    for (const key of ['brakes', 'reminders', 'vehicleDetailStats']) {
      expect(invalidate).toHaveBeenCalledWith({ queryKey: [key, VIN] })
    }
  })

  it.each([
    ['Car', 'Truck'],
    ['FifthWheel', 'FifthWheel'],
  ])('%s to %s too, which moves no brakes', async (from, to) => {
    const invalidate = await saveAndWatch(from, { vehicle_type: to as VehicleType, nickname: 'Renamed' })
    for (const key of ['brakes', 'reminders', 'vehicleDetailStats']) {
      expect(invalidate).toHaveBeenCalledWith({ queryKey: [key, VIN] })
    }
  })

  it('a Car save that only moves the inspection due date', async () => {
    // The server re-dates the inspection reminder in that save, and the type never moved.
    const invalidate = await saveAndWatch('Car', { inspection_due_date: '2027-03-01' })
    for (const key of ['reminders', 'vehicleDetailStats']) {
      expect(invalidate).toHaveBeenCalledWith({ queryKey: [key, VIN] })
    }
  })

  it('a Car save that only moves the inspection due date refreshes the compliance panel too', async () => {
    // Its next inspection is that reminder, and its zone class reads the same fields.
    const invalidate = await saveAndWatch('Car', { inspection_due_date: '2027-03-01' })
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ['vehicle-compliance', VIN] })
  })
})

describe('a registration certificate import is a vehicle save too', () => {
  // It can retype the vehicle or move its inspection deadline on the server, so the
  // reloaded row goes through the same handling as a drawer save.
  const importAndWatch = async (
    before: Partial<Vehicle>,
    after: Partial<Vehicle>,
    outcome: Partial<RegistrationImportResponse>,
    reloadFails = false,
  ): Promise<{ client: QueryClient; invalidate: MockInstance<QueryClient['invalidateQueries']> }> => {
    const get = vi.mocked(vehicleService.get).mockResolvedValueOnce({ ...vehicle, ...before })
    if (reloadFails) get.mockRejectedValue(new Error('Service Unavailable'))
    else get.mockResolvedValue({ ...vehicle, ...before, ...after })
    certificate.result = {
      document: { id: 1 },
      applied: [],
      skipped: [],
      inspection_due_recorded: false,
      taxes_created: [],
      parse: {},
      ...outcome,
    }
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    client.setQueryData<QuickEntryVehicle[]>(['quickEntryVehicles'], [{ ...qeRow(VIN), ...before }])
    const invalidate = vi.spyOn(client, 'invalidateQueries')
    renderPage(client)

    fireEvent.click(await screen.findByText('open-certificate'))
    fireEvent.click(await screen.findByText('import-certificate'))

    await waitFor(() => expect(vehicleService.get).toHaveBeenCalledTimes(2))
    return { client, invalidate }
  }

  it('a FifthWheel the certificate retypes into a Car', async () => {
    const { client, invalidate } = await importAndWatch(
      { vehicle_type: 'FifthWheel', effective_wheel_layout: 'trailer_tandem', default_wheel_layout: 'trailer_tandem' },
      { vehicle_type: 'Car', effective_wheel_layout: 'four', default_wheel_layout: 'four' },
      { applied: ['vehicle_type'] },
    )

    await waitFor(() => expect(invalidate).toHaveBeenCalledWith({ queryKey: ['reminders', VIN] }))
    for (const key of ['tires', 'brakes', 'vehicleDetailStats']) {
      expect(invalidate).toHaveBeenCalledWith({ queryKey: [key, VIN] })
    }
    // The Quick Entry row, the query cache and the offline copy all get the new row.
    expect(client.getQueryData<QuickEntryVehicle[]>(['quickEntryVehicles'])![0].effective_wheel_layout).toBe('four')
    expect(client.getQueryData<Vehicle>(vehicleQueryKey(VIN))?.vehicle_type).toBe('Car')
    expect(readCachedVehicle('1', VIN)?.vehicle_type).toBe('Car')
  })

  it('a Car whose inspection deadline the certificate moves', async () => {
    // No type change, and nothing in `applied`: X.1 is recorded on its own.
    const { invalidate } = await importAndWatch({}, { inspection_due_date: '2027-03-01' }, {
      inspection_due_recorded: true,
    })

    await waitFor(() => expect(invalidate).toHaveBeenCalledWith({ queryKey: ['reminders', VIN] }))
    for (const key of ['vehicleDetailStats', 'vehicle-compliance']) {
      expect(invalidate).toHaveBeenCalledWith({ queryKey: [key, VIN] })
    }
  })

  it('a write whose reload fails still refreshes the views the write moved', async () => {
    // The server has the new deadline either way; only the row didn't come back.
    const { client, invalidate } = await importAndWatch({}, {}, { inspection_due_recorded: true }, true)

    await waitFor(() => expect(invalidate).toHaveBeenCalledWith({ queryKey: ['reminders', VIN] }))
    for (const key of ['tires', 'brakes', 'vehicleDetailStats', 'vehicle-compliance']) {
      expect(invalidate).toHaveBeenCalledWith({ queryKey: [key, VIN] })
    }
    // No row came back, so none goes into the query cache.
    expect(client.getQueryData(vehicleQueryKey(VIN))).toBeUndefined()
  })

  it('files the certificate under Documents, and one that wrote nothing on the vehicle stops there', async () => {
    const { invalidate } = await importAndWatch({}, {}, { skipped: ['make'] })

    await waitFor(() => expect(invalidate).toHaveBeenCalledWith({ queryKey: ['documents', VIN] }))
    for (const key of ['reminders', 'vehicleDetailStats']) {
      expect(invalidate).not.toHaveBeenCalledWith({ queryKey: [key, VIN] })
    }
  })
})

// #332: the page's offline copy and query cache belong to one account. A load
// or a save that answers after another account took over must not land.
describe('a vehicle answer that lands after an account switch', () => {
  it('a save that answers after the page left for another account changes nothing', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    client.setQueryData<QuickEntryVehicle[]>(['quickEntryVehicles'], [qeRow(VIN)])
    const { unmount } = renderPage(client)
    await screen.findByText('save-equipment')
    const save = lastSave.onUpdated!

    // Account 1's save is still out when the page goes and account 2 signs in.
    unmount()
    switchToAccount2()
    act(() => save({ ...vehicle, distance_unit: 'mi' }))

    expect(client.getQueryData(vehicleQueryKey(VIN))).toBeUndefined()
    expect(client.getQueryData<QuickEntryVehicle[]>(['quickEntryVehicles'])![0].distance_unit).toBeNull()
    expect(localStorage.getItem(`vehicle-cache-2-${VIN}`)).toBeNull()
  })

  it('a load for the last account that answers after the switch is never shown', async () => {
    let answerForAccount1!: (v: Vehicle) => void
    let answerForAccount2!: (v: Vehicle) => void
    vi.mocked(vehicleService.get)
      .mockReturnValueOnce(new Promise<Vehicle>((resolve) => { answerForAccount1 = resolve }))
      .mockReturnValueOnce(new Promise<Vehicle>((resolve) => { answerForAccount2 = resolve }))
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const { rerender } = renderPage(client)

    switchToAccount2()
    rerender(pageTree(client))
    await waitFor(() => expect(vehicleService.get).toHaveBeenCalledTimes(2))

    // The dropped answer leaves the spinner to account 2's load.
    await act(async () => answerForAccount1({ ...vehicle, nickname: 'First Car' }))
    expect(screen.getByText('detail.loading')).toBeInTheDocument()
    expect(screen.queryByText('First Car')).not.toBeInTheDocument()

    await act(async () => answerForAccount2({ ...vehicle, nickname: 'Second Car' }))
    expect(await screen.findByText('Second Car')).toBeInTheDocument()
    expect(screen.queryByText('First Car')).not.toBeInTheDocument()
    expect(readCachedVehicle('2', VIN)?.nickname).toBe('Second Car')
  })

  it("a load for the last account that answers after account 2's never replaces it", async () => {
    let answerForAccount1!: (v: Vehicle) => void
    vi.mocked(vehicleService.get)
      .mockReturnValueOnce(new Promise<Vehicle>((resolve) => { answerForAccount1 = resolve }))
      .mockResolvedValueOnce({ ...vehicle, nickname: 'Second Car' })
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const { rerender } = renderPage(client)

    switchToAccount2()
    rerender(pageTree(client))
    expect(await screen.findByText('Second Car')).toBeInTheDocument()

    await act(async () => answerForAccount1({ ...vehicle, nickname: 'First Car' }))
    expect(screen.queryByText('First Car')).not.toBeInTheDocument()
    expect(screen.getByText('Second Car')).toBeInTheDocument()
  })

  it("a failed load for the last account that answers after the switch doesn't show its error", async () => {
    let failForAccount1!: (error: unknown) => void
    vi.mocked(vehicleService.get)
      .mockReturnValueOnce(new Promise<Vehicle>((_resolve, reject) => { failForAccount1 = reject }))
      .mockResolvedValueOnce({ ...vehicle, nickname: 'Second Car' })
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const { rerender } = renderPage(client)

    switchToAccount2()
    rerender(pageTree(client))
    expect(await screen.findByText('Second Car')).toBeInTheDocument()

    await act(async () => failForAccount1(new Error('Network Error')))
    expect(screen.getByText('Second Car')).toBeInTheDocument()
    expect(screen.queryByText(/detail\.misc\.loadAction/)).not.toBeInTheDocument()
  })

  // Codex R1-M1 / Fable F-1: an upload, import or transfer started before the
  // switch finishes after it, and calls the reload from its own render.
  it("a reload from before the switch, called after account 2's page loaded, leaves it alone", async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const { rerender } = renderPage(client)
    fireEvent.click(await screen.findByText('open-sticker'))
    await screen.findByText('WindowStickerUpload')
    const closeFromAccount1 = sticker.props!.onClose

    vi.mocked(vehicleService.get).mockResolvedValue({ ...vehicle, nickname: 'Second Car' })
    switchToAccount2()
    rerender(pageTree(client))
    expect(await screen.findByText('Second Car')).toBeInTheDocument()
    const loads = vi.mocked(vehicleService.get).mock.calls.length

    await act(async () => closeFromAccount1(true))
    await act(async () => {})

    // red (76355656): it put the spinner up and its own stale check kept it there.
    expect(screen.queryByText('detail.loading')).not.toBeInTheDocument()
    expect(screen.getByText('Second Car')).toBeInTheDocument()
    expect(vi.mocked(vehicleService.get).mock.calls.length).toBe(loads)
  })

  // A tab whose sign-in check never named anybody has no offline owner, and
  // the page still has to work. The loading and saving were fine on 983fdd2b;
  // the copy is what changed.
  it('with no offline owner the page still loads and saves, and keeps no copy', async () => {
    owner.rendered = null
    owner.live = null
    localStorage.removeItem('offline-data-owner')
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    renderPage(client)

    fireEvent.click(await screen.findByText('save-equipment'))

    await waitFor(() => expect(client.getQueryData<Vehicle>(vehicleQueryKey(VIN))?.distance_unit).toBe('mi'))
    // red (983fdd2b): it kept one under the VIN alone, for whoever came next.
    expect(Object.keys(localStorage).filter((k) => k.startsWith('vehicle-cache'))).toEqual([])
  })
})
