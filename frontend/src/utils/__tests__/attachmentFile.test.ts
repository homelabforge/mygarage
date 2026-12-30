import { describe, it, expect, vi, beforeEach } from 'vitest'
import { normalizedAttachment, uploadPendingAttachments, type PendingFile } from '../attachmentFile'
import { normalizedPhoto } from '../photoFile'

const apiPost = vi.fn()
vi.mock('../../services/api', () => ({ default: { post: (...a: unknown[]) => apiPost(...a) } }))

beforeEach(() => {
  apiPost.mockReset()
  apiPost.mockResolvedValue({ data: {} })
})

const URL_ = '/vehicles/V/fuel/7/attachments'
const sentFiles = (): File[] => apiPost.mock.calls.map(([, form]) => (form as FormData).get('file') as File)

describe('normalizedAttachment', () => {
  it('hands a typed file back as the same object', () => {
    const pdf = new File(['%PDF-1.4'], 'receipt.pdf', { type: 'application/pdf' })
    expect(normalizedAttachment(pdf)).toBe(pdf)
  })

  it('types an untyped file from its name, and gives the same file each time', () => {
    const raw = new File(['png'], 'pump.PNG', { type: '' })
    const typed = normalizedAttachment(raw)
    expect(typed.type).toBe('image/png')
    expect(typed.name).toBe('pump.PNG')
    // A file read twice has to match its own row.
    expect(normalizedAttachment(raw)).toBe(typed)
  })

  it('leaves an untyped file with a name it does not know alone', () => {
    const raw = new File(['heic'], 'IMG_0412.HEIC', { type: '' })
    expect(normalizedAttachment(raw)).toBe(raw)
  })

  it('keeps its own list: a HEIC typed for the photo upload is still unknown to it', () => {
    const raw = new File(['heic'], 'IMG_0413.HEIC', { type: '' })
    expect(normalizedPhoto(raw).type).toBe('image/heic')
    expect(normalizedAttachment(raw)).toBe(raw)
  })
})

describe('uploadPendingAttachments', () => {
  const file = (name: string, type = 'application/pdf'): File => new File(['x'], name, { type })

  it('sends only the ticked files the upload takes, one at a time, in order', async () => {
    let release: () => void = () => {}
    apiPost.mockImplementationOnce(() => new Promise((resolve) => (release = () => resolve({ data: {} }))))
    const files: PendingFile[] = [
      { file: file('first.pdf'), attachable: true, attach: true },
      { file: file('unticked.pdf'), attachable: true, attach: false },
      { file: file('IMG.HEIC', 'image/heic'), attachable: false, attach: true },
      { file: file('last.pdf'), attachable: true, attach: true },
    ]
    const done = uploadPendingAttachments(files, URL_, vi.fn())

    await vi.waitFor(() => expect(apiPost).toHaveBeenCalledTimes(1))
    // The next one waits for the first to land.
    await Promise.resolve()
    expect(apiPost).toHaveBeenCalledTimes(1)
    release()
    await done

    expect(sentFiles().map((f) => f.name)).toEqual(['first.pdf', 'last.pdf'])
    expect(apiPost.mock.calls.every(([url]) => url === URL_)).toBe(true)
    expect(apiPost.mock.calls[0][2]).toMatchObject({ headers: { 'Content-Type': 'multipart/form-data' } })
  })

  it('reports a failed file and still sends the rest', async () => {
    const failure = { response: { status: 413 } }
    apiPost.mockRejectedValueOnce(failure)
    const big = file('big.pdf')
    const onFailure = vi.fn()
    await uploadPendingAttachments(
      [
        { file: big, attachable: true, attach: true },
        { file: file('small.pdf'), attachable: true, attach: true },
      ],
      URL_,
      onFailure
    )

    expect(onFailure).toHaveBeenCalledTimes(1)
    expect(onFailure).toHaveBeenCalledWith(big, failure)
    expect(sentFiles().map((f) => f.name)).toEqual(['big.pdf', 'small.pdf'])
  })

  it('sends an untyped file typed from its name', async () => {
    await uploadPendingAttachments([{ file: file('pump.jpg', ''), attachable: true, attach: true }], URL_, vi.fn())
    expect(sentFiles()[0].type).toBe('image/jpeg')
  })

  it('gives each upload its own deadline, so one that hangs cannot hold the save', async () => {
    await uploadPendingAttachments(
      [
        { file: file('a.pdf'), attachable: true, attach: true },
        { file: file('b.pdf'), attachable: true, attach: true },
      ],
      URL_,
      vi.fn()
    )
    // axios fails a request that runs past its timeout, which goes to onFailure like any other.
    expect(apiPost.mock.calls.map(([, , config]) => (config as { timeout?: number }).timeout)).toEqual([120_000, 120_000])
  })
})
