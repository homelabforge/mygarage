/**
 * Money box decimals: a registerDecimal box with `minFractionDigits` pads what
 * code writes (11.6 shows 11.60), never what the user types, and the form keeps
 * the number either way. The `plain` box has no option and shows what main shows.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { useState } from 'react'
import { act, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useForm } from 'react-hook-form'
import { render } from '../../../__tests__/test-utils'
import { setActiveDecimalSeparator } from '@/constants/i18n'
import { INVALID_NUMBER } from '@/schemas/shared'
import NumberInput, { registerDecimal } from '../NumberInput'

vi.mock('react-i18next', () => ({
  useTranslation: () => ({ t: (key: string) => key, i18n: { language: 'en', changeLanguage: () => Promise.resolve() } }),
  initReactI18next: { type: '3rdParty', init: () => {} },
}))

const onSubmit = vi.fn()
beforeEach(() => onSubmit.mockClear())
afterEach(() => {
  act(() => {
    setActiveDecimalSeparator(null)
  })
})

interface Values { cost?: number | typeof INVALID_NUMBER; plain?: number | typeof INVALID_NUMBER }

/** A money box and a plain box, seeded alike, plus the code writes a form makes. */
function MoneyForm({ seed, digits }: { seed?: number; digits?: number | (() => number | undefined) }): React.JSX.Element {
  const { register, handleSubmit, setValue, reset } = useForm<Values>({ defaultValues: { cost: seed, plain: seed } })
  const [shown, setShown] = useState(true)
  const [renders, setRenders] = useState(0)
  return (
    <form onSubmit={handleSubmit(v => onSubmit(v))}>
      {shown && (
        <>
          <label htmlFor="cost">Cost</label>
          <NumberInput id="cost" {...registerDecimal(register, 'cost', { minFractionDigits: digits })} />
          <label htmlFor="plain">Plain</label>
          <NumberInput id="plain" {...registerDecimal(register, 'plain')} />
        </>
      )}
      <button type="button" onClick={() => setShown(v => !v)}>Toggle</button>
      <button type="button" onClick={() => setRenders(n => n + 1)}>Rerender</button>
      <output aria-label="Renders">{renders}</output>
      <button type="button" onClick={() => setValue('cost', 14)}>Total</button>
      <button type="button" onClick={() => setValue('cost', '6.2' as never)}>Total text</button>
      <button type="button" onClick={() => reset({ cost: 0.5, plain: 0.5 })}>Reset</button>
      <button type="submit">Save</button>
    </form>
  )
}

const box = (name: string): HTMLInputElement => screen.getByLabelText(name)
const click = (name: string): Promise<void> => userEvent.click(screen.getByRole('button', { name }))

