/**
 * SupplyUsedPicker on a Number format switch (#332): every row keeps its
 * quantity, and two rows read again in one switch both land.
 */
import { describe, it, expect, afterEach, vi } from 'vitest'
import { act, fireEvent, screen } from '@testing-library/react'
import { useState } from 'react'
import { render } from '../../__tests__/test-utils'
import { setActiveDecimalSeparator, type DecimalSeparator } from '@/constants/i18n'
import SupplyUsedPicker from '../SupplyUsedPicker'
import type { Supply } from '../../types/supplies'
import type { SupplyUsedEntry } from '../../types/serviceVisit'
import type { SupplyUnit } from '../../utils/supplyUnits'

const supply = (id: number, name: string): Supply => ({
  id,
  name,
  unit_type: 'volume',
  avg_unit_cost: '10.00',
  on_hand: '20',
  is_active: true,
  is_negative: false,
  created_at: '2026-01-01T00:00:00',
  category: null,
  notes: null,
  part_number: null,
  updated_at: null,
  vin: null,
})

const supplies = [supply(1, 'Oil'), supply(2, 'Coolant')]
const units = new Map<number, SupplyUnit>([
  [1, 'L'],
  [2, 'L'],
])

const changed = vi.fn<(next: SupplyUsedEntry[]) => void>()
/** The rows' quantities as the picker last handed them up. */
const quantitiesSent = (): number[] => (changed.mock.calls.at(-1)?.[0] ?? []).map(row => row.quantity)

function Harness({ initial }: { initial: SupplyUsedEntry[] }): React.JSX.Element {
  const [value, setValue] = useState(initial)
  return (
    <SupplyUsedPicker
      value={value}
      onChange={next => {
        setValue(next)
        changed(next)
      }}
      vin="V1"
      supplies={supplies}
      unitsBySupplyId={units}
    />
  )
}

function switchTo(separator: DecimalSeparator | null): void {
  act(() => {
    setActiveDecimalSeparator(separator)
  })
}

afterEach(() => {
  switchTo(null)
  changed.mockClear()
})

const quantities = (): HTMLInputElement[] => screen.getAllByRole('textbox') as HTMLInputElement[]

describe('SupplyUsedPicker: a Number format switch', () => {
  it('seeded 1.234 and 2.345 move to "1,234" and "2,345", and a last-digit edit saves 1.235', () => {
    render(<Harness initial={[{ supply_id: 1, quantity: 1.234 }, { supply_id: 2, quantity: 2.345 }]} />)
    expect(quantities().map(box => box.value)).toEqual(['1.234', '2.345'])
    switchTo('comma')
    expect(quantities().map(box => box.value)).toEqual(['1,234', '2,345'])
    expect(quantitiesSent()).toEqual([1.234, 2.345])
    fireEvent.change(quantities()[0], { target: { value: '1,235' } })
    expect(quantitiesSent()).toEqual([1.235, 2.345])
  })

  it('a seeded 1.23 moves to "1,23" too, so typing a 4 after it gives 1.234, not 1234', () => {
    // Codex pass 2: 1.23 reads the same under either mark, so it was left as "1.23".
    render(<Harness initial={[{ supply_id: 1, quantity: 1.23 }]} />)
    switchTo('comma')
    expect(quantities()[0]).toHaveValue('1,23')
    fireEvent.change(quantities()[0], { target: { value: '1,234' } })
    expect(quantitiesSent()).toEqual([1.234])
  })

  it('two rows typed "1,234" and "2,345" (read as 1234 and 2345) both read again as 1.234 and 2.345', () => {
    render(<Harness initial={[{ supply_id: 1, quantity: 0 }, { supply_id: 2, quantity: 0 }]} />)
    fireEvent.change(quantities()[0], { target: { value: '1,234' } })
    fireEvent.change(quantities()[1], { target: { value: '2,345' } })
    expect(quantitiesSent()).toEqual([1234, 2345])
    switchTo('comma')
    expect(quantitiesSent()).toEqual([1.234, 2.345])
    expect(quantities().map(box => box.value)).toEqual(['1,234', '2,345'])
  })
})
