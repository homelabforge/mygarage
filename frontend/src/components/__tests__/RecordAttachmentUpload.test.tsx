import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import RecordAttachmentUpload from '../RecordAttachmentUpload'

const apiPost = vi.fn()
vi.mock('../../services/api', () => ({ default: { post: (...a: unknown[]) => apiPost(...a) } }))
const publicSettings = vi.hoisted(() => ({ values: {} as Record<string, string> }))
vi.mock('../../hooks/queries/usePublicSettings', () => ({ usePublicSettings: () => publicSettings.values }))

beforeEach(() => {
  vi.clearAllMocks()
  apiPost.mockResolvedValue({ data: {} })
  publicSettings.values = { upload_max_bytes: String(10 * 1024 * 1024) }
})

const VISIT_URL = '/service-visits/5/attachments'

// The hidden <input type="file"> is associated to the VISIBLE dropzone
// <label htmlFor=...> (whose text is chooseFile before selection),
// so getByLabelText resolves the input THROUGH that label — proving the visible
// dropzone is wired to the real input, not an orphan hidden field.
const dropzone = () => screen.getByLabelText('serviceVisitAttachmentUpload.chooseFile') as HTMLInputElement

describe('RecordAttachmentUpload — validation + upload wiring', () => {
  it('rejects a disallowed file type with an error, shows no Upload button, and NEVER calls the API (fails if validateFile is bypassed or the error is not surfaced)', async () => {
    // applyAccept:false at setup so user-event's own accept="" pre-filter does NOT
    // silently drop the file — the point is to exercise the COMPONENT's validateFile.
    // (userEvent v14's instance `.upload()` takes no per-call options arg — the
    // `applyAccept` toggle is a setup()-time Option, not a 3rd upload() argument.)
    const user = userEvent.setup({ applyAccept: false })
    render(<RecordAttachmentUpload uploadUrl={VISIT_URL} onUploadSuccess={vi.fn()} />)
    const bad = new File(['x'], 'malware.exe', { type: 'application/x-msdownload' })
    await user.upload(dropzone(), bad)
    expect(screen.getByText('vehicles:serviceVisitAttachmentUpload.errorInvalidType')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'serviceVisitAttachmentUpload.upload' })).not.toBeInTheDocument()
    expect(apiPost).not.toHaveBeenCalled()
  })

  it('goes by the served limit, not the old fixed 10 MB', async () => {
    // 20 MB served, so 15 MB only goes up if the served number is what's checked.
    publicSettings.values = { upload_max_bytes: String(20 * 1024 * 1024) }
    const sized = (name: string, bytes: number): File => {
      const file = new File(['x'], name, { type: 'application/pdf' })
      Object.defineProperty(file, 'size', { value: bytes })
      return file
    }
    const user = userEvent.setup()
    render(<RecordAttachmentUpload uploadUrl={VISIT_URL} onUploadSuccess={vi.fn()} />)
    const input = dropzone() // the label flips to the file name once one is picked

    await user.upload(input, sized('scan.pdf', 15 * 1024 * 1024))
    expect(screen.queryByText('vehicles:serviceVisitAttachmentUpload.errorTooLarge')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'serviceVisitAttachmentUpload.upload' })).toBeInTheDocument()

    await user.upload(input, sized('big.pdf', 20 * 1024 * 1024 + 1))
    expect(screen.getByText('vehicles:serviceVisitAttachmentUpload.errorTooLarge')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'serviceVisitAttachmentUpload.upload' })).not.toBeInTheDocument()
  })

  it('names no size while the limit is unknown', () => {
    publicSettings.values = {}
    render(<RecordAttachmentUpload uploadUrl={VISIT_URL} onUploadSuccess={vi.fn()} />)
    expect(screen.getByLabelText('serviceVisitAttachmentUpload.chooseFileNoSize')).toBeInTheDocument()
    expect(screen.getByText('serviceVisitAttachmentUpload.supportedFormatsNoSize')).toBeInTheDocument()
    expect(screen.queryByText('serviceVisitAttachmentUpload.supportedFormats')).not.toBeInTheDocument()
  })

  it('refuses a .pdf named file typed image/heic: the name AND the type have to pass', async () => {
    // The old rule took either one, so this queued a file the server then refused.
    const user = userEvent.setup({ applyAccept: false })
    render(<RecordAttachmentUpload uploadUrl={VISIT_URL} onUploadSuccess={vi.fn()} />)
    await user.upload(dropzone(), new File(['heic'], 'receipt.pdf', { type: 'image/heic' }))
    expect(screen.getByText('vehicles:serviceVisitAttachmentUpload.errorInvalidType')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'serviceVisitAttachmentUpload.upload' })).not.toBeInTheDocument()
  })

  it('accepts a valid file via the real dropzone, then Upload POSTs the EXACT File to the exact endpoint/options and calls onUploadSuccess (fails if the input is unassociated, the file is dropped/mis-fielded, or the path/headers are wrong)', async () => {
    const user = userEvent.setup()
    const onUploadSuccess = vi.fn()
    render(<RecordAttachmentUpload uploadUrl={VISIT_URL} onUploadSuccess={onUploadSuccess} />)
    const input = dropzone() // capture BEFORE selection — the label text then flips to the file name
    const good = new File(['receipt-bytes'], 'receipt.png', { type: 'image/png' })
    await user.upload(input, good)
    expect(input.files?.[0]).toBe(good) // the visible label is wired to THIS input
    expect(screen.getByText('receipt.png')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'serviceVisitAttachmentUpload.upload' }))
    await waitFor(() => expect(apiPost).toHaveBeenCalledTimes(1))
    const [url, body, opts] = apiPost.mock.calls[0] as [string, FormData, Record<string, unknown>]
    expect(url).toBe(VISIT_URL)
    expect(body).toBeInstanceOf(FormData)
    expect(body.get('file')).toBe(good) // the exact File, under the exact field name 'file'
    expect(opts).toEqual({ headers: { 'Content-Type': 'multipart/form-data' } })
    await waitFor(() => expect(onUploadSuccess).toHaveBeenCalledTimes(1))
  })

  it('sends a .jpg with an empty type as image/jpeg, since FormData would send it as octet-stream', async () => {
    const user = userEvent.setup()
    render(<RecordAttachmentUpload uploadUrl="/vehicles/V/fuel/3/attachments" onUploadSuccess={vi.fn()} />)
    await user.upload(dropzone(), new File(['jpeg'], 'pump.jpg', { type: '' }))
    await user.click(screen.getByRole('button', { name: 'serviceVisitAttachmentUpload.upload' }))
    await waitFor(() => expect(apiPost).toHaveBeenCalledTimes(1))
    const [url, body] = apiPost.mock.calls[0] as [string, FormData]
    expect(url).toBe('/vehicles/V/fuel/3/attachments')
    const sent = body.get('file') as File
    expect(sent.type).toBe('image/jpeg')
    expect(sent.name).toBe('pump.jpg')
  })

  it('tells the form after an upload lands, and not after one fails', async () => {
    const user = userEvent.setup()
    const onChanged = vi.fn()
    render(<RecordAttachmentUpload uploadUrl={VISIT_URL} onUploadSuccess={vi.fn()} onChanged={onChanged} />)
    apiPost.mockRejectedValueOnce({ response: { status: 503 } })
    await user.upload(dropzone(), new File(['x'], 'receipt.png', { type: 'image/png' }))
    await user.click(screen.getByRole('button', { name: 'serviceVisitAttachmentUpload.upload' }))
    await waitFor(() => expect(apiPost).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(screen.getByRole('button', { name: 'serviceVisitAttachmentUpload.upload' })).toBeEnabled())
    expect(onChanged).not.toHaveBeenCalled()

    await user.click(screen.getByRole('button', { name: 'serviceVisitAttachmentUpload.upload' }))
    await waitFor(() => expect(onChanged).toHaveBeenCalledTimes(1))
  })

  it('Cancel clears the selection so Upload disappears (fails if Cancel is unwired)', async () => {
    const user = userEvent.setup()
    render(<RecordAttachmentUpload uploadUrl={VISIT_URL} onUploadSuccess={vi.fn()} />)
    const good = new File(['x'], 'receipt.png', { type: 'image/png' })
    await user.upload(dropzone(), good)
    expect(screen.getByRole('button', { name: 'serviceVisitAttachmentUpload.upload' })).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'serviceVisitAttachmentUpload.cancel' }))
    expect(screen.queryByRole('button', { name: 'serviceVisitAttachmentUpload.upload' })).not.toBeInTheDocument()
  })
})
