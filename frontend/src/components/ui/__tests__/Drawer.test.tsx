import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { useEffect, useState, type ReactElement } from 'react'
import { render, screen, fireEvent, act, waitFor } from '../../../__tests__/test-utils'
import Drawer from '../Drawer'
import type { IconType } from '../types'

describe('Drawer', () => {
  it('renders nothing when closed', () => {
    render(<Drawer open={false} onClose={() => {}} title="Add Fuel">body</Drawer>)
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })

  it('renders a labelled dialog when open', () => {
    render(<Drawer open onClose={() => {}} title="Add Fuel">body</Drawer>)
    expect(screen.getByRole('dialog', { name: 'Add Fuel' })).toBeInTheDocument()
  })

  it('is modal', () => {
    render(<Drawer open onClose={() => {}} title="Add Fuel">body</Drawer>)
    expect(screen.getByRole('dialog')).toHaveAttribute('aria-modal', 'true')
  })

  it('closes on Escape', () => {
    const onClose = vi.fn()
    render(<Drawer open onClose={onClose} title="Add Fuel">body</Drawer>)
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(onClose).toHaveBeenCalledOnce()
  })

  it('closes on the X button', () => {
    const onClose = vi.fn()
    render(<Drawer open onClose={onClose} title="Add Fuel">body</Drawer>)
    fireEvent.click(screen.getByRole('button', { name: 'Close' }))
    expect(onClose).toHaveBeenCalledOnce()
  })

  it('closes on backdrop click', () => {
    const onClose = vi.fn()
    render(<Drawer open onClose={onClose} title="Add Fuel">body</Drawer>)
    fireEvent.click(screen.getByTestId('drawer-backdrop'))
    expect(onClose).toHaveBeenCalledOnce()
  })

  it('renders a footer when given one', () => {
    render(
      <Drawer open onClose={() => {}} title="Add Fuel" footer={<button>Save</button>}>
        body
      </Drawer>,
    )
    expect(screen.getByRole('button', { name: 'Save' })).toBeInTheDocument()
  })

  it('carries a stable test id', () => {
    render(<Drawer open onClose={() => {}} title="Add Fuel">body</Drawer>)
    expect(screen.getByTestId('drawer')).toBeInTheDocument()
  })

  it('moves focus into the panel on open', () => {
    render(<Drawer open onClose={() => {}} title="Add Fuel"><input aria-label="Litres" /></Drawer>)
    expect(screen.getByRole('dialog')).toContainElement(document.activeElement as HTMLElement)
  })

  it('focuses the first body field on open, not the Close button', () => {
    // The header (with the Close button) always renders before the body
    // slot, so a document-order query over the whole panel is structurally
    // guaranteed to hit Close first. The test above can't catch this — it
    // only asserts focus lands *somewhere* inside the dialog, and Close is
    // inside the dialog too. This one names the actual target.
    render(<Drawer open onClose={() => {}} title="Add Fuel"><input aria-label="Litres" /></Drawer>)
    expect(document.activeElement).toBe(screen.getByRole('textbox', { name: 'Litres' }))
    expect(document.activeElement).not.toBe(screen.getByRole('button', { name: 'Close' }))
  })

  it('falls back to focusing the panel when the body has no focusable control', () => {
    // No input/button/link in the body slot at all (footer is absent too),
    // so the initial-focus query scoped to the body finds nothing. Focus
    // must land on the panel itself, never escape to <body>, and must not
    // fall through to the Close button either.
    render(<Drawer open onClose={() => {}} title="Add Fuel">body</Drawer>)
    expect(document.activeElement).toBe(screen.getByTestId('drawer'))
  })

  it('does not steal focus when the parent re-renders with a new onClose', () => {
    // Every consumer passes an inline arrow, so onClose has a new identity on
    // every parent render. If the focus effect depends on it, its cleanup and
    // body re-run per keystroke and focus jumps to the Close button in all 15
    // controlled record forms. Hold it in a ref and depend on [open] only.
    const { rerender } = render(
      <Drawer open onClose={() => {}} title="Add Fuel">
        <input aria-label="Litres" />
      </Drawer>,
    )
    const litres = screen.getByRole('textbox', { name: 'Litres' })
    litres.focus()
    expect(document.activeElement).toBe(litres)

    rerender(
      <Drawer open onClose={() => {}} title="Add Fuel">
        <input aria-label="Litres" />
      </Drawer>,
    )
    expect(document.activeElement).toBe(litres)
    expect(document.activeElement).not.toBe(screen.getByRole('button', { name: 'Close' }))
  })

  it('locks body scroll while open and restores it on close', () => {
    const { rerender } = render(
      <Drawer open onClose={() => {}} title="Add Fuel">body</Drawer>,
    )
    expect(document.body.style.overflow).toBe('hidden')

    rerender(<Drawer open={false} onClose={() => {}} title="Add Fuel">body</Drawer>)
    expect(document.body.style.overflow).not.toBe('hidden')
  })

  it('marks the header icon aria-hidden itself, not just relying on the icon default', () => {
    // Not in the brief's own test list. lucide-react icons default to
    // aria-hidden="true" whenever no other a11y prop is present, so a test
    // using a lucide icon here would pass whether or not Drawer sets the
    // attribute itself (see the standing instructions' lucide aria-hidden
    // trap — it already shipped into Badge, Chip and EmptyState this way).
    // BareIcon has no such default, so this only passes if Drawer's own JSX
    // sets aria-hidden="true".
    const BareIcon: IconType = (props) => <svg data-testid="bare-icon" {...props} />
    render(<Drawer open onClose={() => {}} title="Add Fuel" icon={BareIcon}>body</Drawer>)
    expect(screen.getByTestId('bare-icon')).toHaveAttribute('aria-hidden', 'true')
  })

  it('traps Tab focus, wrapping from the last focusable element to the first', () => {
    // Not in the brief's own test list either, but "focus trap" is the
    // explicit point of this primitive (FormModalWrapper never had one) and
    // none of the brief's 11 tests exercise the Tab-wrapping code path at
    // all — without this, that whole branch could be deleted and every
    // required test would still pass.
    render(
      <Drawer open onClose={() => {}} title="Add Fuel" footer={<button>Save</button>}>
        <input aria-label="Litres" />
      </Drawer>,
    )
    const closeButton = screen.getByRole('button', { name: 'Close' })
    const saveButton = screen.getByRole('button', { name: 'Save' })
    saveButton.focus()
    expect(document.activeElement).toBe(saveButton)
    fireEvent.keyDown(document, { key: 'Tab' })
    expect(document.activeElement).toBe(closeButton)
  })

  it('traps Shift+Tab focus, wrapping from the first focusable element to the last', () => {
    render(
      <Drawer open onClose={() => {}} title="Add Fuel" footer={<button>Save</button>}>
        <input aria-label="Litres" />
      </Drawer>,
    )
    const closeButton = screen.getByRole('button', { name: 'Close' })
    const saveButton = screen.getByRole('button', { name: 'Save' })
    closeButton.focus()
    expect(document.activeElement).toBe(closeButton)
    fireEvent.keyDown(document, { key: 'Tab', shiftKey: true })
    expect(document.activeElement).toBe(saveButton)
  })

  it('Shift+Tab and Tab from the panel itself stay inside', () => {
    // Calendar notes has nothing to focus in its body, so focus parks on the
    // panel. Shift+Tab from there used to fall straight out of the drawer.
    render(
      <Drawer open onClose={() => {}} title="Notes" footer={<button>Done</button>}>
        <p>Just text.</p>
      </Drawer>,
    )
    const panel = screen.getByTestId('drawer')
    expect(document.activeElement).toBe(panel)
    expect(fireEvent.keyDown(panel, { key: 'Tab', shiftKey: true })).toBe(false)
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Done' }))
    panel.focus()
    expect(fireEvent.keyDown(panel, { key: 'Tab' })).toBe(false)
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Close' }))
  })

  it('wraps at the last control that is actually there, not a hidden file input', () => {
    // An upload with no file picked yet: the display:none input comes last.
    render(
      <Drawer open onClose={() => {}} title="Upload">
        <button>Choose file</button>
        <input type="file" aria-label="File" style={{ display: 'none' }} />
      </Drawer>,
    )
    const close = screen.getByRole('button', { name: 'Close' })
    const choose = screen.getByRole('button', { name: 'Choose file' })
    close.focus()
    fireEvent.keyDown(close, { key: 'Tab', shiftKey: true })
    expect(document.activeElement).toBe(choose)
    fireEvent.keyDown(choose, { key: 'Tab' })
    expect(document.activeElement).toBe(close)
  })

  it('stays mounted through the closing transition, then unmounts once it ends', () => {
    // The component used to return null in the same render that flipped
    // `open` false, so React tore down the DOM synchronously and the exit
    // slide/fade never had a chance to play. It must now stay mounted until
    // the panel's own transitionend fires.
    const { rerender } = render(<Drawer open onClose={() => {}} title="Add Fuel">body</Drawer>)
    const panel = screen.getByTestId('drawer')

    rerender(<Drawer open={false} onClose={() => {}} title="Add Fuel">body</Drawer>)
    expect(screen.getByTestId('drawer')).toBeInTheDocument()

    fireEvent.transitionEnd(panel)
    expect(screen.queryByTestId('drawer')).not.toBeInTheDocument()
  })

  it('ignores a transitionend bubbling up from a descendant, and still unmounts on the panel\'s own', () => {
    // A hover/focus transition finishing on the Close button (or any other
    // interactive child) bubbles transitionend up through the panel. That
    // must not be mistaken for the panel's own exit transition ending.
    const { rerender } = render(<Drawer open onClose={() => {}} title="Add Fuel">body</Drawer>)
    const panel = screen.getByTestId('drawer')
    const closeButton = screen.getByRole('button', { name: 'Close' })

    rerender(<Drawer open={false} onClose={() => {}} title="Add Fuel">body</Drawer>)
    fireEvent.transitionEnd(closeButton)
    expect(screen.getByTestId('drawer')).toBeInTheDocument()

    fireEvent.transitionEnd(panel)
    expect(screen.queryByTestId('drawer')).not.toBeInTheDocument()
  })

  it('unmounts immediately under prefers-reduced-motion, without waiting on a transition', () => {
    // motion-reduce:transition-none means transition-property is `none` for
    // these users, so transitionend never fires. Waiting on it anyway would
    // strand the drawer mounted — full-screen invisible backdrop and all —
    // for someone who explicitly asked for no motion.
    // vi.spyOn(...).mockRestore() is unreliable here: window.matchMedia is
    // already a vi.fn() (see setup.ts), and restoring a spy over an
    // already-mocked function can leave it as undefined instead of putting
    // the original mock back — which then breaks every later test in this
    // file that reads window.matchMedia. Save and reassign the reference
    // directly instead.
    const originalMatchMedia = window.matchMedia
    window.matchMedia = vi.fn().mockImplementation((query: string) => ({
      matches: query.includes('prefers-reduced-motion'),
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      dispatchEvent: vi.fn(),
    }))
    try {
      const { rerender } = render(<Drawer open onClose={() => {}} title="Add Fuel">body</Drawer>)
      rerender(<Drawer open={false} onClose={() => {}} title="Add Fuel">body</Drawer>)
      expect(screen.queryByTestId('drawer')).not.toBeInTheDocument()
    } finally {
      window.matchMedia = originalMatchMedia
    }
  })

  it('falls back to unmounting on a timeout if transitionend never fires', () => {
    // Belt-and-braces path: a mismatched property, a duration that reads as
    // 0, or any other reason transitionend fails to fire must not leave the
    // drawer's invisible, full-screen backdrop blocking the page forever.
    vi.useFakeTimers()
    try {
      const { rerender } = render(<Drawer open onClose={() => {}} title="Add Fuel">body</Drawer>)
      rerender(<Drawer open={false} onClose={() => {}} title="Add Fuel">body</Drawer>)
      expect(screen.getByTestId('drawer')).toBeInTheDocument()

      act(() => {
        vi.runOnlyPendingTimers()
      })
      expect(screen.queryByTestId('drawer')).not.toBeInTheDocument()
    } finally {
      vi.useRealTimers()
    }
  })

  it('cancels a pending close and stays open if reopened mid-transition', () => {
    const { rerender } = render(<Drawer open onClose={() => {}} title="Add Fuel">body</Drawer>)
    rerender(<Drawer open={false} onClose={() => {}} title="Add Fuel">body</Drawer>)
    expect(screen.getByTestId('drawer')).toBeInTheDocument()

    rerender(<Drawer open onClose={() => {}} title="Add Fuel">body</Drawer>)
    const panel = screen.getByTestId('drawer')
    // A transitionend left over from the aborted close must not unmount a
    // drawer that has since reopened.
    fireEvent.transitionEnd(panel)
    expect(screen.getByTestId('drawer')).toBeInTheDocument()
  })
})

