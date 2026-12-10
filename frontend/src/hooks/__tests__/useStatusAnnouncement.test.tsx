import { describe, it, expect } from 'vitest'
import { render } from '@testing-library/react'
import StatusAnnouncer from '../../components/StatusAnnouncer'
import { useStatusAnnouncement } from '../useStatusAnnouncement'
import { announcer } from '../../__tests__/statusAnnouncer'

function Caller({ message }: { message: string | null }): null {
  useStatusAnnouncement(message)
  return null
}

describe('useStatusAnnouncement', () => {
  it("puts the caller's message in the announcer's region", () => {
    render(
      <>
        <StatusAnnouncer />
        <Caller message="Loading" />
      </>,
    )
    expect(announcer().textContent).toBe('Loading')
  })

  it('takes the message back when the caller unmounts', () => {
    const { rerender } = render(
      <>
        <StatusAnnouncer />
        <Caller message="Loading" />
      </>,
    )
    const region = announcer()
    rerender(
      <>
        <StatusAnnouncer />
      </>,
    )
    expect(announcer()).toBe(region)
    expect(region).toBeEmptyDOMElement()
  })

  it('swaps the message on a change and takes it back on null', () => {
    const { rerender } = render(
      <>
        <StatusAnnouncer />
        <Caller message="One" />
      </>,
    )
    rerender(
      <>
        <StatusAnnouncer />
        <Caller message="Two" />
      </>,
    )
    expect(announcer().textContent).toBe('Two')
    rerender(
      <>
        <StatusAnnouncer />
        <Caller message={null} />
      </>,
    )
    expect(announcer()).toBeEmptyDOMElement()
  })

  it('shows the newer of two callers, and the older again once the newer clears', () => {
    const { rerender } = render(
      <>
        <StatusAnnouncer />
        <Caller message="Older" />
      </>,
    )
    rerender(
      <>
        <StatusAnnouncer />
        <Caller message="Older" />
        <Caller message="Newer" />
      </>,
    )
    expect(announcer().textContent).toBe('Newer')

    rerender(
      <>
        <StatusAnnouncer />
        <Caller message="Older" />
        <Caller message={null} />
      </>,
    )
    expect(announcer().textContent).toBe('Older')

    // And an unmount works the same as a null.
    rerender(
      <>
        <StatusAnnouncer />
        <Caller message="Older" />
        <Caller message="Newer" />
      </>,
    )
    rerender(
      <>
        <StatusAnnouncer />
        <Caller message="Older" />
      </>,
    )
    expect(announcer().textContent).toBe('Older')
  })

  it('keeps the newer message up when the older caller clears', () => {
    const { rerender } = render(
      <>
        <StatusAnnouncer />
        <Caller message="Older" />
      </>,
    )
    rerender(
      <>
        <StatusAnnouncer />
        <Caller message="Older" />
        <Caller message="Newer" />
      </>,
    )
    rerender(
      <>
        <StatusAnnouncer />
        <Caller message={null} />
        <Caller message="Newer" />
      </>,
    )
    expect(announcer().textContent).toBe('Newer')
  })

  it('reaches an announcer rendered after it, as App renders it after the routes', () => {
    render(
      <>
        <Caller message="Loading" />
        <StatusAnnouncer />
      </>,
    )
    expect(announcer().textContent).toBe('Loading')
  })

  it('throws nothing with no announcer mounted, and leaves nothing behind', () => {
    const { rerender, unmount } = render(<Caller message="Loading" />)
    rerender(<Caller message="Still loading" />)
    expect(document.querySelector('[role="status"]')).toBeNull()
    unmount()

    render(<StatusAnnouncer />)
    expect(announcer()).toBeEmptyDOMElement()
  })
})
