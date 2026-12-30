import { describe, it, expect, vi, beforeEach } from 'vitest'
import type { ReactElement } from 'react'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { render, screen, waitFor } from '../../__tests__/test-utils'
import { fireEvent } from '@testing-library/react'
import type { Photo } from '../../types/photo'

const listPhotos = vi.fn()
const deletePhoto = vi.fn().mockResolvedValue(undefined)
const setMainPhoto = vi.fn().mockResolvedValue({})
const updatePhoto = vi.fn().mockResolvedValue(undefined)
vi.mock('../../services/vehicleService', () => ({
  default: { listPhotos: () => listPhotos(), deletePhoto: (...a: unknown[]) => deletePhoto(...a), setMainPhoto: (...a: unknown[]) => setMainPhoto(...a), updatePhoto: (...a: unknown[]) => updatePhoto(...a) },
}))
vi.mock('../../hooks/useOnlineStatus', () => ({ useOnlineStatus: () => true }))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
// Whose offline data the gallery rendered for, and whose it is now (#332).
// `current` is one function for the whole file, like the real context's.
const owner = vi.hoisted(() => {
  const o = { rendered: '1' as string | null, live: '1' as string | null, current: () => o.live }
  return o
})
vi.mock('../../contexts/AuthContext', () => ({
  useAuth: () => ({ offlineOwner: owner.rendered, currentOwner: owner.current }),
}))

import { act } from '@testing-library/react'
import { toast } from 'sonner'
import PhotoGallery from '../PhotoGallery'
import { answerConfirm } from '../../__tests__/confirmHelpers'

const photo: Photo = {
  id: 1, filename: 'front.jpg', path: '/p/front.jpg', thumbnail_url: null,
  size: 1024, is_main: false, caption: 'Front view', uploaded_at: '2026-01-01T00:00:00Z',
}
const mainPhoto: Photo = { ...photo, id: 2, filename: 'hero.jpg', is_main: true, caption: 'Hero shot' }

const onAddClick = vi.fn()
const PROPS = { vin: 'V1', onAddClick }

beforeEach(() => {
  vi.clearAllMocks()
  // Reset too: a test that queues answers mustn't hand its leftovers on.
  listPhotos.mockReset()
  listPhotos.mockResolvedValue({ photos: [photo], total: 1 })
  localStorage.clear()
  localStorage.setItem('offline-data-owner', '1')
  owner.rendered = '1'
  owner.live = '1'
})

/** Run `body` with the browser offline. */
async function offline(body: () => Promise<void>): Promise<void> {
  const before = navigator.onLine
  Object.defineProperty(navigator, 'onLine', { value: false, configurable: true })
  try {
    await body()
  } finally {
    Object.defineProperty(navigator, 'onLine', { value: before, configurable: true })
  }
}

