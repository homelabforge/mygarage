/**
 * Receipts kept with a fill-up: picked or read before the record exists, then
 * uploaded once it's saved. A failed upload is a warning, never a lost record,
 * and the list's paperclip count follows what actually attached.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, waitFor, fireEvent, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { render } from '../../__tests__/test-utils'
import { answerConfirm } from '../../__tests__/confirmHelpers'
import { fillReadingAndAmount } from '../../__tests__/fuelForm'
import FuelRecordForm from '../FuelRecordForm'
import FuelRecordList from '../FuelRecordList'
import type { Attachment } from '../../types/attachment'
import type { FuelRecord } from '../../types/fuel'

const mockedApiGet = vi.fn()
const mockedApiPost = vi.fn()
const mockedApiPut = vi.fn()
const mockedApiDelete = vi.fn()

vi.mock('../../services/api', () => ({
  default: {
    get: (...args: unknown[]) => mockedApiGet(...args),
    post: (...args: unknown[]) => mockedApiPost(...args),
    put: (...args: unknown[]) => mockedApiPut(...args),
    delete: (...args: unknown[]) => mockedApiDelete(...args),
  },
}))
vi.mock('../../hooks/useUnitPreference', async () => {
  const { METRIC_UNITS } = await import('@/__tests__/factories')
  const unitPreference = () => ({ system: 'metric', showBoth: false, units: METRIC_UNITS })
  return { useUnitPreference: unitPreference, useAccountUnitPreference: unitPreference }
})
vi.mock('../../contexts/AuthContext', () => ({ useAuth: () => ({ user: null }) }))
vi.mock('../../hooks/useTimeFormat', () => ({ useTimeFormat: () => ({ timeFormat: '24h' }) }))
vi.mock('sonner', () => ({ toast: { error: vi.fn(), success: vi.fn(), warning: vi.fn() } }))
// The upload-failure toast spelled out, so a test sees the file and the action it names.
const i18nMock = vi.hoisted(() => ({
  t: (key: string, opts?: { name?: string; message?: string }): string =>
    key === 'fuel.receiptAttachFailed' && opts ? `${key} ${opts.name}: ${opts.message}` : key,
  i18n: { language: 'en', changeLanguage: () => Promise.resolve() },
}))
vi.mock('react-i18next', () => ({
  useTranslation: () => i18nMock,
  Trans: ({ children }: { children: React.ReactNode }) => children,
  initReactI18next: { type: '3rdParty', init: () => {} },
}))

import { toast } from 'sonner'

const VIN = 'TEST12345678901234'
const RECORD_ID = 7
const ATTACHMENTS_URL = `/vehicles/${VIN}/fuel/${RECORD_ID}/attachments`

/** What the fake server holds and how it answers. Reset before every test. */
const server = {
  receiptParse: false,
  readAttachable: true,
  attachments: [] as Attachment[],
  nextAttachmentId: 100,
  /** Every upload waits on this before it lands; a test swaps it to hold or fail one. */
  upload: (_file: File): Promise<void> => Promise.resolve(),
}

const ok = <T,>(data: T): Promise<{ data: T }> => Promise.resolve({ data })

function storedRecord(): FuelRecord {
  return {
    id: RECORD_ID,
    vin: VIN,
    date: '2026-12-01',
    odometer_km: '1000',
    liters: '40',
    price_per_unit: '1.5',
    price_basis: 'per_volume',
    cost: '60',
    is_full_tank: true,
    is_hauling: false,
    missed_fillup: false,
    attachment_count: server.attachments.length,
    lines: [],
  } as unknown as FuelRecord
}

