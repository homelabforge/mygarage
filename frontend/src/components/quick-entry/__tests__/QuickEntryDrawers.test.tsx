/**
 * Quick Entry's tire check and brake log load the vehicle's tires or brakes,
 * then open the vehicle page's own drawer on them. A load that fails says so
 * and closes; a slow one shows a loading box that can be closed, since an
 * offline load just sits paused.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { fireEvent, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import type { ComponentType } from 'react'
import { toast } from 'sonner'
import { FOUR_LAYOUT, brakeCorner, brakeOverview } from '../../../__tests__/factories'

const h = vi.hoisted(() => ({
  query: {} as Record<string, unknown>,
  asked: [] as string[],
}))

vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
vi.mock('../../../hooks/queries/useTires', () => ({
  useTires: (vin: string) => {
    h.asked.push(vin)
    return h.query
  },
}))
vi.mock('../../../hooks/queries/useBrakes', () => ({
  useBrakes: (vin: string) => {
    h.asked.push(vin)
    return h.query
  },
}))
// The drawers are their own suites; here only what they were handed matters.
vi.mock('../../tires/TireCheckDrawer', () => ({
  default: ({ vin, data, open, onClose }: { vin: string; data: { tires: unknown[] }; open: boolean; onClose: () => void }) => (
    <div>
      <span>{`drawer:${vin}:${data.tires.length}:${String(open)}`}</span>
      <button onClick={onClose}>close-drawer</button>
    </div>
  ),
}))
vi.mock('../../brakes/LogBrakeMeasurementsDrawer', () => ({
  default: ({ vin, overview, open, onClose }: { vin: string; overview: { corners: unknown[] }; open: boolean; onClose: () => void }) => (
    <div>
      <span>{`drawer:${vin}:${overview.corners.length}:${String(open)}`}</span>
      <button onClick={onClose}>close-drawer</button>
    </div>
  ),
}))

import QuickTireCheck from '../QuickTireCheck'
import QuickBrakeLog from '../QuickBrakeLog'
import StatusAnnouncer from '../../StatusAnnouncer'
import { announcer } from '../../../__tests__/statusAnnouncer'

const VIN = 'VIN00000000000001'

interface Case {
  name: string
  Component: ComponentType<{ vin: string; onClose: () => void }>
  /** Two of whatever the drawer counts. */
  loaded: object
  title: string
  action: string
}

const CASES: Case[] = [
  {
    name: 'tire check',
    Component: QuickTireCheck,
    loaded: { tires: [{ id: 1 }, { id: 2 }], total: 2, ...FOUR_LAYOUT },
    title: 'tireCheck.title',
    action: 'tireList.loadAction',
  },
  {
    name: 'brake log',
    Component: QuickBrakeLog,
    loaded: brakeOverview({ corners: [brakeCorner('FL'), brakeCorner('FR')] }),
    title: 'brakes.logTitle',
    action: 'brakes.loadAction',
  },
]

const loading = { data: undefined, error: null, isError: false, isFetching: true }

beforeEach(() => {
  h.query = loading
  h.asked = []
  vi.mocked(toast.error).mockClear()
})

