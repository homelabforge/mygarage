/**
 * #332 D6/D6b: a number code writes into a box shows in the reader's notation
 * and reads back as the same number. A mark change with a form open keeps every
 * box's number, in the new notation, except typed text whose "Read as" hint was
 * up: that's the switch the hint asked for, so it's read the new way.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useLayoutEffect, useState } from 'react'
import { useForm } from 'react-hook-form'
import { render } from '../../../__tests__/test-utils'
import { setActiveDecimalSeparator, setActiveLocale, type DecimalSeparator } from '@/constants/i18n'
import { parseOptionalDecimal, toInputText } from '@/utils/decimalInput'
import { useOnUserEdit } from '@/hooks/useOnUserEdit'
import { useNumberText } from '../useNumberText'
import { INVALID_NUMBER } from '@/schemas/shared'
import NumberInput, { registerDecimal } from '../NumberInput'

vi.mock('react-i18next', async () => {
  const en = (await import('@/locales/en/common.json')).default as Record<string, unknown>
  const lookup = (key: string): unknown =>
    key.split('.').reduce<unknown>((node, part) => (node as Record<string, unknown> | undefined)?.[part], en)
  const t = (key: string, opts?: Record<string, unknown>): string => {
    const text = lookup(key)
    if (typeof text !== 'string') return key
    return text.replace(/\{\{(\w+)\}\}/g, (_, name: string) => String(opts?.[name]))
  }
  const i18n = { language: 'en', changeLanguage: () => Promise.resolve() }
  return {
    useTranslation: () => ({ t, i18n }),
    initReactI18next: { type: '3rdParty', init: () => {} },
  }
})

const onSubmit = vi.fn()
beforeEach(() => onSubmit.mockClear())
afterEach(() => {
  act(() => {
    setActiveDecimalSeparator(null)
  })
  setActiveLocale('en')
})

const hint = (n: number): string => `Read as ${n}. Meant a decimal? Change Number format in Quick settings.`

/** Switch the mark the way the Quick settings control does, with forms open. */
function switchTo(separator: DecimalSeparator): void {
  act(() => {
    setActiveDecimalSeparator(separator)
  })
}

interface Values { amount?: number | typeof INVALID_NUMBER }

/** An edit form seeded with `seed`, plus the code writes forms make. */
function SeededForm({ seed }: { seed?: number }): React.JSX.Element {
  const { register, handleSubmit, reset, setValue } = useForm<Values>({ defaultValues: { amount: seed } })
  return (
    <form onSubmit={handleSubmit(v => onSubmit(v))}>
      <label htmlFor="amount">Amount</label>
      <NumberInput id="amount" {...registerDecimal(register, 'amount')} />
      <button type="button" onClick={() => setValue('amount', 2.5)}>Fill number</button>
      <button type="button" onClick={() => setValue('amount', '1.779' as never)}>Fill text</button>
      <button type="button" onClick={() => setValue('amount', '45.500' as never)}>Fill padded</button>
      <button type="button" onClick={() => setValue('amount', '1,234' as never)}>Fill comma text</button>
      <button type="button" onClick={() => reset({ amount: 2.345 })}>Reset</button>
      <button type="submit">Save</button>
    </form>
  )
}

const amount = (): HTMLInputElement => screen.getByLabelText('Amount')

/** Focus the box and tab out without typing, which is when RHF re-reads it. */
async function passThrough(user: ReturnType<typeof userEvent.setup>): Promise<void> {
  await user.click(amount())
  await user.tab()
}

async function save(user: ReturnType<typeof userEvent.setup>): Promise<unknown> {
  await user.click(screen.getByRole('button', { name: 'Save' }))
  return onSubmit.mock.calls.at(-1)?.[0]
}

