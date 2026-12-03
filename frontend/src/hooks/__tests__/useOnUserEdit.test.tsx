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

/** Holds the main thread, so React's scheduler yields before the commit's passive effects. */
function busy(ms: number): void {
  const end = performance.now() + ms
  while (performance.now() < end) {
    // spin
  }
}

function Probe({ gate, seen }: { gate: Promise<void>; seen: string[] }): React.JSX.Element {
  const { register, subscribe } = useForm<{ amount: string }>({ defaultValues: { amount: '' } })
  const [loaded, setLoaded] = useState(false)
  useEffect(() => {
    void gate.then(() => setLoaded(true))
  }, [gate])
  useOnUserEdit(subscribe, ['amount'], () => {
    seen.push(loaded ? 'loaded' : 'stale')
  })
  // A slow render, like a whole form, uses up the scheduler's slice.
  if (loaded) busy(20)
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

    // Type the moment the loaded render lands in the DOM, before anything else runs.
    const env = globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }
    const before = env.IS_REACT_ACT_ENVIRONMENT
    env.IS_REACT_ACT_ENVIRONMENT = false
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
      env.IS_REACT_ACT_ENVIRONMENT = before
    }
    expect(seen).toEqual(['loaded'])
  })
})