// Stands in for a drawer body that shows a spinner until its seed loads.
function LateField(): ReactElement {
  const [ready, setReady] = useState(false)
  useEffect(() => {
    const id = window.setTimeout(() => setReady(true), 20)
    return () => window.clearTimeout(id)
  }, [])
  return ready ? <input aria-label="Litres" /> : <p>Loading</p>
}

describe('Drawer: initial focus', () => {
  it('focuses the first body field when a drawer mounted closed is opened', () => {
    // Most shell drawers stay mounted with open={false}. The panel doesn't
    // exist yet on the render that flips open, so focus used to never get in.
    const { rerender } = render(
      <Drawer open={false} onClose={() => {}} title="Add Fuel">
        <input aria-label="Litres" />
      </Drawer>,
    )
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()

    rerender(
      <Drawer open onClose={() => {}} title="Add Fuel">
        <input aria-label="Litres" />
      </Drawer>,
    )
    expect(document.activeElement).toBe(screen.getByRole('textbox', { name: 'Litres' }))
  })

  it('focuses a body field that only renders after the seed loads', async () => {
    render(
      <Drawer open onClose={() => {}} title="Add Fuel">
        <LateField />
      </Drawer>,
    )
    expect(screen.queryByRole('textbox', { name: 'Litres' })).not.toBeInTheDocument()
    expect(document.activeElement).toBe(screen.getByTestId('drawer'))

    await waitFor(() =>
      expect(document.activeElement).toBe(screen.getByRole('textbox', { name: 'Litres' })),
    )
  })

  it('focuses a field that was disabled while the seed loaded', async () => {
    function DisabledUntilSeeded(): ReactElement {
      const [ready, setReady] = useState(false)
      useEffect(() => {
        const id = window.setTimeout(() => setReady(true), 20)
        return () => window.clearTimeout(id)
      }, [])
      return <input aria-label="Litres" disabled={!ready} />
    }
    render(
      <Drawer open onClose={() => {}} title="Add Fuel">
        <DisabledUntilSeeded />
      </Drawer>,
    )
    expect(document.activeElement).toBe(screen.getByTestId('drawer'))

    await waitFor(() =>
      expect(document.activeElement).toBe(screen.getByRole('textbox', { name: 'Litres' })),
    )
  })

  it('leaves focus alone when the user moved it before the seed loaded', async () => {
    // Guard: can't go red on main (main never moves focus late at all).
    // Drop the activeElement check in the observer and this fails.
    render(
      <Drawer open onClose={() => {}} title="Add Fuel">
        <LateField />
      </Drawer>,
    )
    const closeButton = screen.getByRole('button', { name: 'Close' })
    closeButton.focus()

    await screen.findByRole('textbox', { name: 'Litres' })
    await act(async () => {})
    expect(document.activeElement).toBe(closeButton)
  })

  it('only steps in once, then leaves later fields alone', async () => {
    // Guard: can't go red on main either. Remove the observer's disconnect
    // and the second late field yanks focus off the panel.
    const { rerender } = render(
      <Drawer open onClose={() => {}} title="Add Fuel">
        <LateField />
        {null}
      </Drawer>,
    )
    await waitFor(() =>
      expect(document.activeElement).toBe(screen.getByRole('textbox', { name: 'Litres' })),
    )
    const panel = screen.getByTestId('drawer')
    panel.focus()

    // A second field turns up later (rerender, not a timer, so it can't race
    // the waitFor above).
    rerender(
      <Drawer open onClose={() => {}} title="Add Fuel">
        <LateField />
        <input aria-label="Odometer" />
      </Drawer>,
    )
    await act(async () => {})
    expect(screen.getByRole('textbox', { name: 'Odometer' })).toBeInTheDocument()
    expect(document.activeElement).toBe(panel)
  })
})

