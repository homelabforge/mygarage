/**
 * useMarkCarry: a form that keeps a number box's text in its own state moves
 * that text to the new decimal mark on a switch, even while the box is hidden
 * (#332, F-4). Without it, typed `1.250` comes back after a switch to comma and
 * reads as 1250.
 */
import { describe, it, expect, afterEach, vi } from 'vitest'
import { useState } from 'react'
import { act, render, renderHook, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { setActiveDecimalSeparator, type DecimalSeparator } from '@/constants/i18n'
import NumberInput from '@/components/ui/NumberInput'
import { useMarkCarry } from '../useMarkCarry'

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
function HidingForm({ startHidden = false }: { startHidden?: boolean }): React.ReactElement {
  const [text, setText] = useHeldText('')
  const [shown, setShown] = useState(!startHidden)
  return (
    <>
      <button type="button" onClick={() => setShown((now) => !now)}>
        toggle
      </button>
      {shown && <NumberInput aria-label="box" value={text} onChange={(e) => setText(e.target.value)} />}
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

  it('leaves text that reads the same with either mark', () => {
    const { result } = renderHook(() => useHeldText('1.25'))
    switchTo('comma')
    expect(result.current[0]).toBe('1.25')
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

  it('agrees with an on-screen box, whichever hears the switch first', async () => {
    // On screen from the start: the box listens before the form.
    const first = render(<HidingForm />)
    await userEvent.type(screen.getByRole('textbox', { name: 'box' }), '1.250')
    switchTo('comma')
    expect(held()).toBe('1,250')
    first.unmount()
    switchTo(null)

    // Shown after the form: the form listens first.
    render(<HidingForm startHidden />)
    await toggle()
    await userEvent.type(screen.getByRole('textbox', { name: 'box' }), '1.250')
    switchTo('comma')
    expect(held()).toBe('1,250')
    switchTo('period')
    expect(held()).toBe('1.250')
  })
})
