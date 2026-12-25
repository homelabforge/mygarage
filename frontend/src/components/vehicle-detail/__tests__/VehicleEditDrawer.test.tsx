import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import type { ComponentProps } from 'react'
import { screen, fireEvent, waitFor } from '@testing-library/react'
import { renderWithQueryClient } from '@/__tests__/queryClient'
import { MemoryRouter } from 'react-router-dom'
import { FUEL_TYPE_VALUES } from '../../../constants/fuel'
import type { Vehicle, VehicleDetailStats } from '../../../types/vehicle'

vi.mock('../../../services/api', () => ({
  default: {
    get: vi.fn(),
    put: vi.fn().mockResolvedValue({ data: {} }),
  },
}))

vi.mock('sonner', () => ({ toast: { error: vi.fn(), success: vi.fn() } }))

// Requires AuthProvider otherwise: same mock pattern as ServiceVisitForm.test.tsx
const unitPrefMock = vi.hoisted(() => ({
  system: 'metric' as 'metric' | 'imperial',
  showBoth: false,
  // Set to pin an exact resolved set (a `gal_uk` user, say); left null the set
  // follows `system`, the way the real hook derives both on one rung.
  units: null as null | import('@/types/units').UnitSet,
}))
vi.mock('../../../hooks/useUnitPreference', async () => {
  const { IMPERIAL_UNITS, METRIC_UNITS } = await import('@/__tests__/factories')
  const pref = () => ({
    system: unitPrefMock.system,
    showBoth: unitPrefMock.showBoth,
    units:
      unitPrefMock.units ??
      (unitPrefMock.system === 'imperial' ? IMPERIAL_UNITS : METRIC_UNITS),
  })
  // The odometer-unit select names the ACCOUNT's unit (#172).
  return { useUnitPreference: pref, useAccountUnitPreference: pref }
})

import { IMPERIAL_UNITS, UK_IMPERIAL_UNITS, makeDetailStats } from '../../../__tests__/factories'
import { binarySystemFor } from '../../../types/units'
import { toast } from 'sonner'
import { boundError, registeredFieldNames, submitAndSettle, validationError, dropQueuedOnces } from '../../../__tests__/serverErrors'
import api from '../../../services/api'
import VehicleEditDrawer from '../VehicleEditDrawer'

const mockedApi = vi.mocked(api)

const baseVehicle: Vehicle = {
  vin: 'TEST12345678901234',
  identifier_type: 'vin',
  has_vin: true,
  is_flex_fuel: false,
  nickname: 'Test Car',
  vehicle_type: 'Car',
  usage_unit: 'distance',
  secondary_usage_enabled: false,
  year: 2024,
  make: 'Toyota',
  model: 'Camry',
  created_at: '2024-01-15T00:00:00Z',
  archived_visible: true,
  fuel_type: 'diesel',
  location_tracking_enabled: true,
  wheel_layout: null,
  effective_wheel_layout: 'four',
  default_wheel_layout: 'four',
  brakes_tracked: true,
}

const baseDetailStats: VehicleDetailStats = makeDetailStats({ spent_this_year: '0', year: 2024 })

type DrawerProps = ComponentProps<typeof VehicleEditDrawer>
/** The three launcher callbacks: required props almost no test cares about. */
type LauncherProps = 'onDownloadWindowSticker' | 'onUploadWindowSticker' | 'onManageTorqueSources'

/**
 * Every render site goes through this. Two reasons it exists rather than each
 * test constructing the element inline: the window-sticker section renders a
 * react-router <Link>, so a bare render() throws "useHref() may be used only in
 * the context of a <Router>"; and the launcher callbacks are required props
 * that almost no test cares about. All are defaulted here and overridable.
 */
function drawerEl(
  props: Omit<DrawerProps, LauncherProps> & Partial<Pick<DrawerProps, LauncherProps>>,
) {
  return (
    <MemoryRouter>
      <VehicleEditDrawer
        onDownloadWindowSticker={vi.fn()}
        onUploadWindowSticker={vi.fn()}
        onManageTorqueSources={vi.fn()}
        {...props}
      />
    </MemoryRouter>
  )
}

// The drawer seeds from a fresh GET /vehicles/{vin} (not the possibly-stale
// `vehicle` prop; see the lost-update fix) in parallel with detail-stats, so
// the api mock discriminates by URL: detail-stats gets `detailStats`, the
// public settings (the window sticker switch) get `publicSettings`, and
// everything else (the vehicle refetch) gets `vehicle`. vehicleService.update()
// wraps api.put and returns response.data, so every existing `mockedApi.put`
// payload assertion still applies unchanged.
function renderVehicleEdit(
  vehicle: Vehicle,
  detailStats: VehicleDetailStats = baseDetailStats,
  publicSettings: { key: string; value: string }[] = [],
): {
  onClose: ReturnType<typeof vi.fn>
  onUpdated: ReturnType<typeof vi.fn>
} {
  mockedApi.get.mockImplementation((url: string) => {
    if (url.includes('detail-stats')) return Promise.resolve({ data: detailStats })
    if (url === '/settings/public') return Promise.resolve({ data: { settings: publicSettings } })
    return Promise.resolve({ data: vehicle })
  })
  const onClose = vi.fn()
  const onUpdated = vi.fn()
  renderWithQueryClient(drawerEl({ open: true, vin: vehicle.vin, vehicle, onClose, onUpdated }))
  return { onClose, onUpdated }
}

function renderVehicleEditWithStats(vehicle: Vehicle, detailStats: VehicleDetailStats): void {
  renderVehicleEdit(vehicle, detailStats)
}

// A rejection a failed test queued but never used mustn't reach the next one.
afterEach(dropQueuedOnces(mockedApi.put))

describe('VehicleEditDrawer — canonical fuel-type select', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('renders a select with the empty option plus all 10 canonical fuel types (motorized)', async () => {
    renderVehicleEdit(baseVehicle)

    const select = (await screen.findByLabelText('edit.fuelType')) as HTMLSelectElement
    const options = Array.from(select.options)

    expect(options).toHaveLength(FUEL_TYPE_VALUES.length + 1)
    expect(options[0].value).toBe('')

    FUEL_TYPE_VALUES.forEach((value, index) => {
      const option = options[index + 1]
      expect(option.value).toBe(value)
      // The option label is rendered via t(`forms:fuel.fuelTypes.${value}`);
      // under the vitest i18n mock (t: key => key) that resolves to the key.
      expect(option.textContent).toBe(`forms:fuel.fuelTypes.${value}`)
    })

    expect(select.value).toBe('diesel')
  })

  it('keeps working for the non-motorized (fifth wheel) propane path', async () => {
    renderVehicleEdit({
      ...baseVehicle,
      vehicle_type: 'FifthWheel',
      fuel_type: 'propane_lpg',
    })

    const select = (await screen.findByLabelText('edit.fuelType')) as HTMLSelectElement
    expect(select.value).toBe('propane_lpg')

    const options = Array.from(select.options).map((o) => o.value)
    expect(options).toContain('propane_lpg')
    expect(options).toHaveLength(FUEL_TYPE_VALUES.length + 1)
  })

  it('submits fuel_type as null (not omitted) when the empty option is selected', async () => {
    renderVehicleEdit(baseVehicle)

    const select = (await screen.findByLabelText('edit.fuelType')) as HTMLSelectElement
    fireEvent.change(select, { target: { value: '' } })

    const saveButton = screen.getByRole('button', { name: 'edit.saveChanges' })
    fireEvent.click(saveButton)

    await waitFor(() => expect(mockedApi.put).toHaveBeenCalled())

    const [, payload] = mockedApi.put.mock.calls[0]
    // `null` here (not `undefined`) matters: JSON.stringify drops
    // `undefined` properties, which would silently no-op against the
    // backend's `exclude_unset=True` partial-update logic. toMatchObject
    // distinguishes `null` from a missing/`undefined` key.
    expect(payload).toMatchObject({ fuel_type: null })
  })

  it('leaves an untouched fuel_type value unchanged on submit', async () => {
    renderVehicleEdit(baseVehicle)

    await screen.findByLabelText('edit.fuelType')

    const saveButton = screen.getByRole('button', { name: 'edit.saveChanges' })
    fireEvent.click(saveButton)

    await waitFor(() => expect(mockedApi.put).toHaveBeenCalled())

    const [, payload] = mockedApi.put.mock.calls[0]
    expect(payload).toMatchObject({ fuel_type: 'diesel' })
  })
})

