import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, fireEvent, cleanup, waitForElementToBeRemoved } from '@testing-library/react'
import { render } from '../../../__tests__/test-utils'
import type { Vehicle } from '../../../types/vehicle'
import { makeUser, makeUnitSet, IMPERIAL_UNITS, type User } from '../../../__tests__/factories'

// VehicleOverviewTab reads useUnitPreference / useCurrencyPreference / useTimeFormat,
// all of which call useAuth() directly — it throws without an AuthProvider ancestor.
// test-utils' shared `render` wrapper doesn't include one (most of its consumers
// don't need it), so mock the hook here, same pattern as VehicleKeyFacts.test.tsx
// in this same directory.
// Hoisted so the unit-preference tests below can put an account with CUSTOM
// resolved units on rung 1; every other test leaves it null and renders as the
// anonymous client this file has always assumed.
const auth = vi.hoisted(() => ({ user: null as User | null }))
vi.mock('../../../contexts/AuthContext', () => ({
  useAuth: () => ({
    user: auth.user,
    isAuthenticated: auth.user !== null,
    defaultUnitPrefs: null,
  }),
}))

// The tow panel loads on mount and nothing here looks at it. Its load is
// covered unmocked in TrailerTowPanel.test.tsx.
vi.mock('../TrailerTowPanel', () => ({ default: () => null }))

beforeEach(() => {
  auth.user = null
  // Transfer history in its real shape. The global mock's `{}` has no
  // `transfers`, so the section would crash once its load lands.
  vi.mocked(api.get).mockImplementation(((url: string) =>
    Promise.resolve({
      data: url.endsWith('/transfer-history') ? { total: 0, transfers: [] } : {},
    })) as typeof api.get)
})

import VehicleOverviewTab from '../VehicleOverviewTab'
import api from '../../../services/api'

// Every other test mocks TransferHistorySection, so this file is its only real
// render. Its header goes once its load settles, and a failed one takes it too,
// so this proves the load settled, not what came back. It says nothing about the
// compliance and assistant panels' loads; the guard flags either if it lands late.
async function waitForTransferHistory(): Promise<void> {
  await waitForElementToBeRemoved(() => screen.queryByText('transferHistory.title'))
}

// A vehicle whose VIN never decoded: no trim/engine/warranty data at all.
// This is the case the old conditional rendering hid entirely.
const bareVehicle = {
  vin: 'TEST0000000000001',
  nickname: 'Bare',
  vehicle_type: 'Car',
  year: 2019,
  make: 'Mitsubishi',
  model: 'Mirage',
  usage_unit: 'distance',
  secondary_usage_enabled: false,
} as unknown as Vehicle

const trailer = { ...bareVehicle, vehicle_type: 'Trailer' } as unknown as Vehicle

function renderTab(vehicle: Vehicle, onEditCard = vi.fn()) {
  render(
    <VehicleOverviewTab
      vin={vehicle.vin}
      vehicle={vehicle}
      lastLocation={null}
      onEditPricing={vi.fn()}
      onEditCard={onEditCard}
    />,
  )
  return { onEditCard }
}

