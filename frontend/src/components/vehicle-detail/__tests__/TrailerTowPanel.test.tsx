import { afterEach, describe, expect, it, vi, beforeEach } from 'vitest'
import { silenceConsoleError } from '@/__tests__/actWarningGuard'
import { act, render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClientProvider, type QueryClient } from '@tanstack/react-query'
import { toast } from 'sonner'
import type { Vehicle } from '../../../types/vehicle'
import { createTestQueryClient } from '../../../__tests__/queryClient'
import { setActiveDecimalSeparator } from '@/constants/i18n'

const listMock = vi.fn()
const getMock = vi.fn()
const getTrailerDetailsMock = vi.fn()
const listTowedTrailersMock = vi.fn()

vi.mock('../../../services/vehicleService', () => ({
  default: {
    list: (...a: unknown[]) => listMock(...a),
    get: (...a: unknown[]) => getMock(...a),
    getTrailerDetails: (...a: unknown[]) => getTrailerDetailsMock(...a),
    listTowedTrailers: (...a: unknown[]) => listTowedTrailersMock(...a),
    createTrailerDetails: vi.fn(),
    updateTrailerDetails: vi.fn(),
  },
}))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

import TrailerTowPanel from '../TrailerTowPanel'
import vehicleService from '../../../services/vehicleService'
import { useSyncQuickEntryVehicle, type QuickEntryVehicle } from '../../../hooks/queries/useQuickEntryVehicles'

const TOW_VEHICLE = { vin: '3C63R3PL1SG545506', nickname: 'Ram', vehicle_type: 'Truck' } as Vehicle
const TRAILER = { vin: '4EZFD3821P6080615', nickname: 'KZ-Durango', vehicle_type: 'FifthWheel' } as Vehicle

// The panel reloads reminder counts through react-query after a save, so it
// needs a client even where a test never saves.
const renderPanel = (
  vehicle: Vehicle,
  onVehicleUpdated?: (v: Vehicle) => void,
  client: QueryClient = createTestQueryClient(),
) =>
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <TrailerTowPanel vehicle={vehicle} onVehicleUpdated={onVehicleUpdated} />
      </MemoryRouter>
    </QueryClientProvider>
  )

// Opens the editor and lets the test fill the drawer, then hands back Save.
// The test clicks it right before its waitFor: a helper awaited after the click
// let the save's first updates land outside act.
const openEditor = async (fill: (drawer: HTMLElement) => void = () => {}): Promise<HTMLElement> => {
  fireEvent.click(await screen.findByRole('button', { name: 'detail.tow.editTitle' }))
  const drawer = await screen.findByRole('dialog')
  fill(drawer)
  return within(drawer).getByRole('button', { name: 'common:save' })
}

beforeEach(() => {
  vi.clearAllMocks()
  listMock.mockResolvedValue({ vehicles: [TOW_VEHICLE] })
  listTowedTrailersMock.mockResolvedValue([])
  getTrailerDetailsMock.mockResolvedValue({})
  getMock.mockResolvedValue(TRAILER)
})