describe('VehicleEditDrawer — clear-on-blank vs. NOT NULL required fields', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('blocks submit with a field error (no PUT) when nickname is cleared — NOT NULL column', async () => {
    renderVehicleEdit(baseVehicle)

    const nicknameInput = (await screen.findByLabelText(
      'edit.nickname *',
    )) as HTMLInputElement
    fireEvent.change(nicknameInput, { target: { value: '' } })

    const saveButton = screen.getByRole('button', { name: 'edit.saveChanges' })
    fireEvent.click(saveButton)

    // Client-side validation must reject the blank nickname: submitting
    // `nickname: null` would violate the NOT NULL DB column, 409, and roll
    // back the entire update (losing every other edited field).
    expect(await screen.findByText('Nickname is required')).toBeInTheDocument()
    expect(mockedApi.put).not.toHaveBeenCalled()
  })

  it('offers no blank vehicle_type option (NOT NULL column, matches the wizard)', async () => {
    renderVehicleEdit(baseVehicle)

    const select = (await screen.findByLabelText('edit.vehicleType')) as HTMLSelectElement
    const values = Array.from(select.options).map((o) => o.value)

    expect(values).not.toContain('')
    expect(select.value).toBe('Car')
  })

  // The API reads a stored type or usage mode it doesn't recognise as null.
  describe('a stored value the app does not recognise', () => {
    it('offers a Select type prompt for an unknown type instead of a blank select', async () => {
      renderVehicleEdit({ ...baseVehicle, vehicle_type: null })

      const select = (await screen.findByLabelText('edit.vehicleType')) as HTMLSelectElement

      expect(select.options[0].value).toBe('')
      expect(select.options[0].textContent).toBe('common:selectType')
      expect(select.value).toBe('')
    })

    it('will not save an unknown type until a real one is picked (guard)', async () => {
      // Guard, passes at t=0: the zod enum already refuses null.
      // Mutant: `.nullable()` on vehicleTypeSchema in schemas/vehicle.ts.
      renderVehicleEdit({ ...baseVehicle, vehicle_type: null })
      await screen.findByLabelText('edit.vehicleType')

      fireEvent.click(screen.getByRole('button', { name: 'edit.saveChanges' }))

      expect(await screen.findByText('Vehicle type is required')).toBeInTheDocument()
      expect(mockedApi.put).not.toHaveBeenCalled()

      fireEvent.change(screen.getByLabelText('edit.vehicleType'), { target: { value: 'Car' } })
      fireEvent.click(screen.getByRole('button', { name: 'edit.saveChanges' }))

      await waitFor(() => expect(mockedApi.put).toHaveBeenCalled())
      const body = mockedApi.put.mock.calls.at(-1)?.[1] as Record<string, unknown>
      expect(body.vehicle_type).toBe('Car')
    })

    it('seeds distance for an unknown usage mode (guard)', async () => {
      // Guard, passes at t=0: the seed already falls back to the column default.
      // Mutant: drop the `?? 'distance'` from the usage_unit seed.
      renderVehicleEdit({ ...baseVehicle, usage_unit: null })

      const select = (await screen.findByLabelText('edit.usageTracking')) as HTMLSelectElement

      expect(select.value).toBe('distance')
    })
  })
})

describe('VehicleEditDrawer — DEF tank capacity diesel-only gate', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  const dieselWithCapacity: Vehicle = {
    ...baseVehicle,
    fuel_type: 'diesel',
    def_tank_capacity_liters: '19.0',
  }

  it('keeps the DEF capacity input enabled while diesel stays selected', async () => {
    renderVehicleEdit(dieselWithCapacity)

    const capacityInput = (await screen.findByLabelText('edit.defTankCapacity (L)')) as HTMLInputElement
    expect(capacityInput).not.toBeDisabled()
    expect(screen.getByText('edit.defTankCapacityHint')).toBeInTheDocument()
    expect(screen.queryByText('edit.defCapacityRequiresDieselHint')).not.toBeInTheDocument()
    expect(screen.queryByText('edit.clearDefTankCapacity')).not.toBeInTheDocument()
  })

  it('disables the DEF capacity input and surfaces the clear-first hint when switching away from diesel', async () => {
    renderVehicleEdit(dieselWithCapacity)

    const select = (await screen.findByLabelText('edit.fuelType')) as HTMLSelectElement
    fireEvent.change(select, { target: { value: 'gasoline' } })

    const capacityInput = (await screen.findByLabelText('edit.defTankCapacity (L)')) as HTMLInputElement
    expect(capacityInput).toBeDisabled()
    expect(screen.getByText('edit.defCapacityRequiresDieselHint')).toBeInTheDocument()
    expect(screen.getByText('edit.clearDefTankCapacity')).toBeInTheDocument()
  })

  it('clearing the capacity after switching away from diesel hides the field and submits null', async () => {
    renderVehicleEdit(dieselWithCapacity)

    const select = (await screen.findByLabelText('edit.fuelType')) as HTMLSelectElement
    fireEvent.change(select, { target: { value: 'gasoline' } })

    const clearButton = await screen.findByText('edit.clearDefTankCapacity')
    fireEvent.click(clearButton)

    // The whole capacity block hides once DEF tracking is unchecked.
    expect(screen.queryByLabelText('edit.defTankCapacity (L)')).not.toBeInTheDocument()

    const saveButton = screen.getByRole('button', { name: 'edit.saveChanges' })
    fireEvent.click(saveButton)

    await waitFor(() => expect(mockedApi.put).toHaveBeenCalled())

    const [, payload] = mockedApi.put.mock.calls[0]
    expect(payload).toMatchObject({ fuel_type: 'gasoline', def_tank_capacity_liters: null })
  })
})