describe('registerDecimal writes numbers in the reader\'s notation (D6)', () => {
  it('comma: a seeded 1.779 shows "1,779", and a pass through it saves 1.779', async () => {
    setActiveDecimalSeparator('comma')
    const user = userEvent.setup()
    render(<SeededForm seed={1.779} />)
    expect(amount()).toHaveValue('1,779')
    await passThrough(user)
    expect(screen.queryByText(/^Read as/)).toBeNull()
    expect(await save(user)).toEqual({ amount: 1.779 })
  })

  it('comma: changing the last digit of a seeded 1.779 to 8 saves 1.778, not 1778', async () => {
    setActiveDecimalSeparator('comma')
    const user = userEvent.setup()
    render(<SeededForm seed={1.779} />)
    await user.type(amount(), '{Backspace}8')
    expect(amount()).toHaveValue('1,778')
    expect(screen.queryByText(/^Read as/)).toBeNull()
    expect(await save(user)).toEqual({ amount: 1.778 })
  })

  it('period: the same seed shows "1.779" exactly as before (guard)', async () => {
    // Guard: passes on main. Mutation: convert the text whatever the mark.
    setActiveDecimalSeparator('period')
    const user = userEvent.setup()
    render(<SeededForm seed={1.779} />)
    expect(amount()).toHaveValue('1.779')
    await user.type(amount(), '{Backspace}8')
    expect(await save(user)).toEqual({ amount: 1.778 })
  })

  it.each([
    ['comma', '2,5'],
    ['period', '2.5'],
  ] as const)('%s: setValue(2.5) over a box seeded 1.779 shows %s and holds 2.5', async (separator, shown) => {
    setActiveDecimalSeparator(separator)
    const user = userEvent.setup()
    render(<SeededForm seed={1.779} />)
    await user.click(screen.getByRole('button', { name: 'Fill number' }))
    expect(amount()).toHaveValue(shown)
    await passThrough(user)
    expect(await save(user)).toEqual({ amount: 2.5 })
  })

  it.each([
    ['comma', '2,345'],
    ['period', '2.345'],
  ] as const)('%s: reset to a second record shows %s and holds 2.345', async (separator, shown) => {
    setActiveDecimalSeparator(separator)
    const user = userEvent.setup()
    render(<SeededForm seed={1.779} />)
    await user.click(screen.getByRole('button', { name: 'Reset' }))
    expect(amount()).toHaveValue(shown)
    await passThrough(user)
    expect(await save(user)).toEqual({ amount: 2.345 })
  })

  it.each([
    ['comma', '1,779'],
    ['period', '1.779'],
  ] as const)('%s: setValue of the text "1.779" over a box seeded 2.5 shows %s and holds 1.779', async (separator, shown) => {
    // Seeded first: on an empty box the box text can't tell a code write from a read.
    setActiveDecimalSeparator(separator)
    const user = userEvent.setup()
    render(<SeededForm seed={2.5} />)
    await user.click(screen.getByRole('button', { name: 'Fill text' }))
    expect(amount()).toHaveValue(shown)
    // Saved straight away: what RHF holds from the write itself, before any blur reads the box.
    expect(await save(user)).toEqual({ amount: 1.779 })
    await passThrough(user)
    expect(screen.queryByText(/^Read as/)).toBeNull()
    expect(await save(user)).toEqual({ amount: 1.779 })
  })

  it('comma: written text keeps its digits, so "45.500" shows "45,500"', async () => {
    setActiveDecimalSeparator('comma')
    const user = userEvent.setup()
    render(<SeededForm seed={2.5} />)
    await user.click(screen.getByRole('button', { name: 'Fill padded' }))
    expect(amount()).toHaveValue('45,500')
    expect(await save(user)).toEqual({ amount: 45.5 })
    await passThrough(user)
    expect(await save(user)).toEqual({ amount: 45.5 })
  })

  it('a computed seed with float noise shows rounded, and an untouched save keeps the exact number', async () => {
    const user = userEvent.setup()
    render(<SeededForm seed={0.1 + 0.2} />)
    expect(amount()).toHaveValue('0.3')
    await passThrough(user)
    expect(await save(user)).toEqual({ amount: 0.1 + 0.2 })
  })

  it('comma: a negative seed shows "-1,5"', () => {
    setActiveDecimalSeparator('comma')
    render(<SeededForm seed={-1.5} />)
    expect(amount()).toHaveValue('-1,5')
  })
})

