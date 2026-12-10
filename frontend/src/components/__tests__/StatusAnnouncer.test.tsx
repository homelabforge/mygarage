import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import StatusAnnouncer from '../StatusAnnouncer'
import { useStatusAnnouncement } from '../../hooks/useStatusAnnouncement'

function Caller({ message }: { message: string | null }): null {
  useStatusAnnouncement(message)
  return null
}

describe('StatusAnnouncer', () => {
  it('is one polite status region, for screen readers only, empty with nothing to say', () => {
    render(<StatusAnnouncer />)
    const region = screen.getByRole('status')
    expect(region).toHaveAttribute('aria-live', 'polite')
    expect(region).toHaveClass('sr-only')
    expect(region).toBeEmptyDOMElement()
  })

  it('keeps the same region while its text comes and goes', () => {
    const { rerender } = render(<StatusAnnouncer />)
    const region = screen.getByRole('status')

    rerender(
      <>
        <StatusAnnouncer />
        <Caller message="Loading" />
      </>,
    )
    expect(screen.getByRole('status')).toBe(region)
    expect(region.textContent).toBe('Loading')

    rerender(<StatusAnnouncer />)
    expect(screen.getByRole('status')).toBe(region)
    expect(region).toBeEmptyDOMElement()
  })

  it('renders outside #root, so a dialog marking #root inert cannot silence it', () => {
    // Same setup as AppToaster.portal.test.tsx: index.html's #root is what the
    // modal stack marks inert while a drawer or dialog is open.
    const root = document.createElement('div')
    root.id = 'root'
    document.body.appendChild(root)

    render(
      <>
        <StatusAnnouncer />
        <Caller message="Loading" />
      </>,
      { container: root },
    )

    const region = screen.getByRole('status')
    expect(root.contains(region)).toBe(false)
    root.setAttribute('inert', '')
    expect(region.closest('[inert]')).toBeNull()
    expect(region.textContent).toBe('Loading')

    root.remove()
  })
})