describe('VehicleEditDrawer — dual usage tracking (hours + distance)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('shows the Current Hours field when the primary usage unit is hours', async () => {
    renderVehicleEditWithStats(
      { ...baseVehicle, usage_unit: 'hours' },
      baseDetailStats,
    )

    expect(await screen.findByLabelText('edit.currentHours')).toBeInTheDocument()
  })

  it('shows the Current Hours field when primary is distance but secondary (hours) tracking is enabled', async () => {
    // The toggle seeds from the vehicle row; detail-stats echoes the same column.
    renderVehicleEditWithStats(
      { ...baseVehicle, usage_unit: 'distance', secondary_usage_enabled: true },
      { ...baseDetailStats, secondary_usage_enabled: true },
    )

    expect(await screen.findByLabelText('edit.currentHours')).toBeInTheDocument()
  })

  it('hides the Current Hours field for a distance-only vehicle (no secondary tracking)', async () => {
    renderVehicleEditWithStats(
      { ...baseVehicle, usage_unit: 'distance' },
      { ...baseDetailStats, secondary_usage_enabled: false },
    )

    // Wait for the form to finish loading before asserting absence.
    await screen.findByLabelText('edit.nickname *')
    expect(screen.queryByLabelText('edit.currentHours')).not.toBeInTheDocument()
  })

  it('labels the also-track toggle as "also track hours" for a distance-primary vehicle', async () => {
    renderVehicleEditWithStats(
      { ...baseVehicle, usage_unit: 'distance' },
      baseDetailStats,
    )

    expect(await screen.findByLabelText('edit.alsoTrackHours')).toBeInTheDocument()
    expect(screen.queryByLabelText('edit.alsoTrackDistance')).not.toBeInTheDocument()
  })

  it('labels the also-track toggle as "also track distance/odometer" for an hours-primary vehicle', async () => {
    renderVehicleEditWithStats(
      { ...baseVehicle, usage_unit: 'hours' },
      baseDetailStats,
    )

    expect(await screen.findByLabelText('edit.alsoTrackDistance')).toBeInTheDocument()
    expect(screen.queryByLabelText('edit.alsoTrackHours')).not.toBeInTheDocument()
  })

  it('toggling the also-track checkbox for a distance-primary vehicle reveals the Current Hours field', async () => {
    renderVehicleEditWithStats(
      { ...baseVehicle, usage_unit: 'distance' },
      { ...baseDetailStats, secondary_usage_enabled: false },
    )

    const toggle = (await screen.findByLabelText('edit.alsoTrackHours')) as HTMLInputElement
    expect(screen.queryByLabelText('edit.currentHours')).not.toBeInTheDocument()

    fireEvent.click(toggle)

    expect(await screen.findByLabelText('edit.currentHours')).toBeInTheDocument()
  })

  it('submits secondary_usage_enabled and current_hours in the payload', async () => {
    renderVehicleEditWithStats(
      { ...baseVehicle, usage_unit: 'hours' },
      { ...baseDetailStats, usage_unit: 'hours', latest_hours: '42.5' },
    )

    const hoursInput = (await screen.findByLabelText('edit.currentHours')) as HTMLInputElement
    fireEvent.change(hoursInput, { target: { value: '55.5' } })

    const saveButton = screen.getByRole('button', { name: 'edit.saveChanges' })
    fireEvent.click(saveButton)

    await waitFor(() => expect(mockedApi.put).toHaveBeenCalled())

    const [, payload] = mockedApi.put.mock.calls[0]
    expect(payload).toMatchObject({ secondary_usage_enabled: false, current_hours: 55.5 })
  })

  it('prefills Current Hours from detail-stats latest_hours, not the stale vehicle.current_hours column', async () => {
    renderVehicleEditWithStats(
      { ...baseVehicle, usage_unit: 'hours', current_hours: '999.9' },
      { ...baseDetailStats, usage_unit: 'hours', latest_hours: '42.5' },
    )

    const hoursInput = (await screen.findByLabelText('edit.currentHours')) as HTMLInputElement
    expect(hoursInput.value).toBe('42.5')
  })

  it('leaves Current Hours empty when detail-stats has no latest_hours reading yet', async () => {
    renderVehicleEditWithStats(
      { ...baseVehicle, usage_unit: 'hours', current_hours: '999.9' },
      { ...baseDetailStats, usage_unit: 'hours', latest_hours: null },
    )

    const hoursInput = (await screen.findByLabelText('edit.currentHours')) as HTMLInputElement
    expect(hoursInput.value).toBe('')
  })
})

describe('VehicleEditDrawer — seeds from a fresh fetch, not the stale prop', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('seeds from a fresh GET, not the possibly-stale vehicle prop', async () => {
    // The prop is what a long-open (or offline-cached) VehicleDetail would hold;
    // the server has newer truth. The editor must show the server's value.
    const stale = { ...baseVehicle, nickname: 'Stale Name' }
    const fresh = { ...baseVehicle, nickname: 'Fresh Name' }
    mockedApi.get.mockImplementation((url: string) => {
      if (url.includes('detail-stats')) return Promise.resolve({ data: baseDetailStats })
      return Promise.resolve({ data: fresh })
    })
    renderWithQueryClient(
      drawerEl({ open: true, vin: stale.vin, vehicle: stale, onClose: vi.fn(), onUpdated: vi.fn() }),
    )
    const nickname = (await screen.findByLabelText('edit.nickname *')) as HTMLInputElement
    await waitFor(() => expect(nickname.value).toBe('Fresh Name'))
  })

  it('does not render the DEF section when the fresh vehicle is non-motorized with no stored capacity', async () => {
    // The prop is a stale/offline-cached snapshot saying "Car"; the server
    // says Trailer, with no DEF capacity on record. The gate reads
    // `seedSource` (the fresh source) via `isMotorized`, not the stale
    // `vehicle` prop. Gating on the stale prop would mount and register a
    // field the fresh data never populated, which is how a mounted-but-
    // unseeded field submits an explicit null.
    const staleProp = { ...baseVehicle, vehicle_type: 'Car', def_tank_capacity_liters: null }
    const freshNonMotorized = { ...baseVehicle, vehicle_type: 'Trailer', def_tank_capacity_liters: null }
    mockedApi.get.mockImplementation((url: string) => {
      if (url.includes('detail-stats')) return Promise.resolve({ data: baseDetailStats })
      return Promise.resolve({ data: freshNonMotorized })
    })
    renderWithQueryClient(
      drawerEl({ open: true, vin: staleProp.vin, vehicle: staleProp as Vehicle, onClose: vi.fn(), onUpdated: vi.fn() }),
    )
    await screen.findByLabelText('edit.nickname *')
    expect(screen.queryByLabelText('edit.enableDefTracking')).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'edit.saveChanges' }))
    await waitFor(() => expect(mockedApi.put).toHaveBeenCalled())
    const [, payload] = mockedApi.put.mock.calls[0] as [string, Record<string, unknown>]
    expect(payload.def_tank_capacity_liters).toBe(null)
  })

  // A non-motorized vehicle that already carries stored DEF capacity is a
  // nonsense data state, but a real one, and the
  // backend 400s if fuel_type moves away from diesel while capacity > 0.
  // Gating the whole section on `isMotorized` alone stranded that vehicle
  // with no UI path to the Clear button (which lives inside the same gate),
  // so the gate widened to `(isMotorized || defEnabled)`. `defEnabled`
  // seeds `true` whenever stored capacity is present, motorized or not.
  it('renders the DEF section — and its Clear escape hatch — for a non-motorized vehicle that already carries stored capacity', async () => {
    const nonMotorizedWithCapacity: Vehicle = {
      ...baseVehicle,
      vehicle_type: 'Trailer',
      fuel_type: 'diesel',
      def_tank_capacity_liters: '19.0',
    }
    renderVehicleEdit(nonMotorizedWithCapacity)

    expect(await screen.findByLabelText('edit.enableDefTracking')).toBeInTheDocument()
    expect(await screen.findByLabelText('edit.defTankCapacity (L)')).toBeInTheDocument()

    // Switch away from diesel: the Clear button must be reachable so the
    // vehicle isn't stranded on the backend's diesel-only capacity 400.
    const select = (await screen.findByLabelText('edit.fuelType')) as HTMLSelectElement
    fireEvent.change(select, { target: { value: 'gasoline' } })
    expect(await screen.findByText('edit.clearDefTankCapacity')).toBeInTheDocument()
  })
})

