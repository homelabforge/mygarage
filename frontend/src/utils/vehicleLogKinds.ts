/**
 * Which records a vehicle can log, from its type, fuel, usage settings, wheel
 * layout and brakes: fuel, DEF, propane, odometer, hours, tires, brakes and
 * spot rentals.
 *
 * ★ ONE RULE, TWO SURFACES. The vehicle page's tabs and Quick Entry's buttons
 * both read this. Quick Entry used to keep its own list, which offered every
 * vehicle Fuel Up and Mileage: a fifth wheel got the engine fuel form, never
 * its propane, and an odometer it does not have.
 *
 * Pure: structural input, so a full vehicle and Quick Entry's slim row both
 * pass.
 */

import { isDieselFuelType } from '../constants/fuel'
import { NON_MOTORIZED_TYPES, NO_FUEL_TYPES } from '../schemas/vehicle'
import { getUsageTracking } from './usageTracking'

interface VehicleLogSource {
  vehicle_type?: string | null
  fuel_type?: string | null
  fuel_type_secondary?: string | null
  def_tank_capacity_liters?: number | string | null
  usage_unit?: string | null
  secondary_usage_enabled?: boolean | null
  effective_wheel_layout?: string | null
  brakes_tracked?: boolean | null
}

export interface VehicleLogKinds {
  /** Not a trailer: it has a drivetrain and an odometer. */
  motorized: boolean
  /** Fuel (or charge) fill-ups. */
  fuel: boolean
  /** Propane fills: the living-quarters types. */
  propane: boolean
  /** New DEF top-ups: a diesel in either fuel slot, which is what the API accepts. */
  def: boolean
  /** DEF records shown, read-only once the vehicle is no longer diesel. */
  defHistory: boolean
  odometer: boolean
  hours: boolean
  /** Tire tracking: anything with wheels, trailers too (a `none` layout has none, #272). */
  tires: boolean
  /** Brake measurements: wheels, unless it's a trailer with no brakes. */
  brakes: boolean
  /** Spot rentals: the living-quarters types, like propane. */
  spotRentals: boolean
}

const LIVING_QUARTERS_TYPES: readonly string[] = ['RV', 'FifthWheel', 'TravelTrailer']

export function vehicleLogKinds(vehicle: VehicleLogSource | null | undefined): VehicleLogKinds {
  // No vehicle yet (still loading, or nothing picked in Quick Entry) offers
  // nothing. A loaded vehicle with a null type has a stored type the app
  // doesn't know, and that one still gets the full motorized set.
  if (!vehicle) {
    return {
      motorized: false,
      fuel: false,
      propane: false,
      def: false,
      defHistory: false,
      odometer: false,
      hours: false,
      tires: false,
      brakes: false,
      spotRentals: false,
    }
  }
  // '' matches none of the type lists, so an unknown type lands on motorized.
  const type = vehicle.vehicle_type ?? ''
  const motorized = !(NON_MOTORIZED_TYPES as readonly string[]).includes(type)
  const { tracksDistance, tracksHours } = getUsageTracking(vehicle)
  const def = isDieselFuelType(vehicle.fuel_type) || isDieselFuelType(vehicle.fuel_type_secondary)
  // A row without the layout field reads as having wheels, as the vehicle page always has.
  const wheels = vehicle.effective_wheel_layout !== 'none'
  const livingQuarters = LIVING_QUARTERS_TYPES.includes(type)
  return {
    motorized,
    fuel: motorized && !(NO_FUEL_TYPES as readonly string[]).includes(type),
    propane: livingQuarters,
    def,
    // Kept so legacy DEF history stays visible after a fuel-type change.
    defHistory: def || Number(vehicle.def_tank_capacity_liters ?? 0) > 0,
    odometer: motorized && tracksDistance,
    hours: tracksHours,
    tires: wheels,
    // Only a false turns brakes off, so a row cached before brakes_tracked keeps them.
    brakes: wheels && vehicle.brakes_tracked !== false,
    spotRentals: livingQuarters,
  }
}

/** What "add fuel" means on this vehicle: fuel, else DEF, else propane. */
export function fillUpKind(
  kinds: Pick<VehicleLogKinds, 'fuel' | 'def' | 'propane'>,
): 'fuel' | 'def' | 'propane' | null {
  if (kinds.fuel) return 'fuel'
  if (kinds.def) return 'def'
  if (kinds.propane) return 'propane'
  return null
}