describe('Drawer: initial focus on a touch screen', () => {
  // #332: on iOS, focusing a date field opens its picker, and doing that while
  // the panel is still sliding in anchors the picker off the side of the screen.
  const realMatchMedia = window.matchMedia
  beforeEach(() => {
    window.matchMedia = ((query: string) => ({
      matches: query === '(pointer: coarse)',
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      dispatchEvent: vi.fn(),
    })) as unknown as typeof window.matchMedia
  })
  afterEach(() => {
    window.matchMedia = realMatchMedia
  })

  it('parks focus on the panel instead of a leading date field', () => {
    render(
      <Drawer open onClose={() => {}} title="Add Fuel">
        <input type="date" aria-label="Date" />
        <input aria-label="Litres" />
      </Drawer>,
    )
    expect(document.activeElement).toBe(screen.getByTestId('drawer'))
    expect(document.activeElement).not.toBe(screen.getByLabelText('Date'))
  })

  it('does not step in when a field shows up after the seed loads', async () => {
    render(
      <Drawer open onClose={() => {}} title="Add Fuel">
        <LateField />
      </Drawer>,
    )
    expect(document.activeElement).toBe(screen.getByTestId('drawer'))

    await screen.findByRole('textbox', { name: 'Litres' })
    await act(async () => {})
    expect(document.activeElement).toBe(screen.getByTestId('drawer'))
  })
})