describe('VehicleEditDrawer — conversion behaviour', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockedApi.put.mockResolvedValue({ data: {} })
  })

  it('closes and hands the saved vehicle to onUpdated instead of reloading the page', async () => {
    const saved = { ...baseVehicle, nickname: 'Renamed' }
    mockedApi.put.mockResolvedValue({ data: saved })
    const { onClose, onUpdated } = renderVehicleEdit(baseVehicle)

    await screen.findByLabelText('edit.nickname *')
    fireEvent.click(screen.getByRole('button', { name: 'edit.saveChanges' }))

    await waitFor(() => expect(onUpdated).toHaveBeenCalledWith(saved))
    expect(onClose).toHaveBeenCalled()
  })

  it('reseeds from the vehicle on reopen, discarding an abandoned edit', async () => {
    // Discriminate by URL like renderVehicleEdit: the drawer's seed effect
    // fetches the vehicle fresh (see VehicleEditDrawer.tsx's seedForm) in
    // parallel with detail-stats. Both hit the same mocked api.get, so a
    // single mockResolvedValue would feed the vehicle-shaped detail-stats
    // object into `source` and silently blank the nickname instead of
    // restoring 'Test Car'.
    mockedApi.get.mockImplementation((url: string) => {
      if (url.includes('detail-stats')) return Promise.resolve({ data: baseDetailStats })
      return Promise.resolve({ data: baseVehicle })
    })
    const { rerender } = renderWithQueryClient(
      drawerEl({ open: true, vin: baseVehicle.vin, vehicle: baseVehicle, onClose: vi.fn(), onUpdated: vi.fn() }),
    )

    const nickname = (await screen.findByLabelText('edit.nickname *')) as HTMLInputElement
    fireEvent.change(nickname, { target: { value: 'Abandoned' } })
    expect(nickname.value).toBe('Abandoned')

    // Close, then reopen: the same mount, exactly what VehicleDetail does.
    rerender(
      drawerEl({ open: false, vin: baseVehicle.vin, vehicle: baseVehicle, onClose: vi.fn(), onUpdated: vi.fn() }),
    )
    rerender(
      drawerEl({ open: true, vin: baseVehicle.vin, vehicle: baseVehicle, onClose: vi.fn(), onUpdated: vi.fn() }),
    )

    await waitFor(() => {
      const reopened = screen.getByLabelText('edit.nickname *') as HTMLInputElement
      expect(reopened.value).toBe('Test Car')
    })
  })

  // Why this discriminates: Drawer.tsx:260 unmounts its CHILDREN on close, but
  // VehicleEditDrawer itself stays mounted (VehicleDetail renders it
  // unconditionally with an `open` prop), so react-hook-form's store survives:
  // shouldUnregister defaults to false. Without the [open]-keyed seed effect the
  // abandoned value is still in the store and comes straight back on reopen.

  it('renders no colour input and never sends a color key — the card owns exterior_color', async () => {
    renderVehicleEdit({ ...baseVehicle, color: 'Black' })

    await screen.findByLabelText('edit.nickname *')
    expect(screen.queryByLabelText('edit.color')).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'edit.saveChanges' }))
    await waitFor(() => expect(mockedApi.put).toHaveBeenCalled())

    const [, payload] = mockedApi.put.mock.calls[0]
    // Not `toMatchObject({color: undefined})`: that passes on a present
    // `color: undefined`. The key must be absent so JSON.stringify drops it
    // and the backend's exclude_unset leaves the column alone.
    expect(Object.prototype.hasOwnProperty.call(payload, 'color')).toBe(false)
  })

  it('toasts and stays open when the save fails', async () => {
    // A plain Error (network drop, 500, etc.) carries no field-level detail:
    // applyServerErrors returns both `attached` and `unhandled` empty, so the
    // toast fallback must fire on `attached.length === 0`, not on
    // `unhandled.length > 0` alone (that stays empty here too and would
    // silently drop the failure).
    mockedApi.put.mockRejectedValue(new Error('Boom'))
    const { onClose, onUpdated } = renderVehicleEdit(baseVehicle)

    await screen.findByLabelText('edit.nickname *')
    fireEvent.click(screen.getByRole('button', { name: 'edit.saveChanges' }))

    // The generic-failure branch, with the save action key and the error
    // message filled in by the en singleton from setup.ts.
    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith('Failed to vehicleEditPage.saveAction. Boom')
    )
    expect(onUpdated).not.toHaveBeenCalled()
    expect(onClose).not.toHaveBeenCalled()
  })

  it('submits exactly the settings fields and nothing the drawer no longer owns', async () => {
    renderVehicleEdit(baseVehicle)
    await screen.findByLabelText('edit.nickname *')
    fireEvent.click(screen.getByRole('button', { name: 'edit.saveChanges' }))
    await waitFor(() => expect(mockedApi.put).toHaveBeenCalled())
    const [, payload] = mockedApi.put.mock.calls[0] as [string, Record<string, unknown>]
    // Pins the KEY SET, not values. Every other assertion here is toMatchObject
    // or single-key, which is how `purchase_price: null` on every save survived
    // a fully green suite. Any field this drawer starts or stops sending fails
    // here, loudly.
    // No current_hours: an untouched reading isn't sent back (it would be
    // re-recorded as today's).
    expect(Object.keys(payload).sort()).toEqual([
      'def_tank_capacity_liters',
      // #172: seeded from the fresh GET like every other field here, so an
      // untouched save sends the stored unit back unchanged.
      'distance_unit',
      'fuel_type',
      'nickname',
      'secondary_usage_enabled',
      'usage_unit',
      'vehicle_type',
    ])
  })
})