function attachmentFor(file: File): Attachment {
  const id = server.nextAttachmentId++
  return {
    id,
    record_id: RECORD_ID,
    record_type: 'fuel_record',
    file_name: file.name,
    file_type: file.type,
    file_size: file.size,
    download_url: `/api/attachments/${id}/download`,
    uploaded_at: '2026-12-01T12:00:00',
  } as Attachment
}

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.removeItem('fuel_form:more_details_expanded')
  server.receiptParse = false
  server.readAttachable = true
  server.attachments = []
  server.upload = () => Promise.resolve()

  mockedApiGet.mockImplementation((url: string) => {
    if (url === '/settings/public') {
      return ok({ settings: [{ key: 'llm_receipt_parse_enabled', value: server.receiptParse ? 'true' : 'false' }] })
    }
    if (url === ATTACHMENTS_URL) return ok({ attachments: [...server.attachments], total: server.attachments.length })
    // The list's paged read; the form's last-fill-up read has no query string.
    if (url.startsWith(`/vehicles/${VIN}/fuel?`)) return ok({ records: [storedRecord()], total: 1 })
    if (url === `/vehicles/${VIN}/fuel`) return ok({ records: [] })
    if (url === `/vehicles/${VIN}/towed-trailers`) return ok([])
    if (url === `/vehicles/${VIN}`) return ok({ vin: VIN, fuel_type: 'gasoline', usage_unit: 'distance' })
    return ok({})
  })
  mockedApiPost.mockImplementation(async (url: string, body: unknown) => {
    if (url === `/vehicles/${VIN}/fuel`) return { data: { ...storedRecord(), attachment_count: 0 } }
    if (url === `/vehicles/${VIN}/fuel/parse-receipt`) {
      return { data: { draft: { cost: 60 }, source: 'llm', attachable: server.readAttachable } }
    }
    if (url === ATTACHMENTS_URL) {
      const file = (body as FormData).get('file') as File
      await server.upload(file)
      const stored = attachmentFor(file)
      server.attachments.push(stored)
      return { data: stored }
    }
    return { data: {} }
  })
  mockedApiPut.mockImplementation(() => ok({}))
  mockedApiDelete.mockImplementation((url: string) => {
    server.attachments = server.attachments.filter((a) => url !== `/attachments/${a.id}`)
    return ok({})
  })
})

const form = (): HTMLFormElement => screen.getByRole('dialog').querySelector('form') as HTMLFormElement
const uploads = (): File[] =>
  mockedApiPost.mock.calls.filter(([url]) => url === ATTACHMENTS_URL).map(([, body]) => (body as FormData).get('file') as File)
const reads = (): File[] =>
  mockedApiPost.mock.calls
    .filter(([url]) => String(url).endsWith('/parse-receipt'))
    .map(([, body]) => (body as FormData).get('file') as File)
const listReads = (): number => mockedApiGet.mock.calls.filter(([url]) => String(url).startsWith(`/vehicles/${VIN}/fuel?`)).length
const paperclip = (): HTMLElement | null => screen.queryByRole('button', { name: 'fuelList.attachmentCount' })

async function pickAttachments(...files: File[]): Promise<void> {
  await userEvent.setup().upload(screen.getByLabelText('pendingAttachments.add'), files)
}

/** Reads a receipt photo through the AI panel's own file input. */
async function readReceipt(file: File): Promise<void> {
  fireEvent.change(await screen.findByTestId('fuel-receipt-file'), { target: { files: [file] } })
}

async function renderCreate(props: { onSuccess?: () => void; onClose?: () => void } = {}): Promise<void> {
  render(<FuelRecordForm vin={VIN} onClose={props.onClose ?? vi.fn()} onSuccess={props.onSuccess ?? vi.fn()} />)
  await waitFor(() => expect(mockedApiGet).toHaveBeenCalledWith(`/vehicles/${VIN}`, expect.anything()))
}