describe('D6b: the mark changes with a form open', () => {
  it('(a) comma to period: an untouched "1,779" becomes "1.779" and still saves 1.779', async () => {
    setActiveDecimalSeparator('comma')
    const user = userEvent.setup()
    render(<SeededForm seed={1.779} />)
    expect(amount()).toHaveValue('1,779')
    switchTo('period')
    expect(amount()).toHaveValue('1.779')
    await passThrough(user)
    expect(screen.queryByText(/^Read as/)).toBeNull()
    expect(await save(user)).toEqual({ amount: 1.779 })
  })

  it('(a) period to comma: an untouched "1.779" becomes "1,779" and still saves 1.779', async () => {
    const user = userEvent.setup()
    render(<SeededForm seed={1.779} />)
    switchTo('comma')
    expect(amount()).toHaveValue('1,779')
    await passThrough(user)
    expect(await save(user)).toEqual({ amount: 1.779 })
  })

  it('(b) period: typed "1,779" reads 1779; switching to comma takes the hint down and saves 1.779 untouched', async () => {
    setActiveDecimalSeparator('period')
    const user = userEvent.setup()
    render(<SeededForm />)
    await user.type(amount(), '1,779')
    expect(screen.getByText(hint(1779))).toBeInTheDocument()
    switchTo('comma')
    expect(screen.queryByText(/^Read as/)).toBeNull()
    // Typed text is the user's: it isn't rewritten.
    expect(amount()).toHaveValue('1,779')
    expect(await save(user)).toEqual({ amount: 1.779 })
  })

  it('(c) comma: typed "1.779" reads 1779; switching to period takes the hint down and saves 1.779 untouched', async () => {
    setActiveDecimalSeparator('comma')
    const user = userEvent.setup()
    render(<SeededForm />)
    await user.type(amount(), '1.779')
    expect(screen.getByText(hint(1779))).toBeInTheDocument()
    switchTo('period')
    expect(screen.queryByText(/^Read as/)).toBeNull()
    expect(amount()).toHaveValue('1.779')
    expect(await save(user)).toEqual({ amount: 1.779 })
  })

  it('(c) period to comma: typed "1.779" keeps 1.779 and shows "1,779", with no hint', async () => {
    const user = userEvent.setup()
    render(<SeededForm />)
    await user.type(amount(), '1.779')
    expect(screen.queryByText(/^Read as/)).toBeNull()
    switchTo('comma')
    expect(amount()).toHaveValue('1,779')
    expect(screen.queryByText(/^Read as/)).toBeNull()
    expect(await save(user)).toEqual({ amount: 1.779 })
    await passThrough(user)
    expect(await save(user)).toEqual({ amount: 1.779 })
  })

  it('(c) comma to period: typed "1,779" keeps 1.779 and shows "1.779", with no hint', async () => {
    setActiveDecimalSeparator('comma')
    const user = userEvent.setup()
    render(<SeededForm />)
    await user.type(amount(), '1,779')
    switchTo('period')
    expect(amount()).toHaveValue('1.779')
    expect(screen.queryByText(/^Read as/)).toBeNull()
    expect(await save(user)).toEqual({ amount: 1.779 })
  })

  it('(c) there and back: typed "1.779" is still 1.779 after period, comma, period', async () => {
    const user = userEvent.setup()
    render(<SeededForm />)
    await user.type(amount(), '1.779')
    switchTo('comma')
    switchTo('period')
    expect(amount()).toHaveValue('1.779')
    expect(await save(user)).toEqual({ amount: 1.779 })
  })

  it('(c) then a digit typed after the switch reads in the new notation', async () => {
    const user = userEvent.setup()
    render(<SeededForm />)
    await user.type(amount(), '1.779')
    switchTo('comma')
    await user.type(amount(), '{Backspace}8')
    expect(amount()).toHaveValue('1,778')
    expect(screen.queryByText(/^Read as/)).toBeNull()
    expect(await save(user)).toEqual({ amount: 1.778 })
  })

  it.each(['1.5', '12.50', '1.234.567', '1,234.5'])('typed %j reads the same with either mark, so a switch leaves it as typed (guard)', async text => {
    // Guard: passes on main. Mutation: swap the separator in every typed box.
    const user = userEvent.setup()
    render(<SeededForm />)
    await user.type(amount(), text)
    const before = await save(user)
    switchTo('comma')
    expect(amount()).toHaveValue(text)
    expect(await save(user)).toEqual(before)
  })

  /** A controlled caller that parses each change, like RecurrenceFields. */
  function ParsedOnChange({ onParsed }: { onParsed: (n: number | undefined) => void }): React.JSX.Element {
    const [text, setText] = useState('')
    const [parsed, setParsed] = useState<number | undefined>(undefined)
    return (
      <>
        <label htmlFor="every">Every</label>
        <NumberInput
          id="every"
          parsedOnChange
          value={text}
          onChange={e => {
            const next = parseOptionalDecimal(e.target.value)
            onParsed(next)
            setText(e.target.value)
            setParsed(next)
          }}
        />
        <output>{String(parsed)}</output>
      </>
    )
  }

  it('(d) a parsedOnChange caller hears the new reading of its typed text', async () => {
    const onParsed = vi.fn()
    const user = userEvent.setup()
    render(<ParsedOnChange onParsed={onParsed} />)
    await user.type(screen.getByLabelText('Every'), '1,779')
    expect(screen.getByRole('status')).toHaveTextContent('1779')
    expect(screen.getByText(hint(1779))).toBeInTheDocument()
    switchTo('comma')
    expect(screen.getByRole('status')).toHaveTextContent('1.779')
    expect(screen.queryByText(/^Read as/)).toBeNull()
    expect(screen.getByLabelText('Every')).toHaveValue('1,779')
  })

  it('(d) a parsedOnChange caller with no hint up gets its "1.779" back as "1,779", still 1.779', async () => {
    const onParsed = vi.fn()
    const user = userEvent.setup()
    render(<ParsedOnChange onParsed={onParsed} />)
    await user.type(screen.getByLabelText('Every'), '1.779')
    expect(screen.getByRole('status')).toHaveTextContent('1.779')
    switchTo('comma')
    expect(screen.getByLabelText('Every')).toHaveValue('1,779')
    expect(screen.getByRole('status')).toHaveTextContent('1.779')
    expect(onParsed).toHaveBeenLastCalledWith(1.779)
    expect(screen.queryByText(/^Read as/)).toBeNull()
  })

  it('(d) a parsedOnChange caller whose reading is the same either way hears nothing (guard)', async () => {
    // Guard: passes on main. Mutation: re-send every typed box on a switch.
    const onParsed = vi.fn()
    const user = userEvent.setup()
    render(<ParsedOnChange onParsed={onParsed} />)
    await user.type(screen.getByLabelText('Every'), '12,5')
    const calls = onParsed.mock.calls.length
    switchTo('comma')
    expect(onParsed).toHaveBeenCalledTimes(calls)
  })

  interface Fill { volume?: number; price?: number; total?: number }

  /** Volume and price total on a user edit, as the record forms do (useOnUserEdit). */
  function Totalling(): React.JSX.Element {
    const { register, handleSubmit, setValue, subscribe } = useForm<Fill>()
    useOnUserEdit(subscribe, ['volume', 'price'], values => {
      const v = Number(values.volume)
      const p = Number(values.price)
      if (Number.isFinite(v) && Number.isFinite(p)) setValue('total', Number((v * p).toFixed(2)))
    })
    return (
      <form onSubmit={handleSubmit(v => onSubmit(v))}>
        <label htmlFor="volume">Volume</label>
        <NumberInput id="volume" {...registerDecimal(register, 'volume')} />
        <label htmlFor="price">Price</label>
        <NumberInput id="price" {...registerDecimal(register, 'price')} />
        <label htmlFor="total">Total</label>
        <NumberInput id="total" {...registerDecimal(register, 'total')} />
        <button type="submit">Save</button>
      </form>
    )
  }

  it('(e) a typed total survives a switch when no box\'s reading changed (guard)', async () => {
    // Guard: passes on main, which never re-reads. Mutation: re-read every typed box on a switch,
    // which RHF reports as a user edit, so the price re-totals over the 75.00 the user typed.
    const user = userEvent.setup()
    render(<Totalling />)
    await user.type(screen.getByLabelText('Volume'), '40')
    await user.type(screen.getByLabelText('Price'), '2')
    await user.clear(screen.getByLabelText('Total'))
    await user.type(screen.getByLabelText('Total'), '75.00')
    switchTo('comma')
    expect(await save(user)).toEqual({ volume: 40, price: 2, total: 75 })
  })

  it('(e) a typed price that reads the same number in the new notation never re-totals over a typed total', async () => {
    // The 1000x Codex proved: re-reading "1.779" under a comma made the price 1779 and re-totalled 75.00 to 71160.
    const user = userEvent.setup()
    render(<Totalling />)
    await user.type(screen.getByLabelText('Volume'), '40')
    await user.type(screen.getByLabelText('Price'), '1.779')
    await user.clear(screen.getByLabelText('Total'))
    await user.type(screen.getByLabelText('Total'), '75.00')
    switchTo('comma')
    expect(screen.getByLabelText('Price')).toHaveValue('1,779')
    expect(screen.getByLabelText('Total')).toHaveValue('75.00')
    expect(await save(user)).toEqual({ volume: 40, price: 1.779, total: 75 })
  })

  it('(e) a price whose reading did change re-totals, because the number really moved', async () => {
    const user = userEvent.setup()
    render(<Totalling />)
    await user.type(screen.getByLabelText('Volume'), '40')
    await user.type(screen.getByLabelText('Price'), '1,779')
    expect(screen.getByLabelText('Total')).toHaveValue('71160')
    switchTo('comma')
    expect(screen.getByLabelText('Total')).toHaveValue('71,16')
    expect(await save(user)).toEqual({ volume: 40, price: 1.779, total: 71.16 })
  })

  it('(f) a seeded box typed in and put back keeps its number too: "1,779" becomes "1.779"', async () => {
    setActiveDecimalSeparator('comma')
    const user = userEvent.setup()
    render(<SeededForm seed={1.779} />)
    await user.type(amount(), '1{Backspace}')
    expect(amount()).toHaveValue('1,779')
    switchTo('period')
    expect(amount()).toHaveValue('1.779')
    expect(screen.queryByText(/^Read as/)).toBeNull()
    expect(await save(user)).toEqual({ amount: 1.779 })
  })

  /** A controlled box code seeds from state, like SupplyUsedPicker's quantities. */
  function ControlledSeed({ seed }: { seed: number }): React.JSX.Element {
    const [text, setText] = useState(() => toInputText(seed))
    return (
      <>
        <label htmlFor="qty">Quantity</label>
        <NumberInput id="qty" value={text} onChange={e => setText(e.target.value)} />
        <button type="button" onClick={() => onSubmit(parseOptionalDecimal(text))}>Save</button>
      </>
    )
  }

  it('(g) a controlled box code seeded "1.234" is handed "1,234" on a switch, so it still saves 1.234', async () => {
    const user = userEvent.setup()
    render(<ControlledSeed seed={1.234} />)
    expect(screen.getByLabelText('Quantity')).toHaveValue('1.234')
    switchTo('comma')
    expect(screen.getByLabelText('Quantity')).toHaveValue('1,234')
    expect(screen.queryByText(/^Read as/)).toBeNull()
    await user.click(screen.getByRole('button', { name: 'Save' }))
    expect(onSubmit).toHaveBeenLastCalledWith(1.234)
  })

  it('(g) a controlled seed that reads the same either way moves to the new notation too', async () => {
    const user = userEvent.setup()
    render(<ControlledSeed seed={1.5} />)
    switchTo('comma')
    expect(screen.getByLabelText('Quantity')).toHaveValue('1,5')
    await user.click(screen.getByRole('button', { name: 'Save' }))
    expect(onSubmit).toHaveBeenLastCalledWith(1.5)
  })

  it.each([1234, -7])('(g) a whole-number seed %d has no mark, so a switch leaves it alone (guard)', async seed => {
    // Guard: passes on main. Mutation: hand every controlled box a change on a switch.
    const user = userEvent.setup()
    render(<ControlledSeed seed={seed} />)
    switchTo('comma')
    expect(screen.getByLabelText('Quantity')).toHaveValue(String(seed))
    await user.click(screen.getByRole('button', { name: 'Save' }))
    expect(onSubmit).toHaveBeenLastCalledWith(seed)
  })

  it('(g) typed "12.5" in a controlled box reads the same either way, so a switch leaves it as typed (guard)', async () => {
    // Guard: passes on main. Mutation: re-notate typed text the way code text is.
    const user = userEvent.setup()
    render(<ControlledSeed seed={2} />)
    await user.clear(screen.getByLabelText('Quantity'))
    await user.type(screen.getByLabelText('Quantity'), '12.5')
    switchTo('comma')
    expect(screen.getByLabelText('Quantity')).toHaveValue('12.5')
    await user.click(screen.getByRole('button', { name: 'Save' }))
    expect(onSubmit).toHaveBeenLastCalledWith(12.5)
  })

  it('comma text code wrote under a period ("1,234" = 1234) keeps 1234 after a switch: nobody typed it', async () => {
    // Fable r2 F-5: only typed text the hint was up for is read the new way.
    const user = userEvent.setup()
    render(<SeededForm seed={2.5} />)
    await user.click(screen.getByRole('button', { name: 'Fill comma text' }))
    expect(await save(user)).toEqual({ amount: 1234 })
    switchTo('comma')
    expect(amount()).toHaveValue('1234')
    expect(await save(user)).toEqual({ amount: 1234 })
    await passThrough(user)
    expect(await save(user)).toEqual({ amount: 1234 })
  })

  it('a box that unmounted before the switch is left alone', async () => {
    setActiveDecimalSeparator('comma')
    function Toggled(): React.JSX.Element {
      const { register } = useForm<Values>({ defaultValues: { amount: 1.779 } })
      const [shown, setShown] = useState(true)
      return (
        <>
          {shown ? <NumberInput aria-label="Amount" {...registerDecimal(register, 'amount')} /> : null}
          <button type="button" onClick={() => setShown(s => !s)}>Toggle</button>
        </>
      )
    }
    const user = userEvent.setup()
    render(<Toggled />)
    await user.click(screen.getByRole('button', { name: 'Toggle' }))
    expect(() => switchTo('period')).not.toThrow()
    await user.click(screen.getByRole('button', { name: 'Toggle' }))
    expect(amount()).toHaveValue('1.779')
  })
})