describe('VehicleEditDrawer — window sticker section', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  const withSticker = {
    ...baseVehicle,
    window_sticker_file_path: '/data/stickers/TEST12345678901234.pdf',
    window_sticker_parser_used: 'tesseract',
    window_sticker_confidence_score: 91.4,
    window_sticker_extracted_vin: baseVehicle.vin,
  } as unknown as Vehicle

  it('renders the upload prompt for a sticker-bearing type with no file on record', async () => {
    renderVehicleEdit(baseVehicle)
    await screen.findByLabelText('edit.nickname *')

    expect(screen.getByRole('heading', { name: 'detail.windowSticker' })).toBeInTheDocument()
    expect(screen.getByText('detail.noWindowSticker')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'detail.uploadWindowSticker' })).toBeInTheDocument()
    expect(screen.queryByText('detail.viewWindowSticker')).not.toBeInTheDocument()
  })

  it('renders the view tile, OCR metadata and replace action when a sticker exists', async () => {
    renderVehicleEdit(withSticker)
    await screen.findByLabelText('edit.nickname *')

    expect(screen.getByText('detail.viewWindowSticker')).toBeInTheDocument()
    expect(screen.getByText('detail.clickToOpenPDF')).toBeInTheDocument()
    expect(screen.getByText('detail.misc.parser')).toBeInTheDocument()
    expect(screen.getByText('detail.misc.confidence')).toBeInTheDocument()
    // extracted VIN matches the vehicle's, so this is the verified variant.
    expect(screen.getByText('✓ detail.misc.vinVerified')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'detail.replaceSticker' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'detail.uploadWindowSticker' })).not.toBeInTheDocument()
  })

  it('flags a mismatch when the extracted VIN is not the vehicle VIN', async () => {
    renderVehicleEdit({ ...withSticker, window_sticker_extracted_vin: 'OTHER00000000000000' } as Vehicle)
    await screen.findByLabelText('edit.nickname *')

    expect(screen.getByText('⚠ detail.misc.vinMismatch')).toBeInTheDocument()
    expect(screen.queryByText('✓ detail.misc.vinVerified')).not.toBeInTheDocument()
  })

  it('hides the whole section for a type that has no Monroney label', async () => {
    renderVehicleEdit({ ...baseVehicle, vehicle_type: 'Trailer' } as Vehicle)
    await screen.findByLabelText('edit.nickname *')

    expect(screen.queryByRole('heading', { name: 'detail.windowSticker' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'detail.uploadWindowSticker' })).not.toBeInTheDocument()
  })

  it('gates the section on the FRESH vehicle type, not the possibly-stale prop', async () => {
    // Same stale-prop hazard the DEF section guards against: the prop is an
    // offline cache saying Car, the server says Trailer.
    const staleProp = { ...baseVehicle, vehicle_type: 'Car' } as Vehicle
    mockedApi.get.mockImplementation((url: string) => {
      if (url.includes('detail-stats')) return Promise.resolve({ data: baseDetailStats })
      return Promise.resolve({ data: { ...baseVehicle, vehicle_type: 'Trailer' } })
    })
    renderWithQueryClient(drawerEl({ open: true, vin: staleProp.vin, vehicle: staleProp, onClose: vi.fn(), onUpdated: vi.fn() }))
    await screen.findByLabelText('edit.nickname *')

    expect(screen.queryByRole('heading', { name: 'detail.windowSticker' })).not.toBeInTheDocument()
  })

  it('reads the sticker file/metadata from the PROP, so a fresh upload shows without reopening', async () => {
    // Deliberate asymmetry with the gate above: the parent refetches into the
    // `vehicle` prop when an upload succeeds, but `seedSource` is a one-shot
    // snapshot taken when the drawer opened. Reading display values from
    // seedSource would leave the section saying "no window sticker" directly
    // after a successful upload. Nothing here registers with the form, so the
    // stale-seed null-clearing hazard does not apply.
    mockedApi.get.mockImplementation((url: string) => {
      if (url.includes('detail-stats')) return Promise.resolve({ data: baseDetailStats })
      // The seed source has NO sticker; the prop does.
      return Promise.resolve({ data: baseVehicle })
    })
    renderWithQueryClient(drawerEl({ open: true, vin: withSticker.vin, vehicle: withSticker, onClose: vi.fn(), onUpdated: vi.fn() }))
    await screen.findByLabelText('edit.nickname *')

    expect(screen.getByText('detail.viewWindowSticker')).toBeInTheDocument()
  })

  it('wires the two actions to their callbacks without submitting the settings form', async () => {
    const onDownloadWindowSticker = vi.fn()
    const onUploadWindowSticker = vi.fn()
    mockedApi.get.mockImplementation((url: string) => {
      if (url.includes('detail-stats')) return Promise.resolve({ data: baseDetailStats })
      return Promise.resolve({ data: withSticker })
    })
    renderWithQueryClient(
      drawerEl({
        open: true,
        vin: withSticker.vin,
        vehicle: withSticker,
        onClose: vi.fn(),
        onUpdated: vi.fn(),
        onDownloadWindowSticker,
        onUploadWindowSticker,
      }),
    )
    await screen.findByLabelText('edit.nickname *')

    const view = screen.getByText('detail.viewWindowSticker').closest('button')!
    const replace = screen.getByRole('button', { name: 'detail.replaceSticker' })

    // Asserted on the attribute, not inferred from "no PUT happened": both
    // buttons live inside #vehicle-edit-form, so without an explicit
    // type="button" they are SUBMIT buttons and every click saves the vehicle.
    // A post-click `expect(put).not.toHaveBeenCalled()` cannot catch that:
    // react-hook-form validates asynchronously, so the PUT lands after the
    // assertion and the test passes either way (verified by sabotage).
    expect(view).toHaveAttribute('type', 'button')
    expect(replace).toHaveAttribute('type', 'button')

    fireEvent.click(view)
    expect(onDownloadWindowSticker).toHaveBeenCalledTimes(1)

    fireEvent.click(replace)
    expect(onUploadWindowSticker).toHaveBeenCalledTimes(1)

    // Belt-and-braces, now that it can actually observe a submit: flush the
    // async validation both clicks would have kicked off.
    await waitFor(() => expect(mockedApi.put).not.toHaveBeenCalled())
  })

  describe('with window stickers switched off in Settings > Files', () => {
    const OFF = [{ key: 'window_sticker_enabled', value: 'false' }]

    it('hides Replace, and keeps View and the Test OCR link', async () => {
      const onDownloadWindowSticker = vi.fn()
      mockedApi.get.mockImplementation((url: string) => {
        if (url.includes('detail-stats')) return Promise.resolve({ data: baseDetailStats })
        if (url === '/settings/public') return Promise.resolve({ data: { settings: OFF } })
        return Promise.resolve({ data: withSticker })
      })
      renderWithQueryClient(
        drawerEl({
          open: true,
          vin: withSticker.vin,
          vehicle: withSticker,
          onClose: vi.fn(),
          onUpdated: vi.fn(),
          onDownloadWindowSticker,
        }),
      )
      await screen.findByLabelText('edit.nickname *')

      await waitFor(() => expect(screen.queryByRole('button', { name: 'detail.replaceSticker' })).not.toBeInTheDocument())
      fireEvent.click(screen.getByText('detail.viewWindowSticker').closest('button')!)
      expect(onDownloadWindowSticker).toHaveBeenCalledTimes(1)
      expect(screen.getByRole('link', { name: 'detail.misc.testOcr' })).toBeInTheDocument()
    })

    it('hides Upload when no sticker is on file, and says why', async () => {
      renderVehicleEdit(baseVehicle, baseDetailStats, OFF)
      await screen.findByLabelText('edit.nickname *')

      expect(await screen.findByText('windowSticker.stickersSwitchedOff')).toBeInTheDocument()
      expect(screen.queryByRole('button', { name: 'detail.uploadWindowSticker' })).not.toBeInTheDocument()
      expect(screen.getByText('detail.noWindowSticker')).toBeInTheDocument()
      expect(screen.getByRole('link', { name: 'detail.misc.testOcr' })).toBeInTheDocument()
    })

    // The fallback: a failed read hides nothing; the 409 rules. Main never hid
    // anything either, so the visible half is a regression guard; the
    // /settings/public read is what's new.
    it('keeps Upload when the public settings cannot be read', async () => {
      mockedApi.get.mockImplementation((url: string) => {
        if (url.includes('detail-stats')) return Promise.resolve({ data: baseDetailStats })
        if (url === '/settings/public') return Promise.reject(new Error('down'))
        return Promise.resolve({ data: baseVehicle })
      })
      renderWithQueryClient(drawerEl({ open: true, vin: baseVehicle.vin, vehicle: baseVehicle, onClose: vi.fn(), onUpdated: vi.fn() }))
      await screen.findByLabelText('edit.nickname *')

      await waitFor(() => expect(mockedApi.get).toHaveBeenCalledWith('/settings/public'))
      expect(screen.getByRole('button', { name: 'detail.uploadWindowSticker' })).toBeInTheDocument()
      expect(screen.queryByText('windowSticker.stickersSwitchedOff')).not.toBeInTheDocument()
    })
  })
})

