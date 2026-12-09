import { useMemo } from 'react'
import { useTranslation } from 'react-i18next'

import { NON_MOTORIZED_TYPES } from '../../schemas/vehicle'
import type { Vehicle, VehicleUpdate } from '../../types/vehicle'

/** One of the wheel layouts the backend knows (#272), the trailer ones included. */
export type WheelLayoutId = NonNullable<Vehicle['effective_wheel_layout']>

/** A layout a vehicle can store. The trailer ones come from its axles and are never saved. */
type StoredWheelLayoutId = NonNullable<VehicleUpdate['wheel_layout']>

/** Every layout the picker can save, in the order it lists them. */
export const WHEEL_LAYOUT_IDS = [
  'four',
  'two',
  'trike_2f1r',
  'trike_1f2r',
  'dually',
  'none',
] as const satisfies readonly StoredWheelLayoutId[]

/** A trailer's layout comes from its axle count, so No wheels is all it can pick. */
const TRAILER_WHEEL_LAYOUT_IDS = ['none'] as const satisfies readonly StoredWheelLayoutId[]

/** The layouts the picker offers this vehicle type. An unknown (null) type gets the full list. */
export function offeredWheelLayouts(vehicleType: string | null | undefined): readonly StoredWheelLayoutId[] {
  return (NON_MOTORIZED_TYPES as readonly string[]).includes(vehicleType ?? '')
    ? TRAILER_WHEEL_LAYOUT_IDS
    : WHEEL_LAYOUT_IDS
}

/**
 * The stored layout, if the picker offers it to this vehicle's type. A trailer still
 * holding `four` from its Car days gets null, since the backend ignores it until it's a Car again.
 */
export function chosenWheelLayout(
  vehicle: Pick<Vehicle, 'vehicle_type' | 'wheel_layout'>,
): StoredWheelLayoutId | null {
  const stored = vehicle.wheel_layout
  return stored != null && offeredWheelLayouts(vehicle.vehicle_type).includes(stored) ? stored : null
}

/** The single, tandem and triple layouts. A trailer gets one from its Axles field, not the picker. */
export function isTrailerLayout(id: WheelLayoutId): boolean {
  return id.startsWith('trailer_')
}

interface WheelLayoutText {
  /** "Four wheels", "Two wheels (front and rear)" and so on. */
  layoutLabel: (id: WheelLayoutId) => string
  /** "Automatic: Four wheels", for the option that follows the vehicle type. */
  autoLabel: (id: WheelLayoutId) => string
}

/**
 * The names of the wheel layouts.
 *
 * Literal t() keys only, same as useBrakeText: the i18n usage check can't see
 * a computed key, so a typo would ship the raw key.
 */
export function useWheelLayoutText(): WheelLayoutText {
  const { t } = useTranslation('vehicles')

  // Stable per language, so a caller can memo on these.
  return useMemo(() => {
    const layoutLabels: Record<WheelLayoutId, string> = {
      four: t('wheelLayout.four'),
      two: t('wheelLayout.two'),
      trike_2f1r: t('wheelLayout.trike_2f1r'),
      trike_1f2r: t('wheelLayout.trike_1f2r'),
      dually: t('wheelLayout.dually'),
      none: t('wheelLayout.none'),
      trailer_single: t('wheelLayout.trailer_single'),
      trailer_tandem: t('wheelLayout.trailer_tandem'),
      trailer_triple: t('wheelLayout.trailer_triple'),
    }
    return {
      layoutLabel: (id) => layoutLabels[id],
      autoLabel: (id) => t('wheelLayout.autoNamed', { layout: layoutLabels[id] }),
    }
  }, [t])
}