describe('D6b: a useNumberText box on a mark change', () => {
  function HookBox({ seed }: { seed?: number }): React.JSX.Element {
    const box = useNumberText(seed)
    return (
      <>
        <label htmlFor="hours">Hours</label>
        <NumberInput id="hours" value={box.text} onChange={e => box.setText(e.target.value)} />
        <button type="button" onClick={() => onSubmit(box.value())}>Save</button>
      </>
    )
  }

  const hours = (): HTMLInputElement => screen.getByLabelText('Hours')

  async function saveHook(user: ReturnType<typeof userEvent.setup>): Promise<unknown> {
    await user.click(screen.getByRole('button', { name: 'Save' }))
    return onSubmit.mock.calls.at(-1)?.[0]
  }

  it('untouched: moves to "1,779" and still hands back the exact seeded number', async () => {
    const seed = 0.1 + 1.679
    const user = userEvent.setup()
    render(<HookBox seed={seed} />)
    expect(hours()).toHaveValue('1.779')
    switchTo('comma')
    expect(hours()).toHaveValue('1,779')
    expect(await saveHook(user)).toBe(seed)
  })

  it('typed "1.779": keeps 1.779 and shows "1,779"', async () => {
    const user = userEvent.setup()
    render(<HookBox />)
    await user.type(hours(), '1.779')
    switchTo('comma')
    expect(hours()).toHaveValue('1,779')
    expect(screen.queryByText(/^Read as/)).toBeNull()
    expect(await saveHook(user)).toBe(1.779)
  })

  it('typed "1,779" with the hint up: the switch reads it as 1.779 and the hint goes', async () => {
    const user = userEvent.setup()
    render(<HookBox />)
    await user.type(hours(), '1,779')
    expect(screen.getByText(hint(1779))).toBeInTheDocument()
    switchTo('comma')
    expect(hours()).toHaveValue('1,779')
    expect(screen.queryByText(/^Read as/)).toBeNull()
    expect(await saveHook(user)).toBe(1.779)
  })
})