describe('VehicleEditDrawer — connected devices (Torque sources)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('renders the launcher and wires it without submitting the settings form', async () => {
    const onManageTorqueSources = vi.fn()
    mockedApi.get.mockImplementation((url: string) => {
      if (url.includes('detail-stats')) return Promise.resolve({ data: baseDetailStats })
      return Promise.resolve({ data: baseVehicle })
    })
    renderWithQueryClient(
      drawerEl({
        open: true,
        vin: baseVehicle.vin,
        vehicle: baseVehicle,
        onClose: vi.fn(),
        onUpdated: vi.fn(),
        onManageTorqueSources,
      }),
    )
    await screen.findByLabelText('edit.nickname *')

    expect(screen.getByRole('heading', { name: 'detail.connectedDevices' })).toBeInTheDocument()
    const launch = screen.getByRole('button', { name: 'forms:modal.torque.launchButton' })
    // Inside #vehicle-edit-form: a submit-typed button here would PUT the
    // vehicle on every click. The <Button> primitive defaults to "button",
    // and this pins that it stays that way.
    expect(launch).toHaveAttribute('type', 'button')

    fireEvent.click(launch)
    expect(onManageTorqueSources).toHaveBeenCalledTimes(1)
    await waitFor(() => expect(mockedApi.put).not.toHaveBeenCalled())
  })

  it('stays visible for a non-motorized vehicle, so an existing source can still be revoked', async () => {
    // Deliberately ungated on vehicle type, matching the Overview card it
    // replaced. Sources are revoked through the same drawer they are created
    // in, so hiding the launcher would strand any source already registered
    // against a trailer, with no other way to reach it.
    renderVehicleEdit({ ...baseVehicle, vehicle_type: 'Trailer' } as Vehicle)
    await screen.findByLabelText('edit.nickname *')

    expect(screen.getByRole('heading', { name: 'detail.connectedDevices' })).toBeInTheDocument()
    // The type-gated neighbours are correctly absent on the same vehicle.
    expect(screen.queryByRole('heading', { name: 'detail.windowSticker' })).not.toBeInTheDocument()
  })

  it('changing vehicle_type does NOT rewrite an existing usage_unit (fails if the wizard onChange is copied here)', async () => {
    // A Boat tracked in hours, with hours history hanging off that column. The
    // owner opens the drawer to correct a mis-typed vehicle_type; the type
    // default for the new type must not silently flip the vehicle to distance
    // and hide its Hours tab.
    renderVehicleEditWithStats(
      { ...baseVehicle, vehicle_type: 'Boat', usage_unit: 'hours' },
      baseDetailStats,
    )

    await screen.findByLabelText('edit.nickname *')
    fireEvent.change(screen.getByLabelText('edit.vehicleType'), { target: { value: 'Car' } })
    fireEvent.submit(document.querySelector('form') as HTMLFormElement)

    await waitFor(() => expect(mockedApi.put).toHaveBeenCalled())
    const body = mockedApi.put.mock.calls.at(-1)?.[1] as Record<string, unknown>
    expect(body.vehicle_type).toBe('Car')
    expect(body.usage_unit).toBe('hours')
  })
})