describe.each(CASES)('Quick Entry $name', ({ Component, loaded, title, action }) => {
  const mount = () => {
    const onClose = vi.fn()
    render(
      <>
        <Component vin={VIN} onClose={onClose} />
        <StatusAnnouncer />
      </>,
    )
    return onClose
  }

  it('shows a loading box while it loads', () => {
    const onClose = mount()

    const dialog = screen.getByRole('dialog', { name: title })
    expect(within(dialog).getByText('common:loading')).toBeInTheDocument()
    expect(screen.queryByText(/^drawer:/)).not.toBeInTheDocument()
    expect(onClose).not.toHaveBeenCalled()
  })

  it('says it is loading through the status region, and nothing once the drawer opens', () => {
    const onClose = vi.fn()
    const tree = () => (
      <>
        <Component vin={VIN} onClose={onClose} />
        <StatusAnnouncer />
      </>
    )
    const { rerender } = render(tree())
    const region = announcer()
    expect(region.textContent).toBe('common:loading')
    // The box opens already loading, so it isn't a status region itself.
    expect(within(screen.getByRole('dialog', { name: title })).queryByRole('status')).not.toBeInTheDocument()

    h.query = { data: loaded, error: null, isError: false, isFetching: false }
    rerender(tree())
    expect(screen.getByText(`drawer:${VIN}:2:true`)).toBeInTheDocument()
    expect(announcer()).toBe(region)
    expect(region).toBeEmptyDOMElement()
  })

  it('describes the loading box with its loading line, for screen readers that keep to the dialog', () => {
    // Safari + VoiceOver can stick to an aria-modal dialog and skip the app-wide
    // region, but a dialog's description is read on the way in.
    mount()
    expect(screen.getByRole('dialog', { name: title })).toHaveAccessibleDescription('common:loading')
  })

  it('lets a slow load be closed', async () => {
    const onClose = mount()

    await userEvent.click(screen.getByRole('button', { name: 'common:close' }))

    expect(onClose).toHaveBeenCalledTimes(1)
  })

  it("opens the drawer on the vehicle's data once loaded", () => {
    h.query = { data: loaded, error: null, isError: false, isFetching: false }
    const onClose = mount()

    expect(h.asked.every((vin) => vin === VIN)).toBe(true)
    expect(h.asked.length).toBeGreaterThan(0)
    expect(screen.getByText(`drawer:${VIN}:2:true`)).toBeInTheDocument()
    expect(screen.queryByText('common:loading')).not.toBeInTheDocument()
    expect(announcer()).toBeEmptyDOMElement()

    // Closing the drawer closes the entry.
    fireEvent.click(screen.getByText('close-drawer'))
    expect(onClose).toHaveBeenCalledTimes(1)
  })

  it('says why and closes when the load fails', () => {
    h.query = { data: undefined, error: new Error('boom'), isError: true, isFetching: false }
    const onClose = mount()

    expect(toast.error).toHaveBeenCalledTimes(1)
    expect(vi.mocked(toast.error).mock.calls[0][0]).toContain(action)
    expect(onClose).toHaveBeenCalledTimes(1)
    // Nothing left behind to wait on.
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })

  it('says so once when the parent re-renders with a fresh close', () => {
    // Quick Entry hands down an inline arrow, so every render brings a new one.
    h.query = { data: undefined, error: new Error('boom'), isError: true, isFetching: false }
    const first = vi.fn()
    const { rerender } = render(<Component vin={VIN} onClose={first} />)
    const second = vi.fn()
    rerender(<Component vin={VIN} onClose={second} />)

    expect(toast.error).toHaveBeenCalledTimes(1)
    expect(first).toHaveBeenCalledTimes(1)
    expect(second).not.toHaveBeenCalled()
  })

  it('waits on a retry of an earlier failure instead of closing', () => {
    // Reopened after a failure: the cached error is still there while it refetches.
    h.query = { data: undefined, error: new Error('boom'), isError: true, isFetching: true }
    const onClose = mount()

    expect(within(screen.getByRole('dialog', { name: title })).getByText('common:loading')).toBeInTheDocument()
    expect(announcer().textContent).toBe('common:loading')
    expect(toast.error).not.toHaveBeenCalled()
    expect(onClose).not.toHaveBeenCalled()
  })

  it('keeps an open drawer when a background refetch fails', () => {
    h.query = { data: loaded, error: new Error('boom'), isError: true, isFetching: false }
    const onClose = mount()

    expect(screen.getByText(`drawer:${VIN}:2:true`)).toBeInTheDocument()
    expect(toast.error).not.toHaveBeenCalled()
    expect(onClose).not.toHaveBeenCalled()
  })
})