// #332: the gallery's offline copy is filed under the account it was loaded for.
describe('PhotoGallery offline copy', () => {
  it('files the loaded photos under the signed-in account', async () => {
    render(<PhotoGallery {...PROPS} />)
    await screen.findByText('Front view')

    expect(JSON.parse(localStorage.getItem('photos-cache-1-V1')!).photos).toEqual([photo])
    expect(localStorage.getItem('photos-cache-V1')).toBeNull()
  })

  it("offline, shows this account's copy", async () => {
    localStorage.setItem('photos-cache-1-V1', JSON.stringify({ timestamp: 1, photos: [mainPhoto] }))
    listPhotos.mockRejectedValue(new Error('Network Error'))

    await offline(async () => {
      render(<PhotoGallery {...PROPS} />)
      expect(await screen.findByText('Hero shot')).toBeInTheDocument()
    })
  })

  it('offline, ignores a copy saved before copies were filed by account', async () => {
    localStorage.setItem('photos-cache-V1', JSON.stringify({ timestamp: 1, photos: [mainPhoto] }))
    listPhotos.mockRejectedValue(new Error('Network Error'))

    await offline(async () => {
      render(<PhotoGallery {...PROPS} />)
      await waitFor(() => expect(listPhotos).toHaveBeenCalled())
      await act(async () => {})
    })
    expect(screen.queryByText('Hero shot')).not.toBeInTheDocument()
  })

  it('a list that answers after another account took over is neither shown nor kept', async () => {
    let answer!: (v: { photos: Photo[]; total: number }) => void
    listPhotos.mockReturnValue(new Promise((resolve) => { answer = resolve }))
    render(<PhotoGallery {...PROPS} />)

    owner.live = '2'
    localStorage.setItem('offline-data-owner', '2')
    await act(async () => answer({ photos: [photo], total: 1 }))

    expect(screen.queryByText('Front view')).not.toBeInTheDocument()
    expect(Object.keys(localStorage).filter((k) => k.startsWith('photos-cache'))).toEqual([])
  })

  /** Account 2 takes over this tab's offline data. */
  function switchToAccount2(): void {
    owner.rendered = '2'
    owner.live = '2'
    localStorage.setItem('offline-data-owner', '2')
  }

  // The gallery is memoized, and the mocked useAuth isn't a real context, so a
  // fresh callback stands in for the context change that re-renders it.
  const forAccount2 = (): ReactElement => <PhotoGallery vin="V1" onAddClick={() => {}} />

  it("a list for the last account that answers after account 2's isn't shown", async () => {
    let answerForAccount1!: (v: { photos: Photo[]; total: number }) => void
    listPhotos
      .mockReturnValueOnce(new Promise((resolve) => { answerForAccount1 = resolve }))
      .mockResolvedValueOnce({ photos: [mainPhoto], total: 1 })
    const { rerender } = render(<PhotoGallery {...PROPS} />)
    switchToAccount2()
    rerender(forAccount2())
    expect(await screen.findByText('Hero shot')).toBeInTheDocument()

    await act(async () => answerForAccount1({ photos: [photo], total: 1 }))
    expect(screen.queryByText('Front view')).not.toBeInTheDocument()
    expect(screen.getByText('Hero shot')).toBeInTheDocument()
  })

  it("a failed list for the last account that answers after account 2's shows no error", async () => {
    let failForAccount1!: (error: unknown) => void
    listPhotos
      .mockReturnValueOnce(new Promise((_resolve, reject) => { failForAccount1 = reject }))
      .mockResolvedValueOnce({ photos: [mainPhoto], total: 1 })
    const { rerender } = render(<PhotoGallery {...PROPS} />)
    switchToAccount2()
    rerender(forAccount2())
    expect(await screen.findByText('Hero shot')).toBeInTheDocument()

    await act(async () => failForAccount1(new Error('Network Error')))
    expect(screen.queryByText(/photoGallery\.misc\.loadAction/)).not.toBeInTheDocument()
  })

  it("a dropped list leaves the spinner to account 2's", async () => {
    let answerForAccount1!: (v: { photos: Photo[]; total: number }) => void
    let answerForAccount2!: (v: { photos: Photo[]; total: number }) => void
    listPhotos
      .mockReturnValueOnce(new Promise((resolve) => { answerForAccount1 = resolve }))
      .mockReturnValueOnce(new Promise((resolve) => { answerForAccount2 = resolve }))
    const { rerender } = render(<PhotoGallery {...PROPS} />)
    switchToAccount2()
    rerender(forAccount2())
    await waitFor(() => expect(listPhotos).toHaveBeenCalledTimes(2))

    await act(async () => answerForAccount1({ photos: [photo], total: 1 }))
    expect(screen.getByText('photoGallery.loading')).toBeInTheDocument()

    await act(async () => answerForAccount2({ photos: [mainPhoto], total: 1 }))
    expect(await screen.findByText('Hero shot')).toBeInTheDocument()
  })

  it('a delete from before the switch, finishing after it, leaves the new list alone', async () => {
    let finishDelete!: () => void
    deletePhoto.mockReturnValueOnce(new Promise<void>((resolve) => { finishDelete = resolve }))
    const { rerender } = render(<PhotoGallery {...PROPS} />)
    await screen.findByText('Front view')
    fireEvent.click(screen.getByRole('button', { name: 'photoGallery.deletePhoto' }))
    await answerConfirm('confirm', 'photoGallery.misc.confirmDelete')
    await waitFor(() => expect(deletePhoto).toHaveBeenCalled())

    listPhotos.mockResolvedValue({ photos: [mainPhoto], total: 1 })
    switchToAccount2()
    rerender(forAccount2())
    expect(await screen.findByText('Hero shot')).toBeInTheDocument()
    const lists = listPhotos.mock.calls.length

    await act(async () => finishDelete())
    await act(async () => {})

    // red (76355656): the old list reload put the spinner up for good.
    expect(screen.queryByText('photoGallery.loading')).not.toBeInTheDocument()
    expect(screen.getByText('Hero shot')).toBeInTheDocument()
    expect(listPhotos.mock.calls.length).toBe(lists)
  })

  it('a list that loads while another tab holds the marker is shown but not kept', async () => {
    // Another tab signed in as account 2; this one hasn't heard yet.
    localStorage.setItem('offline-data-owner', '2')
    render(<PhotoGallery {...PROPS} />)

    expect(await screen.findByText('Front view')).toBeInTheDocument()
    expect(Object.keys(localStorage).filter((k) => k.startsWith('photos-cache'))).toEqual([])
  })
})