describe('VehicleEditDrawer — the DEF tank capacity is the eighth gallon write site', () => {
  // ★ Not in any revision of the phase plan and not in any of the four codex
  // rounds: `def_tank_capacity_liters` goes through the same
  // `toCanonicalLiters` boundary the fuel forms do, so a UK user entering a
  // capacity in gallons stored it with the US factor.
  const dieselWithCapacity: Vehicle = {
    ...baseVehicle,
    fuel_type: 'diesel',
    def_tank_capacity_liters: '19.0',
  }

  // These used to pin the instance gallon to the other flavour first. That
  // gallon is deleted, so the user's set is the only one the drawer can read
  // and there's nothing left to pin.
  beforeEach(() => {
    vi.clearAllMocks()
    unitPrefMock.system = 'metric'
    unitPrefMock.units = null
  })

  it('seeds and submits the capacity on the USER\'s gallon', async () => {
    unitPrefMock.system = 'imperial'
    unitPrefMock.units = UK_IMPERIAL_UNITS

    renderVehicleEdit(dieselWithCapacity)

    // 19 L is 4.18 imperial gallons; it would read 5.02 on US ones.
    const capacity = (await screen.findByLabelText('edit.defTankCapacity (gal (UK))')) as HTMLInputElement
    expect(capacity.value).toBe('4.18')

    fireEvent.click(screen.getByRole('button', { name: 'edit.saveChanges' }))
    await waitFor(() => expect(mockedApi.put).toHaveBeenCalled())
    const [, payload] = mockedApi.put.mock.calls[0] as [string, Record<string, unknown>]
    // ★ 19, not 19.003, and the difference comes from the untouched-save origin. This field had
    // the entry-grid shift the three fuel forms had: 19 L seeds a UK-gallon
    // box as 4.18, and 4.18 x 4.54609 = 19.0026562, which the wire precision
    // rounds to 19.003. Opening this drawer to change a nickname moved a
    // capacity nobody edited. It is now seeded WITH its canonical origin, so
    // an untouched field posts what it was seeded from.
    expect(payload.def_tank_capacity_liters).toBe(19)
    expect(payload.def_tank_capacity_liters).not.toBe(19.003)
  })

  it('★ a TYPED capacity converts on the user\'s gallon, which the origin case cannot see', async () => {
    // ★ THE CONVERSION TEST THIS TASK RETIRED, PUT BACK. At `ee8ab69` the case
    // above asserted `19.003` (4.18 x 4.54609), and that assertion WAS the
    // conversion test: it was the only place `def_tank_capacity_liters`
    // arithmetic ran. The origin makes an untouched save short-circuit to
    // the stored 19, which is correct and is why that number had to change, but
    // nothing replaced what the short-circuit retired. The drawer has no CREATE
    // path, so every other write site's typed-value coverage has no analogue
    // here, and rerouting this field's read token from `u.volume` to `u.mass`
    // survived the entire suite.
    //
    // So this case TYPES a value. 5.00 imperial gallons x 4.54609 = 22.73045,
    // which the wire precision rounds to 22.730. Through `u.mass` it would be
    // 5 x 0.45359237 = 2.268, and through the US gallon 18.927.
    unitPrefMock.system = 'imperial'
    unitPrefMock.units = UK_IMPERIAL_UNITS

    renderVehicleEdit(dieselWithCapacity)
    const capacity = (await screen.findByLabelText('edit.defTankCapacity (gal (UK))')) as HTMLInputElement
    expect(capacity.value).toBe('4.18')

    fireEvent.change(capacity, { target: { value: '5.00' } })
    fireEvent.click(screen.getByRole('button', { name: 'edit.saveChanges' }))
    await waitFor(() => expect(mockedApi.put).toHaveBeenCalled())
    const [, payload] = mockedApi.put.mock.calls[0] as [string, Record<string, unknown>]
    expect(payload.def_tank_capacity_liters).toBe(22.73)
    // The three answers a wrong token or a wrong gallon would give, named so
    // this cannot pass on a build where any of them is what runs.
    expect(payload.def_tank_capacity_liters).not.toBe(2.268)
    expect(payload.def_tank_capacity_liters).not.toBe(18.927)
    expect(payload.def_tank_capacity_liters).not.toBe(19)
  })

  it('★ REOPENING on a vehicle whose capacity was cleared does not keep the last one\'s origin', async () => {
    // ★ The absent path. `seedForm` used to write the origin only where the
    // stored capacity was a real number, so both `undefined` returns left the
    // PREVIOUS open's origin in place, which is the exact state the ref's
    // docstring says it is re-seeded to avoid.
    //
    // Reachable, and driven here rather than argued: open on 19 L (origin
    // `{19, '4.18'}`), close, reopen on a vehicle whose capacity is now null,
    // then type `4.18`. With a stale origin the typed value matches the
    // remembered display and posts the remembered 19; with a reset one it
    // converts, 4.18 x 4.54609 = 19.0026562 -> 19.003.
    unitPrefMock.system = 'imperial'
    unitPrefMock.units = UK_IMPERIAL_UNITS

    const cleared: Vehicle = { ...dieselWithCapacity, def_tank_capacity_liters: null }
    let served: Vehicle = dieselWithCapacity
    mockedApi.get.mockImplementation((url: string) =>
      url.includes('detail-stats')
        ? Promise.resolve({ data: baseDetailStats })
        : Promise.resolve({ data: served })
    )

    const view = renderWithQueryClient(
      drawerEl({ open: true, vin: dieselWithCapacity.vin, vehicle: dieselWithCapacity, onClose: vi.fn(), onUpdated: vi.fn() })
    )
    const first = (await screen.findByLabelText('edit.defTankCapacity (gal (UK))')) as HTMLInputElement
    expect(first.value).toBe('4.18')

    // Close and reopen the SAME mounted drawer, which is what re-seeds it. A
    // fresh render would build a fresh ref and could not express the defect.
    served = cleared
    view.rerender(
      drawerEl({ open: false, vin: cleared.vin, vehicle: cleared, onClose: vi.fn(), onUpdated: vi.fn() })
    )
    view.rerender(
      drawerEl({ open: true, vin: cleared.vin, vehicle: cleared, onClose: vi.fn(), onUpdated: vi.fn() })
    )
    await waitFor(() =>
      expect(screen.queryByLabelText('edit.defTankCapacity (gal (UK))')).toBeNull()
    )

    fireEvent.click(screen.getByLabelText('edit.enableDefTracking'))
    const reopened = (await screen.findByLabelText('edit.defTankCapacity (gal (UK))')) as HTMLInputElement
    expect(reopened.value).toBe('')

    fireEvent.change(reopened, { target: { value: '4.18' } })
    fireEvent.click(screen.getByRole('button', { name: 'edit.saveChanges' }))
    await waitFor(() => expect(mockedApi.put).toHaveBeenCalled())
    const [, payload] = mockedApi.put.mock.calls.at(-1) as [string, Record<string, unknown>]
    expect(payload.def_tank_capacity_liters).toBe(19.003)
    expect(payload.def_tank_capacity_liters).not.toBe(19)
  })

  it('★ the capacity EXAMPLE names the reader\'s OWN gallon', async () => {
    // ★ FOUND BY MUTATION, not by reading. Pinning the example table to
    // `gal_us` killed NOTHING: this placeholder had no test, and it was a
    // `system === 'imperial'` ternary, so a UK account read a US-gallon example
    // for a unit 20 percent larger. One physical tank, three vocabularies:
    // 19 L is 5.0 US gallons and 4.2 imperial ones.
    unitPrefMock.system = 'imperial'
    unitPrefMock.units = UK_IMPERIAL_UNITS

    renderVehicleEdit(dieselWithCapacity)
    const uk = (await screen.findByLabelText('edit.defTankCapacity (gal (UK))')) as HTMLInputElement
    expect(uk.placeholder).toBe('4.2')
    // The collapsed answer agrees with the US one here, which is what made this
    // invisible: both gallons read 'imperial'.
    expect(binarySystemFor(UK_IMPERIAL_UNITS.volume)).toBe('imperial')
    expect(binarySystemFor(IMPERIAL_UNITS.volume)).toBe('imperial')
  })

  it('labels and converts in litres for a metric set', async () => {
    unitPrefMock.system = 'metric'
    unitPrefMock.units = null

    renderVehicleEdit(dieselWithCapacity)

    const capacity = (await screen.findByLabelText('edit.defTankCapacity (L)')) as HTMLInputElement
    expect(capacity.value).toBe('19')

    fireEvent.click(screen.getByRole('button', { name: 'edit.saveChanges' }))
    await waitFor(() => expect(mockedApi.put).toHaveBeenCalled())
    const [, payload] = mockedApi.put.mock.calls[0] as [string, Record<string, unknown>]
    expect(payload.def_tank_capacity_liters).toBe(19)
  })
})

describe('VehicleEditDrawer: an untouched save writes nothing new', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('posts no current_hours unless the reading was changed', async () => {
    // Posting it restamps the latest reading as a manual one dated today,
    // which flattens the hours-per-day projection.
    renderVehicleEditWithStats(
      { ...baseVehicle, usage_unit: 'hours' },
      { ...baseDetailStats, usage_unit: 'hours', latest_hours: '42.5' },
    )
    await screen.findByLabelText('edit.currentHours')
    fireEvent.click(screen.getByRole('button', { name: 'edit.saveChanges' }))
    await waitFor(() => expect(mockedApi.put).toHaveBeenCalled())
    const [, payload] = mockedApi.put.mock.calls[0] as [string, Record<string, unknown>]
    expect(payload).not.toHaveProperty('current_hours')
  })

  it('keeps dual tracking on when detail-stats fails to load', async () => {
    const dual = { ...baseVehicle, secondary_usage_enabled: true }
    mockedApi.get.mockImplementation((url: string) => {
      if (url.includes('detail-stats')) return Promise.reject(new Error('stats down'))
      return Promise.resolve({ data: dual })
    })
    renderWithQueryClient(drawerEl({ open: true, vin: dual.vin, vehicle: dual, onClose: vi.fn(), onUpdated: vi.fn() }))
    await screen.findByLabelText('edit.nickname *')
    fireEvent.click(screen.getByRole('button', { name: 'edit.saveChanges' }))
    await waitFor(() => expect(mockedApi.put).toHaveBeenCalled())
    const [, payload] = mockedApi.put.mock.calls[0] as [string, Record<string, unknown>]
    expect(payload.secondary_usage_enabled).toBe(true)
  })
})