describe('D6b: a box that mounts in the commit that changes the mark', () => {
  // useDecimalSeparatorSync switches the mark in a layout effect high in the tree,
  // after the layout effects of whatever mounted below it in the same commit.
  function SwitchOnMount({ children }: { children: React.ReactNode }): React.JSX.Element {
    useLayoutEffect(() => {
      setActiveDecimalSeparator('comma')
    }, [])
    return <>{children}</>
  }

  function Seeded({ seed }: { seed: number }): React.JSX.Element {
    const [text, setText] = useState(() => toInputText(seed))
    return <NumberInput aria-label="Qty" value={text} onChange={e => setText(e.target.value)} />
  }

  function HookSeeded({ seed }: { seed: number }): React.JSX.Element {
    const box = useNumberText(seed)
    return <NumberInput aria-label="Qty" value={box.text} onChange={e => box.setText(e.target.value)} />
  }

  it('a controlled box seeded "1.234" under the old mark still gets "1,234"', () => {
    render(<SwitchOnMount><Seeded seed={1.234} /></SwitchOnMount>)
    expect(screen.getByLabelText('Qty')).toHaveValue('1,234')
  })

  it('a useNumberText box seeded 1.5 under the old mark still moves to "1,5"', () => {
    render(<SwitchOnMount><HookSeeded seed={1.5} /></SwitchOnMount>)
    expect(screen.getByLabelText('Qty')).toHaveValue('1,5')
  })
})

