/**
 * useOnUserEdit hands an edit to the handler from the latest render, even when the user
 * types in the moment between a render's commit and its passive effects.
 */
import { useEffect, useState } from 'react'
import { describe, it, expect } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import { fireEvent } from '@testing-library/dom'
import { useForm } from 'react-hook-form'
import { useOnUserEdit } from '../useOnUserEdit'

function Probe({ gate, seen }: { gate: Promise<void>; seen: string[] }): React.JSX.Element {
  const { register, subscribe } = useForm<{ amount: string }>({ defaultValues: { amount: '' } })
  const [loaded, setLoaded] = useState(false)
  useEffect(() => {
    void gate.then(() => setLoaded(true))
  }, [gate])
  useOnUserEdit(subscribe, ['amount'], () => {
    seen.push(loaded ? 'loaded' : 'stale')
  })
  return (
    <>
      {loaded && <span data-testid="loaded" />}
      <input aria-label="amount" {...register('amount')} />
    </>
  )
}

describe('useOnUserEdit', () => {
  it('a keystroke right after a commit reaches the handler from that commit', async () => {
    let release = (): void => {}
    const gate = new Promise<void>((resolve) => { release = resolve })
    const seen: string[] = []
    const { container } = render(<Probe gate={gate} seen={seen} />)
    const input = screen.getByLabelText('amount')

    // After a commit React yields to the browser to paint before it runs passive effects, so
    // this observer types in that gap: the moment the loaded render is in the DOM.
    const observer = new MutationObserver(() => {
      if (!container.querySelector('[data-testid="loaded"]') || seen.length) return
      fireEvent.change(input, { target: { value: '1' } })
    })
    observer.observe(container, { childList: true, subtree: true })
    try {
      release()
      await waitFor(() => expect(seen.length).toBe(1))
    } finally {
      observer.disconnect()
    }
    expect(seen).toEqual(['loaded'])
  })
})