describe('registerDecimal minFractionDigits', () => {
  it('a seeded 11.6 shows 11.60 in the money box and 11.6 in the plain one, and saves 11.6', async () => {
    render(<MoneyForm seed={11.6} digits={2} />)
    expect(box('Cost')).toHaveValue('11.60')
    expect(box('Plain')).toHaveValue('11.6')
    await click('Save')
    expect(onSubmit).toHaveBeenCalledWith({ cost: 11.6, plain: 11.6 })
  })

  it('setValue of 14 shows 14.00, of the text 6.2 shows 6.20, and a reset to 0.5 shows 0.50', async () => {
    render(<MoneyForm digits={2} />)
    await click('Total')
    expect(box('Cost')).toHaveValue('14.00')
    await click('Total text')
    expect(box('Cost')).toHaveValue('6.20')
    await click('Reset')
    expect(box('Cost')).toHaveValue('0.50')
    await click('Save')
    expect(onSubmit).toHaveBeenCalledWith({ cost: 0.5, plain: 0.5 })
  })

  it('typed 11.6 over a seeded 14.00 stays 11.6 after a tab, and saves 11.6', async () => {
    render(<MoneyForm seed={14} digits={2} />)
    expect(box('Cost')).toHaveValue('14.00')
    await userEvent.clear(box('Cost'))
    await userEvent.type(box('Cost'), '11.6')
    await userEvent.tab()
    expect(box('Cost')).toHaveValue('11.6')
    await click('Save')
    expect(onSubmit).toHaveBeenCalledWith({ cost: 11.6, plain: 14 })
  })

  // True on main, false the day padding rounds: 1500.5 would show 1501.
  it('digits 0: a seeded 1500.5 shows 1500.5 and a total of 14 shows 14 (regression guard)', async () => {
    render(<MoneyForm seed={1500.5} digits={0} />)
    expect(box('Cost')).toHaveValue('1500.5')
    await click('Total')
    expect(box('Cost')).toHaveValue('14')
  })

  it('comma mark set before render: a seeded 11.6 shows 11,60 and saves 11.6', async () => {
    act(() => {
      setActiveDecimalSeparator('comma')
    })
    render(<MoneyForm seed={11.6} digits={2} />)
    expect(box('Cost')).toHaveValue('11,60')
    await click('Save')
    expect(onSubmit).toHaveBeenCalledWith({ cost: 11.6, plain: 11.6 })
  })

  it('mark switched to comma with the form open: the seeded 11.6 shows 11,60 and saves 11.6', async () => {
    render(<MoneyForm seed={11.6} digits={2} />)
    act(() => {
      setActiveDecimalSeparator('comma')
    })
    expect(box('Cost')).toHaveValue('11,60')
    await click('Save')
    expect(onSubmit).toHaveBeenCalledWith({ cost: 11.6, plain: 11.6 })
  })

  it('a getter is read at write time: 14 shows 14.00 at 2, then the text 6.2 shows 6.200 at 3', async () => {
    let digits = 2
    render(<MoneyForm digits={() => digits} />)
    await click('Total')
    expect(box('Cost')).toHaveValue('14.00')
    digits = 3
    await click('Total text')
    expect(box('Cost')).toHaveValue('6.200')
  })

  // Same box, new render with no option: the ref callback has to drop the old count, or 14 still shows 14.00.
  it('the option dropped on a re-render of the same box: a total of 14 then shows 14', async () => {
    const { rerender } = render(<MoneyForm digits={2} />)
    const cost = box('Cost')
    await click('Total')
    expect(cost).toHaveValue('14.00')
    rerender(<MoneyForm digits={undefined} />)
    expect(box('Cost')).toBe(cost)
    await click('Total')
    expect(cost).toHaveValue('14')
  })

  // Hiding the boxes and showing them again hands them back to RHF, which writes the
  // number it kept. That's a code write, so the money box pads and the plain one gets 11.6, as on main.
  it('a remount: typed 11.60 comes back 11.60 in the money box and 11.6 in the plain one, and saves 11.6', async () => {
    render(<MoneyForm digits={2} />)
    await userEvent.type(box('Cost'), '11.60')
    await userEvent.type(box('Plain'), '11.60')
    await click('Toggle')
    expect(screen.queryByLabelText('Cost')).toBeNull()
    await click('Toggle')
    expect(box('Cost')).toHaveValue('11.60')
    expect(box('Plain')).toHaveValue('11.6')
    await click('Save')
    expect(onSubmit).toHaveBeenCalledWith({ cost: 11.6, plain: 11.6 })
  })

  // The re-render runs registerDecimal's new ref callbacks and the blurs run RHF's read. With padding
  // on, any code write of the held 11.6 shows 11.60 and a re-seed shows 14.00, so only untouched typed text reads 11.6.
  it('typed 11.6 stays 11.6 through a re-render and a second blur (regression guard)', async () => {
    render(<MoneyForm seed={14} digits={2} />)
    await userEvent.clear(box('Cost'))
    await userEvent.type(box('Cost'), '11.6')
    await click('Rerender')
    expect(screen.getByLabelText('Renders')).toHaveTextContent('1')
    await userEvent.click(box('Cost'))
    await userEvent.tab()
    expect(box('Cost')).toHaveValue('11.6')
    await click('Save')
    expect(onSubmit).toHaveBeenCalledWith({ cost: 11.6, plain: 14 })
  })

  // The swap puts the user's own text back with the new mark, so it gets no padding. 4 places because the
  // swapped text already has 3. True on main, which pads nothing; padding the swap shows 1.7990.
  it('typed 1,799 in a 4-place box reads 1.799 after a switch to period, and saves 1.799 (regression guard)', async () => {
    act(() => {
      setActiveDecimalSeparator('comma')
    })
    render(<MoneyForm digits={4} />)
    await userEvent.type(box('Cost'), '1,799')
    await userEvent.tab()
    act(() => {
      setActiveDecimalSeparator('period')
    })
    expect(box('Cost')).toHaveValue('1.799')
    await click('Save')
    expect(onSubmit).toHaveBeenCalledWith({ cost: 1.799, plain: undefined })
  })
})
