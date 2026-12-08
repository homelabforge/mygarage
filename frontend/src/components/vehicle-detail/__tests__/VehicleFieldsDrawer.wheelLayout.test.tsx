import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, fireEvent, waitFor } from '@testing-library/react'
import { render } from '../../../__tests__/test-utils'
import VehicleFieldsDrawer from '../VehicleFieldsDrawer'
import vehicleService from '../../../services/vehicleService'
import type { Vehicle } from '../../../types/vehicle'

// Real English, so the Automatic option shows the layout it would pick.
vi.mock('react-i18next', async () => (await import('@/__tests__/i18nEn')).reactI18nextEn())
vi.mock('../../../services/vehicleService', () => ({
  default: { update: vi.fn() },
}))

const mockedUpdate = vi.mocked(vehicleService).update

// The wheel layout on the Vehicle Details sidecar (#272).
const motorcycle = {
  vin: 'TEST0000000000272',
  nickname: 'Bike',
  vehicle_type: 'Motorcycle',
  year: 2021,
  wheel_layout: null,
  effective_wheel_layout: 'two',
  default_wheel_layout: 'two',
} as unknown as Vehicle

const truck = {
  ...motorcycle,
  vehicle_type: 'Truck',
  wheel_layout: 'dually',
  effective_wheel_layout: 'dually',
  default_wheel_layout: 'four',
} as unknown as Vehicle

function renderDrawer(vehicle: Vehicle): { onClose: ReturnType<typeof vi.fn> } {
  const onClose = vi.fn()
  render(
    <VehicleFieldsDrawer
      open
      onClose={onClose}
      vehicle={vehicle}
      vin={vehicle.vin}
      card="details"
      onUpdated={vi.fn()}
    />,
  )
  return { onClose }
}

const layoutSelect = (): HTMLSelectElement => screen.getByLabelText('Wheel layout') as HTMLSelectElement
const save = (): void => {
  fireEvent.click(screen.getByRole('button', { name: 'Save' }))
}

describe('VehicleFieldsDrawer wheel layout', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockedUpdate.mockResolvedValue(motorcycle)
  })

  it('names the automatic layout, then offers all six, for any motor vehicle type', () => {
    renderDrawer(motorcycle)
    const options = Array.from(layoutSelect().options).map((o) => [o.value, o.textContent])
    expect(options).toEqual([
      ['', 'Automatic: Two wheels (front and rear)'],
      ['four', 'Four wheels'],
      ['two', 'Two wheels (front and rear)'],
      ['trike_2f1r', 'Trike, two front wheels'],
      ['trike_1f2r', 'Trike, two rear wheels'],
      ['dually', 'Dual rear wheels (dually)'],
      ['none', 'No wheels'],
    ])
    expect(layoutSelect()).toHaveValue('')
  })

  it('choosing dually sends only the layout', async () => {
    renderDrawer(motorcycle)
    fireEvent.change(layoutSelect(), { target: { value: 'dually' } })
    save()
    await waitFor(() => expect(mockedUpdate).toHaveBeenCalledTimes(1))
    expect(mockedUpdate.mock.calls[0][1]).toStrictEqual({ wheel_layout: 'dually' })
  })

  it('choosing Automatic on an override sends null', async () => {
    renderDrawer(truck)
    expect(layoutSelect()).toHaveValue('dually')
    fireEvent.change(layoutSelect(), { target: { value: '' } })
    save()
    await waitFor(() => expect(mockedUpdate).toHaveBeenCalledTimes(1))
    expect(mockedUpdate.mock.calls[0][1]).toStrictEqual({ wheel_layout: null })
  })

  it.each([
    ['automatic', motorcycle],
    ['an override', truck],
  ])('saving %s with no change sends nothing', (_label, vehicle) => {
    const { onClose } = renderDrawer(vehicle)
    // Present, so the no-PUT below isn't just a missing field.
    expect(layoutSelect()).toBeInTheDocument()
    save()
    expect(mockedUpdate).not.toHaveBeenCalled()
    expect(onClose).toHaveBeenCalledTimes(1)
  })
})

// A trailer's layout comes from its axle count, so all it can pick is No wheels.
const fifthWheel = {
  ...motorcycle,
  vehicle_type: 'FifthWheel',
  wheel_layout: null,
  effective_wheel_layout: 'trailer_tandem',
  default_wheel_layout: 'trailer_tandem',
} as unknown as Vehicle

const car = {
  ...motorcycle,
  vehicle_type: 'Car',
  effective_wheel_layout: 'four',
  default_wheel_layout: 'four',
} as unknown as Vehicle

const optionsOf = (select: HTMLSelectElement): (string | null)[][] =>
  Array.from(select.options).map((o) => [o.value, o.textContent])

describe('VehicleFieldsDrawer wheel layout on a trailer', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockedUpdate.mockResolvedValue(fifthWheel)
  })

  it('offers a trailer Automatic and No wheels only', () => {
    renderDrawer(fifthWheel)
    expect(optionsOf(layoutSelect())).toEqual([
      ['', 'Automatic: Tandem axle'],
      ['none', 'No wheels'],
    ])
    expect(layoutSelect()).toHaveValue('')
  })

  it("offers a car today's list and no trailer layout", () => {
    // Guard, passes at t=0. Mutant: hand every type the trailer list.
    renderDrawer(car)
    const options = optionsOf(layoutSelect())
    expect(options).toEqual([
      ['', 'Automatic: Four wheels'],
      ['four', 'Four wheels'],
      ['two', 'Two wheels (front and rear)'],
      ['trike_2f1r', 'Trike, two front wheels'],
      ['trike_1f2r', 'Trike, two rear wheels'],
      ['dually', 'Dual rear wheels (dually)'],
      ['none', 'No wheels'],
    ])
    expect(options.filter(([value]) => value?.startsWith('trailer_'))).toEqual([])
  })

  it('offers the full list to a vehicle whose type the app does not know', () => {
    // Guard, passes at t=0: an unknown type reads as null, which counts as motorized.
    // Mutant: read a null type as a trailer.
    renderDrawer({ ...truck, vehicle_type: null })
    expect(optionsOf(layoutSelect())).toHaveLength(7)
    expect(layoutSelect()).toHaveValue('dually')
  })

  it('shows Automatic for a trailer that still stores a car layout, and saves nothing for it', () => {
    // A `four` from its Car days: the backend ignores it now and honours it again if it's a Car.
    const { onClose } = renderDrawer({ ...fifthWheel, wheel_layout: 'four' })
    expect(layoutSelect()).toHaveValue('')
    // Off and back is still no change, so the `four` stays put.
    fireEvent.change(layoutSelect(), { target: { value: 'none' } })
    fireEvent.change(layoutSelect(), { target: { value: '' } })
    save()
    expect(mockedUpdate).not.toHaveBeenCalled()
    expect(onClose).toHaveBeenCalledTimes(1)
  })

  it('keeps a trailer set to No wheels on No wheels, and Automatic sends null', async () => {
    // Guard, passes at t=0. Mutant: seed every trailer as Automatic.
    renderDrawer({ ...fifthWheel, wheel_layout: 'none', effective_wheel_layout: 'none' })
    expect(layoutSelect()).toHaveValue('none')
    fireEvent.change(layoutSelect(), { target: { value: '' } })
    save()
    await waitFor(() => expect(mockedUpdate).toHaveBeenCalledTimes(1))
    expect(mockedUpdate.mock.calls[0][1]).toStrictEqual({ wheel_layout: null })
  })
})
