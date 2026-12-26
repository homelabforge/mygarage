/**
 * Money and quantities as exact decimals: scaled BigInts, half up like the
 * server's quantize(ROUND_HALF_UP). Float maths rounds 1 × 1.0050 down to 1.00.
 */

export type Amount = string | number

/**
 * A number as the decimal text JSON.stringify sends: the shortest that reads
 * back as it, which the server rounds once. toFixed would round it first, so
 * 1.000000000000045 would go up twice.
 */
export function decimalText(value: number): string {
  const text = String(value)
  const exp = /^(-?)(\d+)(?:\.(\d+))?e([+-]\d+)$/.exec(text)
  if (!exp) return text
  const [, sign, whole, frac = '', power] = exp
  const digits = whole + frac
  const point = whole.length + Number(power)
  if (point <= 0) return `${sign}0.${'0'.repeat(-point)}${digits}`
  if (point >= digits.length) return sign + digits + '0'.repeat(point - digits.length)
  return `${sign}${digits.slice(0, point)}.${digits.slice(point)}`
}

/** `value` as an integer count of 10^-places, rounded half up. */
export function scaled(value: Amount, places: number): bigint {
  const text = typeof value === 'number' ? decimalText(value) : value.trim()
  const match = /^(-?)(\d*)(?:\.(\d*))?$/.exec(text)
  if (!match) return 0n
  const [, sign, whole, frac = ''] = match
  const padded = (frac + '0'.repeat(places + 1)).slice(0, places + 1)
  let units = BigInt((whole || '0') + padded.slice(0, places))
  if (Number(padded[places]) >= 5) units += 1n
  return sign === '-' ? -units : units
}

/** a × b in cents, half up, each side read at its own places first. */
export function productCents(a: Amount, aPlaces: number, b: Amount, bPlaces: number): number {
  const product = scaled(a, aPlaces) * scaled(b, bPlaces)
  const shift = 10n ** BigInt(aPlaces + bPlaces - 2)
  const cents = (product + shift / 2n) / shift
  return Number(cents) / 100
}