describe('Drawer: initial focus prefers a form field', () => {
  // TorqueSourceModal lists its sources, each with a Revoke button, above the
  // label box, so the first focusable was a destructive button.
  function RevokeThenLabel(): ReactElement {
    return (
      <>
        <button type="button">Revoke Pixel</button>
        <input aria-label="Label" />
      </>
    )
  }

  function LateRevokeThenLabel(): ReactElement {
    const [ready, setReady] = useState(false)
    useEffect(() => {
      const id = window.setTimeout(() => setReady(true), 20)
      return () => window.clearTimeout(id)
    }, [])
    return ready ? <RevokeThenLabel /> : <p>Loading</p>
  }

  it('focuses the field, not a button that comes before it', () => {
    render(
      <Drawer open onClose={() => {}} title="Torque sources">
        <RevokeThenLabel />
      </Drawer>,
    )
    expect(document.activeElement).toBe(screen.getByRole('textbox', { name: 'Label' }))
  })

  it('focuses the field when the body loads late', async () => {
    render(
      <Drawer open onClose={() => {}} title="Torque sources">
        <LateRevokeThenLabel />
      </Drawer>,
    )
    expect(document.activeElement).toBe(screen.getByTestId('drawer'))
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole('textbox', { name: 'Label' })))
  })

  it('skips a read-only box for a field the user can type in', () => {
    render(
      <Drawer open onClose={() => {}} title="Token">
        <input aria-label="Token" readOnly value="tok" />
        <input aria-label="Label" />
      </Drawer>,
    )
    expect(document.activeElement).toBe(screen.getByRole('textbox', { name: 'Label' }))
  })

  it('skips a hidden file input for the button after it', () => {
    // WindowStickerUpload's first upload: the file input is display:none ahead of
    // "Select file", so focus went nowhere and stayed on the panel.
    render(
      <Drawer open onClose={() => {}} title="Window sticker">
        <input type="file" aria-label="Sticker file" style={{ display: 'none' }} />
        <button type="button">Select file</button>
      </Drawer>,
    )
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Select file' }))
  })

  it('moves on when a field refuses focus', () => {
    // Backs up the rendered check for anything else a browser won't focus.
    // jsdom focuses everything, so the first box's focus() is made a no-op here.
    render(
      <Drawer open onClose={() => {}} title="Add Fuel">
        <input
          aria-label="Refuses"
          ref={(el) => {
            if (el) el.focus = () => {}
          }}
        />
        <input aria-label="Litres" />
      </Drawer>,
    )
    expect(document.activeElement).toBe(screen.getByRole('textbox', { name: 'Litres' }))
  })

  it('waits for a field when the only one there is hidden', async () => {
    // It took the hidden input as found and never watched for the real field.
    function HiddenThenLate(): ReactElement {
      const [ready, setReady] = useState(false)
      useEffect(() => {
        const id = window.setTimeout(() => setReady(true), 20)
        return () => window.clearTimeout(id)
      }, [])
      return (
        <>
          <div hidden>
            <input aria-label="Hidden" />
          </div>
          {ready ? <input aria-label="Litres" /> : null}
        </>
      )
    }
    render(
      <Drawer open onClose={() => {}} title="Add Fuel">
        <HiddenThenLate />
      </Drawer>,
    )
    expect(document.activeElement).toBe(screen.getByTestId('drawer'))
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole('textbox', { name: 'Litres' })))
  })

  it('still lands on a button when the body has no field', () => {
    // Guard: passes on main too. Drop the first-focusable fallback and focus stays on the panel.
    render(
      <Drawer open onClose={() => {}} title="More">
        <button type="button">Contacts</button>
      </Drawer>,
    )
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Contacts' }))
  })
})