describe('NumberInput placeholders follow the mark (D6)', () => {
  it('comma: a plain decimal placeholder "45.500" shows "45,500"', () => {
    setActiveDecimalSeparator('comma')
    render(<NumberInput aria-label="kWh" placeholder="45.500" />)
    expect(screen.getByLabelText('kWh')).toHaveAttribute('placeholder', '45,500')
  })

  it('period: "45.500" stays as it is (guard)', () => {
    // Guard: passes on main. Mutation: swap the dot whatever the mark.
    render(<NumberInput aria-label="kWh" placeholder="45.500" />)
    expect(screen.getByLabelText('kWh')).toHaveAttribute('placeholder', '45.500')
  })

  it.each(['—', 'e.g. 1.5', '72420', ''])('comma: %j is not a plain decimal with a dot, so it passes through (guard)', text => {
    // Guard: passes on main. Mutation: swap any dot in any placeholder.
    setActiveDecimalSeparator('comma')
    render(<NumberInput aria-label="Box" placeholder={text} />)
    expect(screen.getByLabelText('Box')).toHaveAttribute('placeholder', text)
  })

  it('the placeholder follows a switch with the box on screen', () => {
    render(<NumberInput aria-label="kWh" placeholder="0.000" />)
    switchTo('comma')
    expect(screen.getByLabelText('kWh')).toHaveAttribute('placeholder', '0,000')
  })
})