describe('VehicleOverviewTab — cards stay addable when the vehicle has no decoded data', () => {
  it('renders Vehicle Details and Powertrain for a vehicle with none of their fields', async () => {
    renderTab(bareVehicle)
    expect(screen.getByRole('heading', { name: 'detail.vehicleDetails' })).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'detail.powertrain' })).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'detail.warranty' })).toBeInTheDocument()
    await waitForTransferHistory()
  })

  it('keeps Powertrain for a vehicle whose type the app does not know', async () => {
    // The API reads an unknown stored type as null, and null counts as motorized.
    renderTab({ ...bareVehicle, vehicle_type: null })

    expect(screen.getByRole('heading', { name: 'detail.powertrain' })).toBeInTheDocument()
    await waitForTransferHistory()
  })

  it('offers an edit affordance on each empty card, so the fields can be ADDED', async () => {
    const { onEditCard } = renderTab(bareVehicle)
    // All four onEditCard cards (basic, details, powertrain, warranty) are
    // EditableCards, and each has a hidden edit button. Its accessible name is
    // the same for every card, because the global i18n mock discards
    // interpolation, so count them rather than querying by section name.
    const editButtons = screen.getAllByRole('button', { name: 'detail.cardEdit.title' })
    expect(editButtons).toHaveLength(4)
    // DOM order is basic, details, powertrain, warranty. Clicking the EMPTY
    // Details card must open the Details editor — without this an empty card is
    // a dead end, which is the failure this whole task exists to prevent.
    fireEvent.click(editButtons[1])
    expect(onEditCard).toHaveBeenCalledWith('details')
    await waitForTransferHistory()
  })

  describe('text stays selectable (#179)', () => {
    // The bug: each editable card carried a transparent full-card <button>
    // (`absolute inset-0 z-10`) so the whole card was one click target. Nothing
    // under it could be long-pressed, so on a phone the VIN could not be
    // selected and the selection handles would not move.
    //
    // jsdom has no layout and no native long-press, so none of these assert
    // selection directly. They pin the two properties that caused it and the
    // behaviour that had to survive the fix.

    it('does not cover the card with the edit control', async () => {
      renderTab(bareVehicle)
      const edits = screen.getAllByRole('button', { name: 'detail.cardEdit.title' })
      // The structural cause. An element stretched over the card is above the
      // text whatever else is true, and no amount of handler logic can give a
      // long-press back once the touch lands on the overlay instead.
      for (const edit of edits) {
        expect(edit.className).not.toMatch(/inset-0/)
      }
      await waitForTransferHistory()
    })

    it('still opens the editor when the card is clicked', async () => {
      const { onEditCard } = renderTab(bareVehicle)
      // Click-anywhere-to-edit is the behaviour the overlay existed to provide,
      // and it has to survive the overlay being removed.
      fireEvent.click(screen.getByRole('heading', { name: 'detail.vehicleDetails' }))
      expect(onEditCard).toHaveBeenCalledWith('details')
      await waitForTransferHistory()
    })

    it('does not open the editor on the click that ends a text selection', async () => {
      const { onEditCard } = renderTab(bareVehicle)
      const selection = { isCollapsed: false, toString: () => '1HGBH41JXMN109186' }
      const spy = vi
        .spyOn(window, 'getSelection')
        .mockReturnValue(selection as unknown as Selection)

      fireEvent.click(screen.getByRole('heading', { name: 'detail.vehicleDetails' }))

      // Selecting the VIN ends in a click on the card. Without this guard the
      // fix trades an unselectable card for one that opens an editor every time
      // you finish selecting, which is worse.
      expect(onEditCard).not.toHaveBeenCalled()
      spy.mockRestore()
      await waitForTransferHistory()
    })

    it('keeps a keyboard and screen-reader route to the editor', async () => {
      const { onEditCard } = renderTab(bareVehicle)
      // A click handler on a container is invisible to keyboard and AT users.
      // The named button is what keeps the action reachable without a pointer.
      const edits = screen.getAllByRole('button', { name: 'detail.cardEdit.title' })
      expect(edits).toHaveLength(4)
      fireEvent.click(edits[1])
      expect(onEditCard).toHaveBeenCalledWith('details')
      expect(onEditCard).toHaveBeenCalledTimes(1)
      await waitForTransferHistory()
    })
  })

  it('shows the empty-state line instead of a blank card body', async () => {
    renderTab(bareVehicle)
    // One line per empty card: Details, Powertrain, Warranty.
    expect(screen.getAllByText('detail.cardEmpty')).toHaveLength(3)
    await waitForTransferHistory()
  })

  it('still hides Powertrain for a non-motorized vehicle', async () => {
    renderTab(trailer)
    // A trailer has no engine; an empty engine card there is noise, not an
    // affordance. Details and Warranty still render.
    expect(screen.queryByRole('heading', { name: 'detail.powertrain' })).not.toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'detail.vehicleDetails' })).toBeInTheDocument()
    await waitForTransferHistory()
  })

  it('shows a chosen wheel layout in Vehicle Details, and nothing for automatic (#272)', async () => {
    renderTab({ ...bareVehicle, wheel_layout: 'dually', effective_wheel_layout: 'dually' } as unknown as Vehicle)
    expect(screen.getByText('wheelLayout.label')).toBeInTheDocument()
    expect(screen.getByText('wheelLayout.dually')).toBeInTheDocument()
    // Details has the layout now; Powertrain and Warranty are still empty.
    expect(screen.getAllByText('detail.cardEmpty')).toHaveLength(2)
    await waitForTransferHistory()
  })

  it('leaves Vehicle Details empty when the layout just follows the type (#272)', async () => {
    renderTab({ ...bareVehicle, wheel_layout: null, effective_wheel_layout: 'four' } as unknown as Vehicle)
    expect(screen.queryByText('wheelLayout.label')).toBeNull()
    expect(screen.getAllByText('detail.cardEmpty')).toHaveLength(3)
    await waitForTransferHistory()
  })

  it('the overview shows no stale car layout on a trailer', async () => {
    // A `dually` from its Car days would read "Dual rear wheels" beside a Tandem tab.
    const dually = { ...bareVehicle, wheel_layout: 'dually' }
    const staleTrailer = { ...dually, vehicle_type: 'FifthWheel', effective_wheel_layout: 'trailer_tandem' }
    renderTab(staleTrailer as unknown as Vehicle)
    expect(screen.queryByText('wheelLayout.label')).toBeNull()
    // Details counts as empty too. No Powertrain on a trailer, so Details and Warranty.
    expect(screen.getAllByText('detail.cardEmpty')).toHaveLength(2)
    await waitForTransferHistory()

    // With something else in Details the grid shows, still without the layout row.
    cleanup()
    renderTab({ ...staleTrailer, trim: 'Limited' } as unknown as Vehicle)
    expect(screen.getByText('Limited')).toBeInTheDocument()
    expect(screen.queryByText('wheelLayout.label')).toBeNull()
    expect(screen.queryByText('wheelLayout.dually')).toBeNull()
    await waitForTransferHistory()

    // The same stored value on a Car is its layout again.
    cleanup()
    renderTab({ ...dually, effective_wheel_layout: 'dually' } as unknown as Vehicle)
    expect(screen.getByText('wheelLayout.label')).toBeInTheDocument()
    expect(screen.getByText('wheelLayout.dually')).toBeInTheDocument()
    await waitForTransferHistory()
  })

  it('shows No wheels on a trailer set to it', async () => {
    // Guard, passes at t=0. Mutant: never show a layout row on a trailer.
    renderTab({
      ...bareVehicle,
      vehicle_type: 'FifthWheel',
      wheel_layout: 'none',
      effective_wheel_layout: 'none',
    } as unknown as Vehicle)
    expect(screen.getByText('wheelLayout.label')).toBeInTheDocument()
    expect(screen.getByText('wheelLayout.none')).toBeInTheDocument()
    // Only Warranty is empty.
    expect(screen.getAllByText('detail.cardEmpty')).toHaveLength(1)
    await waitForTransferHistory()
  })

  it('renders real values rather than the empty line when data exists', async () => {
    renderTab({ ...bareVehicle, trim: 'Limited', cylinders: 4 } as unknown as Vehicle)
    expect(screen.getByText('Limited')).toBeInTheDocument()
    // Details and Powertrain now have data; only Warranty is empty.
    expect(screen.getAllByText('detail.cardEmpty')).toHaveLength(1)
    await waitForTransferHistory()
  })
})