describe('VehicleEditDrawer: a 422 lands under the field it names', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  // Diesel with a stored DEF capacity and both usages on, so every field the
  // drawer can show is on screen at once.
  const everyField: Vehicle = {
    ...baseVehicle,
    fuel_type: 'diesel',
    def_tank_capacity_liters: '19.0',
    secondary_usage_enabled: true,
  }
  const drawerForm = (): HTMLFormElement => document.getElementById('vehicle-edit-form') as HTMLFormElement
  const namesWithoutTheirError = (names: string[]): string[] =>
    names.filter((n) => !document.getElementById(`${n}-error`)?.textContent?.includes(`bad ${n}`))

  it('a 422 on distance_unit shows under the odometer unit select and does not toast', async () => {
    mockedApi.put.mockRejectedValueOnce(validationError({ distance_unit: 'Input should be km or mi' }))
    renderVehicleEdit(everyField, { ...baseDetailStats, secondary_usage_enabled: true })
    await screen.findByLabelText('edit.distanceUnit')
    fireEvent.click(screen.getByRole('button', { name: 'edit.saveChanges' }))

    await waitFor(() => expect(document.getElementById('distance_unit-error')).not.toBeNull())
    expect(document.getElementById('distance_unit-error')).toHaveTextContent('Input should be km or mi')
    expect(toast.error).not.toHaveBeenCalled()
  })

  // Named controls that aren't payload fields go here. None today.
  const UI_ONLY: string[] = []
  // Submitted but controlled and nameless, so the sweep below can't see them. A
  // toggle has no inline error, so it stays out of knownFields and its 422
  // toasts. The DEF toggle is display-only and never sent.
  const BANNER_ROUTED = ['secondary_usage_enabled']

  // Guard for knownFields drift: every control the drawer registers has to be in
  // the server-error list, or a 422 on it turns into a generic toast.
  // Mutant: drop any name from knownFields and this toasts.
  it('guard: a 422 on every registered field attaches, so none is missing from knownFields', async () => {
    renderVehicleEdit(everyField, { ...baseDetailStats, secondary_usage_enabled: true })
    await screen.findByLabelText('edit.distanceUnit')
    await screen.findByLabelText('edit.currentHours')
    const names = registeredFieldNames(drawerForm(), UI_ONLY)
    // The fields that drifted before have to be in the sweep, or it proves nothing.
    expect(names).toEqual(expect.arrayContaining(['distance_unit', 'current_hours', 'def_tank_capacity_liters']))

    mockedApi.put.mockRejectedValueOnce(validationError(Object.fromEntries(names.map((n) => [n, `bad ${n}`]))))
    fireEvent.click(screen.getByRole('button', { name: 'edit.saveChanges' }))

    await waitFor(() => expect(mockedApi.put).toHaveBeenCalled())
    await waitFor(() => expect(namesWithoutTheirError(names)).toEqual([]))
    expect(toast.error).not.toHaveBeenCalled()
  })

  // The server caps the DEF tank in litres: 9999.99 L is 2641.718 gal, floored.
  it('a server bound on the DEF capacity reads in gallons for an imperial user', async () => {
    unitPrefMock.system = 'imperial'
    try {
      mockedApi.put.mockRejectedValueOnce(boundError('def_tank_capacity_liters', 9999.99))
      renderVehicleEdit(everyField, { ...baseDetailStats, secondary_usage_enabled: true })
      await screen.findByLabelText('edit.currentHours')
      await submitAndSettle(drawerForm())

      expect(document.getElementById('def_tank_capacity_liters-error')).toHaveTextContent('Must be at most 2,641.71 gal')
    } finally {
      unitPrefMock.system = 'metric'
    }
  })

  // Guard for the nameless toggles: each one's 422 has to toast. Mutant: put
  // secondary_usage_enabled in knownFields with no error slot and it goes silent.
  it('guard: a 422 on each toggle toasts, since a toggle has nowhere to show it', async () => {
    renderVehicleEdit(everyField, { ...baseDetailStats, secondary_usage_enabled: true })
    await screen.findByLabelText('edit.currentHours')

    const silent: string[] = []
    for (const name of BANNER_ROUTED) {
      vi.mocked(toast.error).mockClear()
      const calls = mockedApi.put.mock.calls.length
      mockedApi.put.mockRejectedValueOnce(validationError({ [name]: `bad ${name}` }))
      await submitAndSettle(drawerForm())
      const [, payload] = mockedApi.put.mock.calls[calls] as [string, Record<string, unknown>]
      // It has to be a field the save really sends, or the sweep proves nothing.
      expect(payload).toHaveProperty(name)
      if (vi.mocked(toast.error).mock.calls.length === 0) silent.push(name)
    }
    expect(silent).toEqual([])
  })
})

describe('VehicleEditDrawer: window sticker without a VIN (#226)', () => {
  beforeEach(() => vi.clearAllMocks())

  const noVin: Vehicle = {
    ...baseVehicle,
    vin: 'QABCDEFGH12345678',
    identifier_type: 'serial',
    identifier: 'KBT-1',
    has_vin: false,
  }

  it('offers the upload for a vehicle with a VIN (guard)', async () => {
    renderVehicleEdit(baseVehicle)
    expect(await screen.findByRole('button', { name: 'detail.uploadWindowSticker' })).toBeInTheDocument()
    expect(screen.getByText('detail.misc.testOcr')).toBeInTheDocument()
  })

  it('hides the whole section when there is no VIN and no sticker on file', async () => {
    renderVehicleEdit(noVin)
    await screen.findByLabelText(/^edit\.nickname/)
    expect(screen.queryByText('detail.windowSticker')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'detail.uploadWindowSticker' })).not.toBeInTheDocument()
  })

  it('keeps a sticker already on file viewable, without replace or the VIN badge', async () => {
    renderVehicleEdit({
      ...noVin,
      // A fake VIN switched to its serial keeps the sticker it had.
      vin: '1FTFW1E50NFA00001',
      window_sticker_file_path: '/data/stickers/x.pdf',
      window_sticker_extracted_vin: '1FTFW1E50NFA00001',
    })
    expect(await screen.findByText('detail.viewWindowSticker')).toBeInTheDocument()
    expect(screen.queryByText('detail.replaceSticker')).not.toBeInTheDocument()
    expect(screen.queryByText(/detail\.misc\.vinVerified/)).not.toBeInTheDocument()
    expect(screen.queryByText('detail.misc.testOcr')).not.toBeInTheDocument()
  })
})

describe('VehicleEditDrawer: public settings', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  const publicCalls = (): number =>
    mockedApi.get.mock.calls.filter(([url]) => url === '/settings/public').length

  it('a closed drawer asks for nothing; opening it reads the switches', async () => {
    mockedApi.get.mockImplementation((url: string) => {
      if (url.includes('detail-stats')) return Promise.resolve({ data: baseDetailStats })
      if (url === '/settings/public') return Promise.resolve({ data: { settings: [] } })
      return Promise.resolve({ data: baseVehicle })
    })
    const { rerender } = renderWithQueryClient(
      drawerEl({ open: false, vin: baseVehicle.vin, vehicle: baseVehicle, onClose: vi.fn(), onUpdated: vi.fn() }),
    )

    // VehicleDetail keeps the drawer mounted while closed.
    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(publicCalls()).toBe(0)

    rerender(
      drawerEl({ open: true, vin: baseVehicle.vin, vehicle: baseVehicle, onClose: vi.fn(), onUpdated: vi.fn() }),
    )
    await waitFor(() => expect(publicCalls()).toBe(1))
  })
})