describe('Drawer — background inertness', () => {
  function withRoot(): HTMLElement {
    let root = document.getElementById('root')
    if (!root) {
      root = document.createElement('div')
      root.id = 'root'
      document.body.appendChild(root)
    }
    root.removeAttribute('inert')
    root.removeAttribute('aria-hidden')
    return root
  }

  it('marks #root inert + aria-hidden while open and clears both on close', () => {
    const root = withRoot()
    const { rerender } = render(<Drawer open onClose={() => {}} title="A">body</Drawer>)
    expect(root).toHaveAttribute('inert')
    expect(root).toHaveAttribute('aria-hidden', 'true')
    rerender(<Drawer open={false} onClose={() => {}} title="A">body</Drawer>)
    expect(root).not.toHaveAttribute('inert')
    expect(root).not.toHaveAttribute('aria-hidden')
  })

  it('clears inertness only when the LAST of two stacked drawers closes', () => {
    const root = withRoot()
    const { rerender } = render(
      <>
        <Drawer open onClose={() => {}} title="A">a</Drawer>
        <Drawer open onClose={() => {}} title="B">b</Drawer>
      </>
    )
    expect(root).toHaveAttribute('inert')
    rerender(
      <>
        <Drawer open onClose={() => {}} title="A">a</Drawer>
        <Drawer open={false} onClose={() => {}} title="B">b</Drawer>
      </>
    )
    expect(root).toHaveAttribute('inert') // one still open
    rerender(
      <>
        <Drawer open={false} onClose={() => {}} title="A">a</Drawer>
        <Drawer open={false} onClose={() => {}} title="B">b</Drawer>
      </>
    )
    expect(root).not.toHaveAttribute('inert')
  })
})