describe('VehicleOverviewTab — the three EPA fuel-economy figures', () => {
  /** A decoded vehicle carrying all three canonical L/100km figures. */
  const rated = {
    ...bareVehicle,
    fuel_economy_city_l_per_100km: '11.2',
    fuel_economy_highway_l_per_100km: '8.4',
    fuel_economy_combined_l_per_100km: '9.4160546',
  } as unknown as Vehicle

  it('★ reads the account\'s consumption token, not a system collapsed from volume', async () => {
    // These three sites went through `formatFuelEconomy(l, unitSystem)`, and
    // `unitSystem` is collapsed from VOLUME (spec D8). This account chose
    // litres and MPG, so it was shown all three figures in L/100km: the app
    // ignoring the one preference that decides this card.
    auth.user = makeUser({
      unit_preference: 'custom',
      resolved_units: makeUnitSet({ consumption: 'mpg_us' }),
    })

    renderTab(rated)

    // 235.2145833... / 11.2 = 21.0, / 8.4 = 28.0, / 9.4160546 = 25.0.
    expect(screen.getByText('21.0 MPG')).toBeInTheDocument()
    expect(screen.getByText('28.0 MPG')).toBeInTheDocument()
    expect(screen.getByText('25.0 MPG')).toBeInTheDocument()
    expect(screen.queryByText('11.2 L/100km')).not.toBeInTheDocument()
    await waitForTransferHistory()
  })

  it('★ and the mirror: a gallons account that chose L/100km reads L/100km', async () => {
    // Without the mirror, the assertion above is satisfied by anything that
    // always answers MPG.
    auth.user = makeUser({
      unit_preference: 'custom',
      resolved_units: { ...IMPERIAL_UNITS, consumption: 'l_100km' },
    })

    renderTab(rated)

    expect(screen.getByText('11.20 L/100km')).toBeInTheDocument()
    expect(screen.getByText('8.40 L/100km')).toBeInTheDocument()
    expect(screen.getByText('9.42 L/100km')).toBeInTheDocument()
    expect(screen.queryByText('21.0 MPG')).not.toBeInTheDocument()
    await waitForTransferHistory()
  })

  it('never appends a counterpart here, whatever show-both says', async () => {
    // `formatPrimary`, not `format`: these are three dense figures in one row
    // and a parenthesised second unit on each is noise. Show-both is a
    // preference about A reading, not about every reading.
    auth.user = makeUser({
      unit_preference: 'custom',
      show_both_units: true,
      resolved_units: makeUnitSet({ consumption: 'mpg_us' }),
    })

    renderTab(rated)

    // All THREE figures, because a mutant that swaps one site for `format`
    // survives an assertion aimed at another. `getByText` matches the whole
    // normalised text node, so each positive below is itself a counterpart
    // check; the negatives name the exact string the mutant would produce.
    expect(screen.getByText('21.0 MPG')).toBeInTheDocument()
    expect(screen.getByText('28.0 MPG')).toBeInTheDocument()
    expect(screen.getByText('25.0 MPG')).toBeInTheDocument()
    expect(screen.queryByText('21.0 MPG (11.20 L/100km)')).not.toBeInTheDocument()
    expect(screen.queryByText('28.0 MPG (8.40 L/100km)')).not.toBeInTheDocument()
    expect(screen.queryByText('25.0 MPG (9.42 L/100km)')).not.toBeInTheDocument()
    await waitForTransferHistory()
  })
})
