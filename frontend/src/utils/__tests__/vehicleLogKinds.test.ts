/**
 * Which records a vehicle can log. The vehicle page's tabs and Quick Entry's
 * buttons both read these, so a fifth wheel offers propane in both places and
 * mileage in neither.
 */
import { describe, it, expect } from 'vitest'
import { fillUpKind, vehicleLogKinds } from '../vehicleLogKinds'
import { makeVehicleStatistics } from '../../__tests__/factories'

describe('vehicleLogKinds', () => {
  it('gives a fifth wheel propane, and no fuel, DEF or odometer', () => {
    expect(vehicleLogKinds({ vehicle_type: 'FifthWheel', usage_unit: 'distance' })).toEqual({
      motorized: false,
      fuel: false,
      propane: true,
      def: false,
      defHistory: false,
      odometer: false,
      hours: false,
      tires: true,
      brakes: true,
      spotRentals: true,
    })
  })

  it.each(['Trailer', 'TravelTrailer'])('gives a %s no odometer, even when it tracks distance', (type) => {
    const kinds = vehicleLogKinds({ vehicle_type: type, usage_unit: 'distance' })

    expect(kinds.odometer).toBe(false)
    expect(kinds.fuel).toBe(false)
  })

  it('gives a motorhome fuel, propane and an odometer', () => {
    const kinds = vehicleLogKinds({ vehicle_type: 'RV', fuel_type: 'gasoline' })

    expect([kinds.fuel, kinds.propane, kinds.odometer, kinds.def]).toEqual([true, true, true, false])
  })

  it('lets a diesel log DEF, on either fuel slot', () => {
    const diesel = vehicleLogKinds({ vehicle_type: 'Truck', fuel_type: 'diesel' })
    // With no DEF tank size set, the DEF tab still shows.
    expect([diesel.def, diesel.defHistory]).toEqual([true, true])
    expect(
      vehicleLogKinds({ vehicle_type: 'Truck', fuel_type: 'gasoline', fuel_type_secondary: 'diesel' }).def,
    ).toBe(true)
    expect(vehicleLogKinds({ vehicle_type: 'Truck', fuel_type: 'gasoline' }).def).toBe(false)
  })

  it('shows, but cannot add to, the DEF history of a vehicle that is no longer diesel', () => {
    // The API refuses a DEF record unless a fuel slot is diesel.
    const kinds = vehicleLogKinds({ vehicle_type: 'Car', fuel_type: 'gasoline', def_tank_capacity_liters: '18.9' })

    expect([kinds.defHistory, kinds.def]).toEqual([true, false])
  })

  it('gives an hours-only machine hours, not an odometer', () => {
    const kinds = vehicleLogKinds({ vehicle_type: 'Tractor', usage_unit: 'hours' })

    expect([kinds.hours, kinds.odometer]).toEqual([true, false])
  })

  it('gives a bicycle an odometer and no fuel', () => {
    const kinds = vehicleLogKinds({ vehicle_type: 'Bicycle' })

    expect([kinds.odometer, kinds.fuel]).toEqual([true, false])
  })

  it('gives a car tires and brakes', () => {
    const kinds = vehicleLogKinds({ vehicle_type: 'Car', effective_wheel_layout: 'four' })

    expect([kinds.tires, kinds.brakes]).toEqual([true, true])
  })

  it('gives a none layout neither', () => {
    // A boat's default, or a `none` override on anything (#272).
    const kinds = vehicleLogKinds({ vehicle_type: 'Car', effective_wheel_layout: 'none' })

    expect([kinds.tires, kinds.brakes]).toEqual([false, false])
  })

  it('gives a fifth wheel tires and brakes', () => {
    const kinds = vehicleLogKinds({
      vehicle_type: 'FifthWheel',
      effective_wheel_layout: 'trailer_tandem',
      brakes_tracked: true,
    })

    expect([kinds.tires, kinds.brakes]).toEqual([true, true])
  })

  it('gives a trailer tires and no brakes when its brakes are not tracked', () => {
    // A plain trailer with no Brake Type set, or one set to None.
    const kinds = vehicleLogKinds({
      vehicle_type: 'Trailer',
      effective_wheel_layout: 'trailer_single',
      brakes_tracked: false,
    })

    expect([kinds.tires, kinds.brakes]).toEqual([true, false])
  })

  it('gives a trailer with a none layout neither', () => {
    // Guard, passes at t=0: four axles or more resolve to none, and so does a
    // none override. Mutant: give every trailer tires whatever its layout.
    const kinds = vehicleLogKinds({
      vehicle_type: 'TravelTrailer',
      effective_wheel_layout: 'none',
      brakes_tracked: true,
    })

    expect([kinds.tires, kinds.brakes]).toEqual([false, false])
  })

  it('still gives a trailer no odometer', () => {
    // Its tires don't bring an odometer along, even when it says it tracks distance.
    const kinds = vehicleLogKinds({
      vehicle_type: 'FifthWheel',
      usage_unit: 'distance',
      effective_wheel_layout: 'trailer_tandem',
      brakes_tracked: true,
    })

    expect([kinds.tires, kinds.odometer]).toEqual([true, false])
  })

  it('reads a row without brakes_tracked as braked', () => {
    // A Quick Entry row or offline copy cached by an older build has no
    // brakes_tracked. Brakes stay put until the refetch lands.
    const kinds = vehicleLogKinds({ vehicle_type: 'FifthWheel', effective_wheel_layout: 'trailer_tandem' })

    expect([kinds.tires, kinds.brakes]).toEqual([true, true])
  })

  it('reads a null brakes_tracked as braked', () => {
    // Guard, passes at t=0: only a false turns brakes off. Mutants: `brakes_tracked === true`,
    // and one that keeps a missing field braked but reads null as off.
    const kinds = vehicleLogKinds({
      vehicle_type: 'FifthWheel',
      effective_wheel_layout: 'trailer_tandem',
      brakes_tracked: null,
    })

    expect([kinds.tires, kinds.brakes]).toEqual([true, true])
  })

  it('reads a missing layout as wheels', () => {
    // The vehicle page's old `!== 'none'`: a row without the field keeps its tabs.
    const kinds = vehicleLogKinds({ vehicle_type: 'Car' })

    expect([kinds.tires, kinds.brakes]).toEqual([true, true])
  })

  it.each([
    ['RV', true],
    ['FifthWheel', true],
    ['TravelTrailer', true],
    ['Car', false],
    ['Trailer', false],
  ])('gives spot rentals to the living-quarters types only (%s)', (type, expected) => {
    expect(vehicleLogKinds({ vehicle_type: type }).spotRentals).toBe(expected)
  })

  it('offers no tires, brakes or spot rentals before the vehicle is known', () => {
    const kinds = vehicleLogKinds(null)

    expect([kinds.tires, kinds.brakes, kinds.spotRentals]).toEqual([false, false, false])
  })

  it('offers nothing before the vehicle is known', () => {
    expect(Object.values(vehicleLogKinds(null)).some(Boolean)).toBe(false)
  })

  it('treats a loaded vehicle whose type the app does not know as motorized', () => {
    // The API reads a type it doesn't recognise as null. The vehicle is still
    // there, so it gets the full logging set, not the trailer one or nothing.
    expect(vehicleLogKinds({ vehicle_type: null, usage_unit: 'distance' })).toEqual({
      motorized: true,
      fuel: true,
      propane: false,
      def: false,
      defHistory: false,
      odometer: true,
      hours: false,
      tires: true,
      brakes: true,
      spotRentals: false,
    })
  })

  it('reads the dashboard row of a vehicle with an unknown type as motorized', () => {
    const kinds = vehicleLogKinds(makeVehicleStatistics({ vehicle_type: null }))

    expect([kinds.motorized, kinds.fuel, kinds.odometer, kinds.propane]).toEqual([true, true, true, false])
  })

  it('still offers nothing for a vehicle that has not been found (guard)', () => {
    // Guard, passes at t=0: Quick Entry's .find() hands over undefined before a
    // vehicle is picked, and that must not read as an unknown-typed vehicle.
    // Mutant: treat a nullish source like a null type (`vehicle ?? {}`).
    expect(Object.values(vehicleLogKinds(undefined)).some(Boolean)).toBe(false)
  })
})

describe('fillUpKind', () => {
  it.each([
    [{ fuel: true, def: true, propane: true }, 'fuel'],
    [{ fuel: false, def: true, propane: true }, 'def'],
    [{ fuel: false, def: false, propane: true }, 'propane'],
    [{ fuel: false, def: false, propane: false }, null],
  ] as const)('reads "add fuel" as the first fill-up the vehicle has', (kinds, expected) => {
    expect(fillUpKind(kinds)).toBe(expected)
  })
})