describe('TrailerTowPanel', () => {
  it('says the vehicle type is not connected when no tow vehicle is paired', async () => {
    getTrailerDetailsMock.mockResolvedValue({ tow_vehicle_vin: null })
    renderPanel(TRAILER)

    // The copy names the type rather than saying a bare "None", so the card
    // reads as a sentence like the other Overview cards.
    expect(await screen.findByText('detail.tow.notConnected')).toBeInTheDocument()
  })

  it('clicking the tow vehicle link does not open the editor', async () => {
    getTrailerDetailsMock.mockResolvedValue({ tow_vehicle_vin: TOW_VEHICLE.vin })
    renderPanel(TRAILER)

    const link = await screen.findByRole('link', { name: 'Ram' })
    expect(link).toHaveAttribute('href', `/vehicles/${TOW_VEHICLE.vin}`)
    expect(screen.queryByText('detail.tow.notConnected')).not.toBeInTheDocument()

    // The link sits inside the click-to-edit card, so its click used to bubble
    // up and open the tow editor on the way out (#179). Asked by role, not by
    // text: the hidden edit button's text IS detail.tow.editTitle.
    fireEvent.click(link)
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()

    // And the rest of the card still edits, so the line above isn't passing
    // just because the card stopped opening anything.
    fireEvent.click(screen.getByText('detail.tow.hitch'))
    expect(await screen.findByRole('dialog')).toHaveAccessibleName('detail.tow.editTitle')
  })

  it('keeps the form out of the card and opens it in a drawer on click', async () => {
    renderPanel(TRAILER)
    // Nothing editable is inline: the fields only exist once the drawer opens.
    await waitFor(() => expect(screen.getByText('detail.tow.title')).toBeInTheDocument())
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'detail.tow.editTitle' }))
    const drawer = await screen.findByRole('dialog')
    expect(drawer).toHaveAccessibleName('detail.tow.editTitle')
    expect(within(drawer).getByLabelText('detail.tow.towVehicle')).toBeInTheDocument()
  })

  it('renders the linked-trailers list on a tow vehicle with no edit overlay', async () => {
    listTowedTrailersMock.mockResolvedValue([TRAILER])
    renderPanel(TOW_VEHICLE)

    expect(await screen.findByText('detail.tow.linkedTrailers')).toBeInTheDocument()
    // A tow vehicle's list is read-only (the pairing is edited from the
    // trailer's side), so this card isn't click-to-edit at all.
    expect(screen.queryByRole('button', { name: 'detail.tow.editTitle' })).not.toBeInTheDocument()
    expect(screen.getByRole('link', { name: /KZ-Durango/ })).toBeInTheDocument()
  })

  // A type the app doesn't know reads as null. That's not a trailer, so the
  // panel shows the tow side: linked trailers, no pairing card.
  it('treats a null-type vehicle as motorized and lists its trailers', async () => {
    const unknown = { vin: '1FTFW1E50PFA00001', nickname: 'Mystery', vehicle_type: null } as Vehicle
    listTowedTrailersMock.mockResolvedValue([TRAILER])
    renderPanel(unknown)

    expect(await screen.findByText('detail.tow.linkedTrailers')).toBeInTheDocument()
    expect(listTowedTrailersMock).toHaveBeenCalledWith(unknown.vin)
    expect(getTrailerDetailsMock).not.toHaveBeenCalled()
    expect(screen.queryByText('detail.tow.title')).not.toBeInTheDocument()
  })

  // A null-type vehicle can still tow, so the trailer's picker offers it.
  // The second trailer is the control: trailers still drop out.
  it('offers a null-type vehicle as a tow candidate', async () => {
    const unknown = { vin: '1FTFW1E50PFA00001', nickname: 'Mystery', vehicle_type: null } as Vehicle
    const otherTrailer = { vin: '5SFBT2420LE000002', nickname: 'Utility', vehicle_type: 'Trailer' } as Vehicle
    listMock.mockResolvedValue({ vehicles: [TOW_VEHICLE, unknown, otherTrailer, TRAILER] })
    renderPanel(TRAILER)

    fireEvent.click(await screen.findByRole('button', { name: 'detail.tow.editTitle' }))
    const picker = within(await screen.findByRole('dialog')).getByLabelText('detail.tow.towVehicle')
    const offered = within(picker).getAllByRole('option').map((o) => (o as HTMLOptionElement).value)
    expect(offered).toEqual(['', TOW_VEHICLE.vin, unknown.vin])
  })

  describe('a save refreshes the page', () => {
    it('hands the refetched vehicle up after a save', async () => {
      // Three axles make it a triple, which only the server works out.
      const refetched = { ...TRAILER, effective_wheel_layout: 'trailer_triple' } as Vehicle
      getMock.mockResolvedValue(refetched)
      const onVehicleUpdated = vi.fn()
      renderPanel(TRAILER, onVehicleUpdated)

      fireEvent.click(await openEditor((drawer) => {
        fireEvent.change(within(drawer).getByLabelText('detail.tow.axles'), { target: { value: '3' } })
      }))

      await waitFor(() => expect(onVehicleUpdated).toHaveBeenCalledTimes(1))
      expect(onVehicleUpdated).toHaveBeenCalledWith(refetched)
      expect(getMock).toHaveBeenCalledWith(TRAILER.vin)
      expect(vehicleService.updateTrailerDetails).toHaveBeenCalledWith(
        TRAILER.vin,
        expect.objectContaining({ axle_count: 3 }),
      )
    })

    it('the first save on a trailer with no details yet refreshes the page too', async () => {
      // No details row yet, so the save creates one instead of updating it.
      getTrailerDetailsMock.mockRejectedValue(new Error('404'))
      const refetched = { ...TRAILER, effective_wheel_layout: 'trailer_single' } as Vehicle
      getMock.mockResolvedValue(refetched)
      const client = createTestQueryClient()
      const invalidate = vi.spyOn(client, 'invalidateQueries')
      const onVehicleUpdated = vi.fn()
      renderPanel(TRAILER, onVehicleUpdated, client)

      fireEvent.click(await openEditor((drawer) => {
        fireEvent.change(within(drawer).getByLabelText('detail.tow.axles'), { target: { value: '1' } })
      }))

      await waitFor(() => expect(onVehicleUpdated).toHaveBeenCalledTimes(1))
      expect(onVehicleUpdated).toHaveBeenCalledWith(refetched)
      expect(vehicleService.createTrailerDetails).toHaveBeenCalledWith(
        TRAILER.vin,
        expect.objectContaining({ vin: TRAILER.vin, axle_count: 1 }),
      )
      expect(vehicleService.updateTrailerDetails).not.toHaveBeenCalled()
      expect(invalidate).toHaveBeenCalledWith({ queryKey: ['reminders', TRAILER.vin] })
    })

    it('a failed refetch still reads as saved', async () => {
      getMock.mockRejectedValue(new Error('offline'))
      const logged = silenceConsoleError()
      const onVehicleUpdated = vi.fn()
      try {
        renderPanel(TRAILER, onVehicleUpdated)
        fireEvent.click(await openEditor())

        // Wait for the refetch to fail and get logged, so the toast checks
        // below can't pass just because nothing has settled yet.
        await waitFor(() =>
          expect(logged).toHaveBeenCalledWith(expect.stringContaining('refresh'), expect.any(Error)),
        )
        expect(toast.success).toHaveBeenCalledWith('detail.tow.saved')
        expect(toast.error).not.toHaveBeenCalled()
        expect(onVehicleUpdated).not.toHaveBeenCalled()
      } finally {
        logged.mockRestore()
      }
    })

    it('a save refreshes the reminder counts', async () => {
      // The save can close brake reminders, so they and the hero's counts reload.
      // No onVehicleUpdated here: the reload doesn't hang off the refetch.
      const client = createTestQueryClient()
      const invalidate = vi.spyOn(client, 'invalidateQueries')
      renderPanel(TRAILER, undefined, client)

      fireEvent.click(await openEditor())

      await waitFor(() =>
        expect(invalidate).toHaveBeenCalledWith({ queryKey: ['reminders', TRAILER.vin] }),
      )
      expect(invalidate).toHaveBeenCalledWith({ queryKey: ['vehicleDetailStats', TRAILER.vin] })
      // Nothing to hand a refetched vehicle to, so no refetch either.
      expect(getMock).not.toHaveBeenCalled()
    })

    it('a failed save neither refetches nor hands anything up', async () => {
      vi.mocked(vehicleService.updateTrailerDetails).mockRejectedValueOnce(new Error('nope'))
      const logged = silenceConsoleError()
      const client = createTestQueryClient()
      const invalidate = vi.spyOn(client, 'invalidateQueries')
      const onVehicleUpdated = vi.fn()
      try {
        renderPanel(TRAILER, onVehicleUpdated, client)
        fireEvent.click(await openEditor())

        await waitFor(() => expect(toast.error).toHaveBeenCalledWith('detail.tow.saveError'))
        expect(getMock).not.toHaveBeenCalled()
        expect(onVehicleUpdated).not.toHaveBeenCalled()
        expect(invalidate).not.toHaveBeenCalled()
        expect(toast.success).not.toHaveBeenCalled()
      } finally {
        logged.mockRestore()
      }
    })

    it('a Brake Type save carries brakes_tracked through to Quick Entry', async () => {
      // The chain the vehicle page runs: the panel hands up the refetched row,
      // and the Quick Entry sync patches it into the cached list.
      getTrailerDetailsMock.mockResolvedValue({ brake_type: 'Electric', axle_count: 2 })
      getMock.mockResolvedValue({ ...TRAILER, brakes_tracked: false } as Vehicle)
      const client = createTestQueryClient()
      const row = { vin: TRAILER.vin, brakes_tracked: true } as QuickEntryVehicle
      const other = { vin: TOW_VEHICLE.vin, brakes_tracked: true } as QuickEntryVehicle
      client.setQueryData<QuickEntryVehicle[]>(['quickEntryVehicles'], [row, other])
      const handedUp = vi.fn()
      function PageLikeSync() {
        const sync = useSyncQuickEntryVehicle()
        return (
          <MemoryRouter>
            <TrailerTowPanel
              vehicle={TRAILER}
              onVehicleUpdated={(v) => {
                handedUp(v)
                sync(v)
              }}
            />
          </MemoryRouter>
        )
      }
      render(
        <QueryClientProvider client={client}>
          <PageLikeSync />
        </QueryClientProvider>
      )

      fireEvent.click(await openEditor((drawer) => {
        fireEvent.change(within(drawer).getByLabelText('detail.tow.brakes'), { target: { value: 'None' } })
      }))

      await waitFor(() => expect(handedUp).toHaveBeenCalledTimes(1))
      expect(vehicleService.updateTrailerDetails).toHaveBeenCalledWith(
        TRAILER.vin,
        expect.objectContaining({ brake_type: 'None' }),
      )
      expect(handedUp.mock.calls[0][0]).toMatchObject({ vin: TRAILER.vin, brakes_tracked: false })
      const rows = client.getQueryData<QuickEntryVehicle[]>(['quickEntryVehicles'])!
      expect(rows.find((r) => r.vin === TRAILER.vin)?.brakes_tracked).toBe(false)
      expect(rows.find((r) => r.vin === TOW_VEHICLE.vin)?.brakes_tracked).toBe(true)
    })
  })
})

// #332: Cancel closes the drawer with the axle count still in the form, and
// Edit doesn't reseed it. A Number format switch in between has to move it.
describe('a Number format switch with the editor closed', () => {
  afterEach(() => {
    act(() => {
      setActiveDecimalSeparator(null)
    })
  })

  it('keeps a cancelled axle count meaning what was typed', async () => {
    renderPanel(TRAILER)
    await openEditor((drawer) => {
      fireEvent.change(within(drawer).getByLabelText('detail.tow.axles'), { target: { value: '1.000' } })
    })
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'common:cancel' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    act(() => {
      setActiveDecimalSeparator('comma')
    })

    fireEvent.click(await openEditor())

    await waitFor(() =>
      expect(vehicleService.updateTrailerDetails).toHaveBeenCalledWith(
        TRAILER.vin,
        expect.objectContaining({ axle_count: 1 }),
      )
    )
    expect(toast.error).not.toHaveBeenCalled()
  })
})
