import type { UnitFieldOrigin } from './unitFormat'

/**
 * An odometer as typed, with the canonical value it was seeded from.
 *
 * A single value rather than a typed string plus a sibling origin: keeping
 * them in one object means a reset can never clear one and forget the other,
 * and typing can never drop the origin it has to keep carrying forward. See
 * `utils/unitFormat.ts` for what the origin is for.
 */
export interface OdometerFieldValue {
  typed: string
  origin: UnitFieldOrigin
}

/** A blank odometer field, with no canonical origin to preserve. */
export const EMPTY_ODOMETER: OdometerFieldValue = {
  typed: '',
  origin: { canonical: null, display: '' },
}
