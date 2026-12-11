/**
 * useMarkCarry: a form that keeps a number box's text in its own state moves
 * that text to the new decimal mark on a switch, even while the box is hidden
 * (#332, F-4). Without it, typed `1.250` comes back after a switch to comma and
 * reads as 1250.
 */
import { describe, it, expect, afterEach, vi } from 'vitest'
import { useCallback, useState } from 'react'
import { act, render, renderHook, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { setActiveDecimalSeparator, type DecimalSeparator } from '@/constants/i18n'
import NumberInput from '@/components/ui/NumberInput'
import { useNumberText } from '@/components/ui/useNumberText'
import { readTypedNumber } from '@/utils/decimalInput'
import { movedTexts, useCarriedOdometer, useCarriedText, useMarkCarry } from '../useMarkCarry'

function switchTo(separator: DecimalSeparator | null): void {
  act(() => {
    setActiveDecimalSeparator(separator)
  })
}

afterEach(() => switchTo(null))

function useHeldText(seed: string): [string, (text: string) => void] {
  const [text, setText] = useState(seed)
  useMarkCarry((move) => setText(move))
  return [text, setText]
}

/** A form holding the box's text, with a toggle that hides the box. */
function HidingForm({
  startHidden = false,
  onBoxChange,
}: {
  startHidden?: boolean
  onBoxChange?: (text: string) => void
}): React.ReactElement {
  const [text, setText] = useHeldText('')
  const [shown, setShown] = useState(!startHidden)
  return (
    <>
      <button type="button" onClick={() => setShown((now) => !now)}>
        toggle
      </button>
      {shown && (
        <NumberInput
          aria-label="box"
          value={text}
          onChange={(e) => {
            onBoxChange?.(e.target.value)
            setText(e.target.value)
          }}
        />
      )}
      <output>{text}</output>
    </>
  )
}

const toggle = (): Promise<void> => userEvent.click(screen.getByRole('button', { name: 'toggle' }))
const held = (): string | null => screen.getByRole('status').textContent

describe('useMarkCarry', () => {
  it('moves held text to the new mark with no box on screen, both ways', () => {
    const { result } = renderHook(() => useHeldText('1.250'))
    switchTo('comma')
    expect(result.current[0]).toBe('1,250')
    switchTo('period')
    expect(result.current[0]).toBe('1.250')
  })

  it('moves plain decimal text to the new notation too, same number', () => {
    const { result } = renderHook(() => useHeldText('1.25'))
    switchTo('comma')
    expect(result.current[0]).toBe('1,25')
  })

  it('leaves text that is not a plain decimal', () => {
    const { result } = renderHook(() => useHeldText('1,234.56'))
    switchTo('comma')
    expect(result.current[0]).toBe('1,234.56')
  })

  it('leaves text the old mark read as grouping, so it reads the new way', () => {
    const { result } = renderHook(() => useHeldText('1,250'))
    switchTo('comma')
    expect(result.current[0]).toBe('1,250')
  })

  it('stops listening once the form is gone', () => {
    const carry = vi.fn()
    const { unmount } = renderHook(() => useMarkCarry(carry))
    unmount()
    switchTo('comma')
    expect(carry).not.toHaveBeenCalled()
  })

  it('a box hidden through a switch comes back with its number', async () => {
    render(<HidingForm />)
    await userEvent.type(screen.getByRole('textbox', { name: 'box' }), '1.250')
    await toggle()
    switchTo('comma')
    await toggle()
    expect(screen.getByRole('textbox', { name: 'box' })).toHaveValue('1,250')
    expect(screen.queryByText(/numberInput/)).not.toBeInTheDocument()
  })

})

/**
 * Who hears a switch first: the form, or the box on screen. useMarkCarry listens
 * again on every render of a form whose carry is a fresh function, so the box
 * (a child, whose effects run first) usually goes first. A form with a steady
 * carry that shows the box later goes first. Either way they end on the same text.
 */
function OrderForm({ steady, order }: { steady: boolean; order: string[] }): React.ReactElement {
  const [text, setText] = useState('')
  const [shown, setShown] = useState(false)
  const fresh = (move: (t: string) => string): void => {
    order.push('form')
    setText(move)
  }
  const kept = useCallback((move: (t: string) => string): void => {
    order.push('form')
    setText(move)
  }, [order])
  useMarkCarry(steady ? kept : fresh)
  return (
    <>
      <button type="button" onClick={() => setShown(true)}>
        toggle
      </button>
      {shown && (
        <NumberInput
          aria-label="box"
          value={text}
          onChange={(e) => {
            order.push('box')
            setText(e.target.value)
          }}
        />
      )}
      <output>{text}</output>
    </>
  )
}

describe('useMarkCarry and an on-screen box', () => {
  for (const [steady, first] of [[false, 'box'], [true, 'form']] as const) {
    it(`agree when the ${first} hears the switch first`, async () => {
      const order: string[] = []
      render(<OrderForm steady={steady} order={order} />)
      await toggle()
      await userEvent.type(screen.getByRole('textbox', { name: 'box' }), '1.250')
      order.length = 0
      switchTo('comma')
      expect(order[0]).toBe(first)
      expect(order).toContain(first === 'box' ? 'form' : 'box')
      expect(held()).toBe('1,250')
      switchTo('period')
      expect(held()).toBe('1.250')
    })
  }
})

/** A useNumberText form whose box can be hidden. */
function NumberTextForm(): React.ReactElement {
  const box = useNumberText(null)
  const [shown, setShown] = useState(true)
  return (
    <>
      <button type="button" onClick={() => setShown((now) => !now)}>
        toggle
      </button>
      {shown && <NumberInput aria-label="box" value={box.text} onChange={(e) => box.setText(e.target.value)} />}
      <output>{box.text}</output>
    </>
  )
}

/** A box whose form parses every change and keeps the number, like a line item's cost. */
function ParsingForm(): React.ReactElement {
  const [text, setText] = useState('')
  const [value, setValue] = useState<number | undefined>()
  const [shown, setShown] = useState(true)
  return (
    <>
      <button type="button" onClick={() => setShown((now) => !now)}>
        toggle
      </button>
      {shown && (
        <NumberInput
          aria-label="box"
          parsedOnChange
          value={text}
          onChange={(e) => {
            setText(e.target.value)
            setValue(readTypedNumber(e.target.value))
          }}
        />
      )}
      <output>{text}</output>
      <span data-testid="value">{String(value)}</span>
    </>
  )
}

// #332 F-1: a box that was hidden and shown again has forgotten what was typed
// in it. Text the old mark read as grouping (its hint was up) is never what code
// writes, so it was typed, and on a switch it reads the new way: the box, the
// form's carry and useNumberText all decide it the same, whichever hears first.
describe('a box shown again over text the old mark read as grouping', () => {
  const typeHintedThenRemount = async (): Promise<void> => {
    await userEvent.type(screen.getByRole('textbox', { name: 'box' }), '1,250')
    await toggle()
    await toggle()
  }

  it('in a useMarkCarry form, reads the new way', async () => {
    const boxChanges: string[] = []
    render(<HidingForm onBoxChange={(text) => boxChanges.push(text)} />)
    await typeHintedThenRemount()
    boxChanges.length = 0
    switchTo('comma')
    expect(held()).toBe('1,250')
    // The box keeps the text too, rather than swapping it to 1.250 for the carry to swap back.
    expect(boxChanges).toEqual([])
  })

  it('in a useNumberText form, reads the new way', async () => {
    render(<NumberTextForm />)
    await typeHintedThenRemount()
    switchTo('comma')
    expect(held()).toBe('1,250')
  })

  it('in a form that parses every change, the number reads the new way too', async () => {
    render(<ParsingForm />)
    await typeHintedThenRemount()
    expect(screen.getByTestId('value')).toHaveTextContent('1250')
    switchTo('comma')
    expect(held()).toBe('1,250')
    expect(screen.getByTestId('value')).toHaveTextContent('1.25')
  })
})

// #332 review R2-H1: useState for a box's text, carried. For boxes a refresh can hide.
describe('useCarriedText and useCarriedOdometer', () => {
  it('useCarriedText moves its text on a switch, both ways', () => {
    const { result } = renderHook(() => useCarriedText('1.250'))
    switchTo('comma')
    expect(result.current[0]).toBe('1,250')
    act(() => result.current[1]('12,5'))
    switchTo('period')
    expect(result.current[0]).toBe('12.5')
  })

  it('useCarriedText takes a lazy seed', () => {
    const { result } = renderHook(() => useCarriedText(() => '7.5'))
    switchTo('comma')
    expect(result.current[0]).toBe('7,5')
  })

  it('useCarriedOdometer moves the typed text and keeps the origin it was seeded from', () => {
    const origin = { canonical: 1.25, display: '1.250' }
    const { result } = renderHook(() => useCarriedOdometer({ typed: '1.250', origin }))
    switchTo('comma')
    expect(result.current[0].typed).toBe('1,250')
    expect(result.current[0].origin).toBe(origin)
  })

  it('movedTexts moves every text in an object and leaves gaps alone', () => {
    const move = (text: string): string => `<${text}>`
    expect(movedTexts({ a: '1', b: undefined, c: '' } as { a: string; b?: string; c: string }, move)).toEqual({
      a: '<1>',
      b: undefined,
      c: '<>',
    })
  })
})