describe('Drawer — nested overlay', () => {
  it('renders a nested drawer at the +10 panel token', () => {
    render(<Drawer open nested onClose={() => {}} title="Child">c</Drawer>)
    expect(screen.getByRole('dialog', { name: 'Child' })).toHaveClass('z-drawer-nested')
  })

  it('a nested Escape closes only the nested drawer, not an open ancestor', () => {
    const parentClose = vi.fn()
    const childClose = vi.fn()
    render(
      <>
        <Drawer open onClose={parentClose} title="Parent">p</Drawer>
        <Drawer open nested onClose={childClose} title="Child">c</Drawer>
      </>
    )
    // Dispatch from inside the child, like a real keypress on a focused field.
    // The modal stack routes Escape to the top layer by rank, and nested wins.
    fireEvent.keyDown(screen.getByRole('dialog', { name: 'Child' }), { key: 'Escape' })
    expect(childClose).toHaveBeenCalledOnce()
    expect(parentClose).not.toHaveBeenCalled()
  })
})

describe('Drawer: on the way out', () => {
  it('goes inert the moment it starts closing, and its backdrop eats a stray second click', () => {
    const onChildClose = vi.fn()
    const ui = (childOpen: boolean): ReactElement => (
      <Drawer open onClose={() => {}} title="Family">
        <button>Add user</button>
        <Drawer
          open={childOpen}
          nested
          onClose={onChildClose}
          title="Add user"
          footer={<button type="submit" form="add-user-form">Create</button>}
        >
          <form id="add-user-form">
            <input aria-label="Username" />
          </form>
        </Drawer>
      </Drawer>
    )
    const { rerender } = render(ui(false))
    const trigger = screen.getByRole('button', { name: 'Add user' })
    trigger.focus()
    rerender(ui(true))
    const child = screen.getByRole('dialog', { name: 'Add user' })
    const childBackdrop = screen.getAllByTestId('drawer-backdrop').find((el) => el.classList.contains('z-drawer-nested-backdrop'))!
    const username = screen.getByRole('textbox', { name: 'Username' })
    fireEvent.change(username, { target: { value: 'half-typed' } })
    expect(document.activeElement).toBe(username)
    expect(child).not.toHaveAttribute('inert')

    // Cancel. The child is still mounted and sliding out.
    rerender(ui(false))
    expect(child.isConnected).toBe(true)
    expect(child).toHaveAttribute('inert')
    expect(child).toHaveClass('pointer-events-none')
    // The backdrop has nothing to protect, so it stays hit-testable and soaks
    // up the second click of a double-click instead of letting it through to
    // whatever's underneath. That click is a no-op, not a second close.
    expect(childBackdrop).not.toHaveAttribute('inert')
    expect(childBackdrop).not.toHaveClass('pointer-events-none')
    fireEvent.click(childBackdrop)
    expect(onChildClose).not.toHaveBeenCalled()
    expect(screen.getByRole('button', { name: 'Create' }).closest('[inert]')).toBe(child)
    // Focus went back to the trigger in the live parent, not left in the dying form.
    expect(document.activeElement).toBe(trigger)
    expect(trigger.closest('[inert]')).toBeNull()

    fireEvent.transitionEnd(child)
    expect(child.isConnected).toBe(false)
  })

  it('drops the inert again if it reopens mid-exit', () => {
    const { rerender } = render(<Drawer open onClose={() => {}} title="Add Fuel"><input aria-label="Litres" /></Drawer>)
    const panel = screen.getByTestId('drawer')
    rerender(<Drawer open={false} onClose={() => {}} title="Add Fuel"><input aria-label="Litres" /></Drawer>)
    expect(panel).toHaveAttribute('inert')
    rerender(<Drawer open onClose={() => {}} title="Add Fuel"><input aria-label="Litres" /></Drawer>)
    expect(panel).not.toHaveAttribute('inert')
    expect(panel).not.toHaveClass('pointer-events-none')
    expect(screen.getByTestId('drawer-backdrop')).not.toHaveAttribute('inert')
  })
})