describe('FuelRecordForm: receipts attach once the fill-up is saved', () => {
  it('uploads a picked receipt after the record saves', async () => {
    let land: () => void = () => {}
    server.upload = () => new Promise<void>((resolve) => (land = resolve))
    const onSuccess = vi.fn()
    await renderCreate({ onSuccess })
    const pdf = new File(['%PDF-1.4'], 'pump.pdf', { type: 'application/pdf' })
    await pickAttachments(pdf)
    expect((document.getElementById('attach-file-0') as HTMLInputElement).checked).toBe(true)
    fillReadingAndAmount()
    fireEvent.submit(form())

    await waitFor(() => expect(uploads()).toHaveLength(1))
    expect(mockedApiPost.mock.calls.map(([url]) => url)).toEqual([`/vehicles/${VIN}/fuel`, ATTACHMENTS_URL])
    expect(uploads()[0]).toBe(pdf)
    // The form waits for the upload before it reports the save.
    expect(onSuccess).not.toHaveBeenCalled()
    land()
    await waitFor(() => expect(onSuccess).toHaveBeenCalledTimes(1))
  })

  it('keeps the fuel record and warns when an attachment upload fails', async () => {
    server.upload = (file) =>
      file.name === 'first.pdf'
        ? Promise.reject({ isAxiosError: true, message: 'Request failed', response: { status: 503, data: { detail: 'busy' } } })
        : Promise.resolve()
    const onSuccess = vi.fn()
    const onClose = vi.fn()
    await renderCreate({ onSuccess, onClose })
    await pickAttachments(
      new File(['%PDF-1.4'], 'first.pdf', { type: 'application/pdf' }),
      new File(['png'], 'second.png', { type: 'image/png' })
    )
    fillReadingAndAmount()
    fireEvent.submit(form())

    await waitFor(() => expect(onSuccess).toHaveBeenCalledTimes(1))
    expect(onClose).toHaveBeenCalledTimes(1)
    // The one after the failure still went up.
    expect(uploads().map((file) => file.name)).toEqual(['first.pdf', 'second.png'])
    expect(toast.error).toHaveBeenCalledTimes(1)
    // It names the file and says the upload failed, in the action's own words.
    expect(toast.error).toHaveBeenCalledWith(
      'fuel.receiptAttachFailed first.pdf: Failed to vehicles:serviceVisitAttachmentUpload.uploadAction. busy'
    )
    expect(server.attachments.map((a) => a.file_name)).toEqual(['second.png'])
  })

  it('leaves an unticked file out', async () => {
    await renderCreate()
    await pickAttachments(
      new File(['%PDF-1.4'], 'keep.pdf', { type: 'application/pdf' }),
      new File(['png'], 'skip.png', { type: 'image/png' })
    )
    fireEvent.click(document.getElementById('attach-file-1') as HTMLInputElement)
    fillReadingAndAmount()
    fireEvent.submit(form())

    await waitFor(() => expect(uploads().map((file) => file.name)).toEqual(['keep.pdf']))
  })

  it('attaches the read receipt file on save', async () => {
    server.receiptParse = true
    const onSuccess = vi.fn()
    await renderCreate({ onSuccess })
    const photo = new File(['jpeg'], 'pump.jpg', { type: 'image/jpeg' })
    await readReceipt(photo)

    await waitFor(() => expect(document.getElementById('attach-file-0')).not.toBeNull())
    expect((document.getElementById('attach-file-0') as HTMLInputElement).checked).toBe(true)
    expect(toast.warning).not.toHaveBeenCalled()
    fillReadingAndAmount()
    fireEvent.submit(form())

    await waitFor(() => expect(onSuccess).toHaveBeenCalled())
    expect(uploads()).toEqual([photo])
  })

  it('sends an empty-type receipt photo to the read as image/jpeg, and attaches that same file', async () => {
    // FormData sends an empty type as octet-stream, which the read would call unattachable.
    server.receiptParse = true
    await renderCreate()
    await readReceipt(new File(['jpeg'], 'pump.jpg', { type: '' }))

    await waitFor(() => expect(reads()).toHaveLength(1))
    expect(reads()[0].type).toBe('image/jpeg')
    await waitFor(() => expect(document.getElementById('attach-file-0')).not.toBeNull())
    fillReadingAndAmount()
    fireEvent.submit(form())

    await waitFor(() => expect(uploads()).toHaveLength(1))
    expect(uploads()[0].type).toBe('image/jpeg')
  })

  it('marks an unattachable read file as not attached', async () => {
    server.receiptParse = true
    server.readAttachable = false
    const onSuccess = vi.fn()
    await renderCreate({ onSuccess })
    await readReceipt(new File(['heic'], 'IMG_0412.HEIC', { type: 'image/heic' }))

    expect(await screen.findByTestId('file-not-attachable')).toHaveTextContent('fuel.receiptNotAttachable')
    expect(document.getElementById('attach-file-0')).toBeNull()
    // Said out loud too: the row can sit out of sight on a phone.
    expect(toast.warning).toHaveBeenCalledTimes(1)
    expect(toast.warning).toHaveBeenCalledWith('fuel.receiptNotAttachable')
    fillReadingAndAmount()
    fireEvent.submit(form())

    await waitFor(() => expect(onSuccess).toHaveBeenCalled())
    expect(uploads()).toHaveLength(0)
  })

  it('says nothing about attaching after a read of typed text', async () => {
    server.receiptParse = true
    server.readAttachable = false
    await renderCreate()
    fireEvent.change(await screen.findByPlaceholderText('fuel.receiptTextPlaceholder'), {
      target: { value: 'SHELL 40.00 L 60.00' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'fuel.parseReceipt' }))

    expect(await screen.findByText('fuel.receiptDraftAccept')).toBeInTheDocument()
    expect(toast.warning).not.toHaveBeenCalled()
  })

  it('a second read of the same file replaces its row instead of adding one', async () => {
    server.receiptParse = true
    server.readAttachable = false
    await renderCreate()
    const photo = new File(['jpeg'], 'pump.jpg', { type: 'image/jpeg' })
    await readReceipt(photo)
    await screen.findByTestId('file-not-attachable')

    server.readAttachable = true
    await readReceipt(photo)
    await waitFor(() => expect(document.getElementById('attach-file-0')).not.toBeNull())
    expect(screen.queryByTestId('file-not-attachable')).toBeNull()
    expect(document.getElementById('attach-file-1')).toBeNull()

    // A different file is another row.
    await readReceipt(new File(['jpeg'], 'pump-2.jpg', { type: 'image/jpeg' }))
    await waitFor(() => expect(document.getElementById('attach-file-1')).not.toBeNull())
  })

  it('shows attachments in edit mode', async () => {
    server.attachments = [attachmentFor(new File(['%PDF-1.4'], 'old-receipt.pdf', { type: 'application/pdf' }))]
    render(<FuelRecordForm vin={VIN} record={storedRecord()} onClose={vi.fn()} onSuccess={vi.fn()} />)

    expect(await screen.findByText('old-receipt.pdf')).toBeInTheDocument()
    expect(mockedApiGet).toHaveBeenCalledWith(ATTACHMENTS_URL)
    expect(screen.getByLabelText('serviceVisitAttachmentUpload.chooseFileNoSize')).toBeInTheDocument()
    // Edit mode uploads straight away, so there's nothing to hold back.
    expect(screen.queryByLabelText('pendingAttachments.add')).toBeNull()
  })
})