describe('PhotoGallery — rendering + row actions', () => {
  it('renders the loaded photo caption (fails if the gallery never renders the fetched photos)', async () => {
    render(<PhotoGallery {...PROPS} />)
    expect(await screen.findByText('Front view')).toBeInTheDocument()
    // m2: the global i18n mock returns the key and DISCARDS { count }, so a getByText on
    // 'photoGallery.misc.photoCount' would pass for ANY count — it validates nothing. The rendered
    // caption above is the real discriminator (it renders only if the fetched photos render).
  })

  it('clicking a photo Delete (confirm accepted, online) calls deletePhoto with the vin + filename (fails if delete is unwired or the confirm gate is dropped)', async () => {
    render(<PhotoGallery {...PROPS} />)
    await screen.findByText('Front view')
    fireEvent.click(screen.getByRole('button', { name: 'photoGallery.deletePhoto' }))
    await answerConfirm('confirm', 'photoGallery.misc.confirmDelete')
    await waitFor(() => expect(deletePhoto).toHaveBeenCalledWith('V1', 'front.jpg'))
  })

  it('clicking Delete with confirm REJECTED does NOT call deletePhoto (fails if the confirm gate is bypassed)', async () => {
    render(<PhotoGallery {...PROPS} />)
    await screen.findByText('Front view')
    fireEvent.click(screen.getByRole('button', { name: 'photoGallery.deletePhoto' }))
    await answerConfirm('cancel', 'photoGallery.misc.confirmDelete')
    expect(deletePhoto).not.toHaveBeenCalled()
  })

  it('clicking Set-as-main calls setMainPhoto with the vin + filename (fails if set-main is unwired)', async () => {
    render(<PhotoGallery {...PROPS} />)
    await screen.findByText('Front view')
    fireEvent.click(screen.getByRole('button', { name: 'photoGallery.setAsMain' }))
    await waitFor(() => expect(setMainPhoto).toHaveBeenCalledWith('V1', 'front.jpg'))
  })

  it('the overlay Set-main/Delete expose a real aria-label (IconButton), not a bare title (fails if either regresses to a title-only <button>)', async () => {
    render(<PhotoGallery {...PROPS} />)
    await screen.findByText('Front view')
    expect(screen.getByRole('button', { name: 'photoGallery.setAsMain' })).toHaveAttribute('aria-label', 'photoGallery.setAsMain')
    expect(screen.getByRole('button', { name: 'photoGallery.deletePhoto' })).toHaveAttribute('aria-label', 'photoGallery.deletePhoto')
  })

  it('the header Add button fires onAddClick (fails if the header CTA is unwired)', async () => {
    render(<PhotoGallery {...PROPS} />)
    await screen.findByText('Front view')
    fireEvent.click(screen.getByRole('button', { name: 'photoUpload.uploadBtn' }))
    expect(onAddClick).toHaveBeenCalled()
  })
})

describe('PhotoGallery — main-photo status (both ways) + empty state', () => {
  it('a main photo shows the Main-Photo badge and offers NO Set-as-main action (fails if is_main is ignored or inverted)', async () => {
    listPhotos.mockResolvedValue({ photos: [mainPhoto], total: 1 })
    render(<PhotoGallery {...PROPS} />)
    expect(await screen.findByText('photoGallery.misc.mainPhoto')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'photoGallery.setAsMain' })).not.toBeInTheDocument()
  })

  it('a non-main photo does NOT show the Main-Photo badge and DOES offer Set-as-main (fails if is_main is always-on)', async () => {
    render(<PhotoGallery {...PROPS} />)
    await screen.findByText('Front view')
    expect(screen.queryByText('photoGallery.misc.mainPhoto')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'photoGallery.setAsMain' })).toBeInTheDocument()
  })

  it('with zero photos, the empty-state CTA fires onAddClick (fails if the CTA is unwired or the empty title changes)', async () => {
    listPhotos.mockResolvedValue({ photos: [], total: 0 })
    render(<PhotoGallery {...PROPS} />)
    expect(await screen.findByText('photoGallery.noPhotos')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'photoGallery.uploadFirstPhoto' }))
    expect(onAddClick).toHaveBeenCalled()
  })
})

