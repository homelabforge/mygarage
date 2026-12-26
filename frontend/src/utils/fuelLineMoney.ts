/**
 * Fuel line money in exact decimals (#344, R29). The form totals each line the
 * way the pump reads, and the summary adds them up the way the server stores the
 * parent, so nothing drifts by a cent through float maths.
 */
import { readNumber } from './decimalSafe'
import { productCents, scaled, type Amount } from './exactDecimal'

// What the form reads a typed volume and price at, and what the server stores.
const TYPED_PLACES = 6
const CENT_PLACES = 2
const LITRE_PLACES = 3
const PRICE_PLACES = 4

/** Integer division of two non-negative scaled values, half up. */
function halfUp(numerator: bigint, denominator: bigint): bigint {
  return (numerator * 2n + denominator) / (denominator * 2n)
}

/**
 * The display volume times the display price, as typed, half up to cents. It's
 * the pump's total, not the server's litres times per-litre fallback, which can
 * be a cent off in gallons.
 */
export function pumpTotal(volume: Amount, price: Amount): number {
  return productCents(volume, TYPED_PLACES, price, TYPED_PLACES)
}

/** Amounts added up in cents. */
export function sumCents(amounts: readonly Amount[]): number {
  return Number(amounts.reduce<bigint>((total, amount) => total + scaled(amount, CENT_PLACES), 0n)) / 100
}

/** The net plus the rebate. */
export function grossFromNet(net: Amount, rebate: Amount | null | undefined): number {
  return sumCents(rebate == null ? [net] : [net, rebate])
}

/** The gross less the rebate, never below 0, like the form's own total. */
export function netFromGross(gross: Amount, rebate: Amount | null | undefined): number {
  const cents = scaled(gross, CENT_PLACES) - (rebate == null ? 0n : scaled(rebate, CENT_PLACES))
  return cents > 0n ? Number(cents) / 100 : 0
}

/** Whether the rebate is more than the gross, in cents with the rebate half up, as the server settles it. */
export function rebateOverGross(gross: Amount, rebate: Amount): boolean {
  return scaled(rebate, CENT_PLACES) > scaled(gross, CENT_PLACES)
}

/**
 * A line's gross: its total, or the pump's when only the volume and price are in.
 * Takes the form's values, so a box that failed its own check counts as empty.
 */
export function lineGross(line: { liters?: unknown; price_per_unit?: unknown; cost?: unknown } | undefined): number | undefined {
  const cost = readNumber(line?.cost)
  if (cost !== undefined) return cost
  const litres = readNumber(line?.liters)
  const price = readNumber(line?.price_per_unit)
  return litres !== undefined && price !== undefined ? pumpTotal(litres, price) : undefined
}

/** Litres added up at the 3 places the server keeps. */
export function sumLitres(liters: readonly Amount[]): number {
  return Number(liters.reduce<bigint>((total, litre) => total + scaled(litre, LITRE_PLACES), 0n)) / 10 ** LITRE_PLACES
}

/**
 * The gross over the litres, half up to the 4 places the parent's price keeps,
 * the way the server works it out (R6). No litres, no price.
 */
export function pricePerLitre(gross: Amount, liters: Amount): number | undefined {
  const litres = scaled(liters, LITRE_PLACES)
  if (litres <= 0n) return undefined
  // cents / 10^2 over litres / 10^3, wanted at 10^4: cents * 10^5 / litres.
  const shift = 10n ** BigInt(PRICE_PLACES + LITRE_PLACES - CENT_PLACES)
  return Number(halfUp(scaled(gross, CENT_PLACES) * shift, litres)) / 10 ** PRICE_PLACES
}