describe('FuelRecordForm: the paperclip count stays true', () => {
  const renderListAndForm = (record?: FuelRecord): void => {
    // One QueryClient for both, like the vehicle page.
    render(
      <>
        <FuelRecordList vin={VIN} onAddClick={vi.fn()} onEditClick={vi.fn()} />
        <FuelRecordForm vin={VIN} record={record} onClose={vi.fn()} onSuccess={vi.fn()} />
      </>
    )
  }

  it('refreshes the paperclip count after the uploads land', async () => {
    let land: () => void = () => {}
    server.upload = () => new Promise<void>((resolve) => (land = resolve))
    renderListAndForm()
    // The list answers first, with nothing attached.
    await waitFor(() => expect(screen.getByRole('table', { name: 'fuelList.tableCaption' })).toBeInTheDocument())
    expect(paperclip()).toBeNull()

    await pickAttachments(new File(['%PDF-1.4'], 'pump.pdf', { type: 'application/pdf' }))
    fillReadingAndAmount()
    fireEvent.submit(form())
    await waitFor(() => expect(uploads()).toHaveLength(1))
    // The save's own refresh has been and gone, still with nothing attached.
    await waitFor(() => expect(listReads()).toBeGreaterThanOrEqual(2))
    expect(paperclip()).toBeNull()

    land()
    await waitFor(() => expect(paperclip()).not.toBeNull())
    expect(within(paperclip() as HTMLElement).getByText('1')).toBeInTheDocument()
  })

  it('refreshes it after an upload in edit mode', async () => {
    server.attachments = [attachmentFor(new File(['%PDF-1.4'], 'old.pdf', { type: 'application/pdf' }))]
    renderListAndForm(storedRecord())
    await waitFor(() => expect(paperclip()).not.toBeNull())
    expect(within(paperclip() as HTMLElement).getByText('1')).toBeInTheDocument()

    const user = userEvent.setup()
    await user.upload(screen.getByLabelText('serviceVisitAttachmentUpload.chooseFileNoSize'), new File(['png'], 'new.png', { type: 'image/png' }))
    await user.click(screen.getByRole('button', { name: 'serviceVisitAttachmentUpload.upload' }))

    await waitFor(() => expect(within(paperclip() as HTMLElement).getByText('2')).toBeInTheDocument())
  })

  it('refreshes it after a delete in edit mode', async () => {
    server.attachments = [attachmentFor(new File(['%PDF-1.4'], 'old.pdf', { type: 'application/pdf' }))]
    renderListAndForm(storedRecord())
    await waitFor(() => expect(paperclip()).not.toBeNull())
    const dialog = screen.getByRole('dialog')
    await within(dialog).findByText('old.pdf')

    fireEvent.click(within(dialog).getByRole('button', { name: 'common:delete' }))
    await answerConfirm('confirm', 'serviceVisitAttachments.confirmDelete')

    await waitFor(() => expect(paperclip()).toBeNull())
    expect(server.attachments).toHaveLength(0)
  })
})