// jsdom runs no media queries, so these pin the classes; the touchscreen
// variant itself is pinned in index.css below.
describe('PhotoGallery: the photo buttons without a hover', () => {
  const classesOf = (el: Element): string[] => el.className.split(/\s+/)

  it('shows them on touch and on keyboard focus, set-as-main and delete in opposite corners', async () => {
    render(<PhotoGallery {...PROPS} />)
    await screen.findByText('Front view')
    const star = screen.getByRole('button', { name: 'photoGallery.setAsMain' })
    const bin = screen.getByRole('button', { name: 'photoGallery.deletePhoto' })
    const overlay = bin.parentElement!
    expect(star.parentElement).toBe(overlay)

    expect(classesOf(overlay)).toEqual(
      expect.arrayContaining(['group/actions', 'opacity-0', 'focus-within:opacity-100', 'touchscreen:opacity-100', 'touchscreen:items-end', 'touchscreen:justify-start']),
    )
    // Set-as-main first, and delete pushed to the far corner, away from it.
    expect(star.compareDocumentPosition(bin) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(classesOf(bin)).toContain('touchscreen:ml-auto')
    expect(classesOf(star)).not.toContain('touchscreen:ml-auto')
  })

  it('gives both a backing on touch and on keyboard focus, where no scrim darkens the photo', async () => {
    render(<PhotoGallery {...PROPS} />)
    await screen.findByText('Front view')
    for (const name of ['photoGallery.setAsMain', 'photoGallery.deletePhoto']) {
      expect(classesOf(screen.getByRole('button', { name }))).toEqual(
        expect.arrayContaining(['touchscreen:bg-surface', 'touchscreen:border', 'group-focus-within/actions:bg-surface', 'group-focus-within/actions:border']),
      )
    }
  })

  it('keeps delete in its corner on the main photo, with no set-as-main beside it', async () => {
    listPhotos.mockResolvedValue({ photos: [mainPhoto], total: 1 })
    render(<PhotoGallery {...PROPS} />)
    await screen.findByText('photoGallery.misc.mainPhoto')
    expect(classesOf(screen.getByRole('button', { name: 'photoGallery.deletePhoto' }))).toContain('touchscreen:ml-auto')
  })

  // A touchscreen laptop answers hover: hover, so hover: none alone missed it.
  it('defines touchscreen as no hover OR any coarse pointer', () => {
    const css = readFileSync(resolve(__dirname, '../../index.css'), 'utf8')
    const variant = /@custom-variant touchscreen \{([\s\S]*?)\n\}/.exec(css)?.[1] ?? ''
    expect(variant).toMatch(/@media \(hover: none\) \{\s*@slot;\s*\}/)
    expect(variant).toMatch(/@media \(any-pointer: coarse\) \{\s*@slot;\s*\}/)
  })
})

describe('PhotoGallery failures', () => {
  const serverError = {
    isAxiosError: true,
    message: 'Request failed with status code 500',
    response: { status: 500, data: {} },
  }

  it('a failed delete raises one toast line, not a title over the same message', async () => {
    deletePhoto.mockRejectedValueOnce(serverError)
    render(<PhotoGallery {...PROPS} />)
    await screen.findByText('Front view')
    fireEvent.click(screen.getByRole('button', { name: 'photoGallery.deletePhoto' }))
    await answerConfirm('confirm', 'photoGallery.misc.confirmDelete')

    await waitFor(() => expect(toast.error).toHaveBeenCalledTimes(1))
    expect(vi.mocked(toast.error).mock.calls[0]).toEqual([
      'Failed to photoGallery.misc.deleteAction. An unexpected server error occurred.',
    ])
  })

  it('a failed set-main raises one toast line too', async () => {
    setMainPhoto.mockRejectedValueOnce(serverError)
    render(<PhotoGallery {...PROPS} />)
    await screen.findByText('Front view')
    fireEvent.click(screen.getByRole('button', { name: 'photoGallery.setAsMain' }))

    await waitFor(() => expect(toast.error).toHaveBeenCalledTimes(1))
    expect(vi.mocked(toast.error).mock.calls[0]).toEqual([
      'Failed to photoGallery.misc.setMainAction. An unexpected server error occurred.',
    ])
  })
})
