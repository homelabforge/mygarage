/**
 * A new fill-up needs a reading and an amount before the form sends it. Tests
 * about something else fill both here, in whichever controls the form shows,
 * and leave alone any the test already filled.
 */
import { fireEvent } from '@testing-library/react'

function fillIfEmpty(id: string, value: string): boolean {
  const input = document.getElementById(id) as HTMLInputElement | null
  if (!input) return false
  if (input.value === '') fireEvent.change(input, { target: { value } })
  return true
}

/** Fill the odometer (or engine hours) and the volume (or kWh, or propane) if they're empty. */
export function fillReadingAndAmount(reading = '1000', amount = '40'): void {
  if (!fillIfEmpty('odometer_km', reading)) fillIfEmpty('engine_hours', reading)
  if (!fillIfEmpty('liters', amount) && !fillIfEmpty('kwh', amount)) fillIfEmpty('propane_liters', amount)
}
