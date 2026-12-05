import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { fireEvent, render, screen } from '../../__tests__/test-utils'
import userEvent from '@testing-library/user-event'
import type { ReactNode } from 'react'
import InsurancePDFUpload from '../InsurancePDFUpload'
import api from '../../services/api'

vi.mock('../../services/api', () => ({ default: { post: vi.fn() } }))
const postMock = api.post as unknown as ReturnType<typeof vi.fn>

// B5: the component imports Chip from './ui'. Keep the REAL Button/IconButton (importOriginal)
// and replace ONLY Chip with a probe that surfaces its `tone` prop as data-tone, so the LD3
// confidence→tone mapping is assertable in jsdom (which paints no colour → no toHaveClass).
vi.mock('../ui', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../ui')>()
  return {
    ...actual,
    Chip: ({ tone, children }: { tone?: string; children: ReactNode }) => <span data-tone={tone}>{children}</span>,
  }
})

beforeEach(() => vi.resetAllMocks())
afterEach(() => vi.restoreAllMocks())

const emptyData = {
  provider: null, policy_number: null, policy_type: null, start_date: null, end_date: null,
  premium_amount: null, premium_frequency: null, deductible: null, notes: null,
}

// B3/M6: the hidden <input type=file> is reachable through the sr-only <label htmlFor> the restyle
// adds (Step 4); the VISIBLE Choose-File affordance is a focusable <Button> that clicks the input's
// ref (keyboard-operable — see the keyboard test below). getByLabelText resolves the input THROUGH
// that label, so a missing/duplicated htmlFor fails the test — a querySelector could not. The
// sr-only label text is a static 'chooseFile' (it does NOT flip to the file name — that shows in
// the dropzone <p>), so it resolves both before and after selection.
const fileInput = () => screen.getByLabelText('insurancePdfUpload.chooseFile') as HTMLInputElement

describe('InsurancePDFUpload — portal (coupled contract, keep green)', () => {
  it('portals its overlay to document.body, escaping any ancestor container (e.g. an inert #root while the insurance drawer is open)', () => {
    const { container } = render(
      <InsurancePDFUpload onDataExtracted={vi.fn()} onClose={vi.fn()} />,
    )
    const heading = screen.getByRole('heading', { name: 'insurancePdfUpload.title' })
    expect(document.body).toContainElement(heading)
    expect(container).not.toContainElement(heading)
  })
})

describe('InsurancePDFUpload — labelled dropzone: upload guard + parse + confidence', () => {
  it('rejects a non-PDF file via the real labelled dropzone: shows the invalid-type error, offers no Parse action, and never calls the API (fails if the type guard is dropped or the input is unassociated)', async () => {
    // applyAccept:false is a setup()-time Option (userEvent v14 instance .upload() takes NO
    // per-call options arg), so the component's OWN guard — not userEvent's accept filter — is
    // what rejects the .txt. Mirrors the P6b ServiceVisitAttachmentUpload precedent exactly.
    const user = userEvent.setup({ applyAccept: false })
    render(<InsurancePDFUpload onDataExtracted={vi.fn()} onClose={vi.fn()} />)
    await user.upload(fileInput(), new File(['x'], 'notes.txt', { type: 'text/plain' }))
    expect(screen.getByText('insurancePdfUpload.errorInvalidTypeAny')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'insurancePdfUpload.parse' })).not.toBeInTheDocument()
    expect(postMock).not.toHaveBeenCalled()
  })

  it('the Choose-File affordance is KEYBOARD-operable: it is a focusable control that, on Enter, triggers the hidden file input (fails if the trigger is a non-focusable element or its ref-click handler is dropped — the B3→M6 keyboard regression this restores)', async () => {
    const user = userEvent.setup()
    render(<InsurancePDFUpload onDataExtracted={vi.fn()} onClose={vi.fn()} />)
    // Spy on the exact input instance the visible <Button> is wired to (via fileInputRef); mock the
    // impl so calling through does not dispatch a spurious change in jsdom. getByLabelText resolves
    // the input through the sr-only <label htmlFor>, proving that same input is the ref target.
    const input = fileInput()
    const clickSpy = vi.spyOn(input, 'click').mockImplementation(() => {})
    const trigger = screen.getByRole('button', { name: 'insurancePdfUpload.chooseFile' })
    trigger.focus()
    expect(trigger).toHaveFocus() // a real focusable <button>, NOT a bare non-focusable <label>
    await user.keyboard('{Enter}') // native button keyboard-activation fires the click handler
    expect(clickSpy).toHaveBeenCalledTimes(1)
  })

  it('uploads a PDF via the labelled dropzone, then Parse POSTs the EXACT File to the exact endpoint/options and renders the extracted value + confidence label (fails if the input is unassociated, the file is dropped/mis-fielded, or the endpoint/options are wrong)', async () => {
    const user = userEvent.setup()
    postMock.mockResolvedValue({
      data: { success: true, data: { ...emptyData, provider: 'Geico' }, confidence: { provider: 'high' }, vehicles: [], confidence_score: 80, parser_used: 'generic', warnings: [] },
    })
    render(<InsurancePDFUpload onDataExtracted={vi.fn()} onClose={vi.fn()} />)
    const input = fileInput()
    const file = new File(['%PDF-1.4'], 'policy.pdf', { type: 'application/pdf' })
    await user.upload(input, file)
    expect(input.files?.[0]).toBe(file) // the visible label is wired to THIS input
    await user.click(screen.getByRole('button', { name: 'insurancePdfUpload.parse' }))
    await screen.findByText('insurancePdfUpload.parseSuccess')
    expect(postMock).toHaveBeenCalledTimes(1)
    // B4: assert object identity + field name + endpoint + the exact multipart options — NOT
    // merely toBeInstanceOf(File), which any substituted File would satisfy (P6b precedent).
    const [url, body, opts] = postMock.mock.calls[0] as [string, FormData, Record<string, unknown>]
    expect(url).toBe('/insurance/parse-pdf') // household-level: a declarations page is not one vehicle's
    expect(body).toBeInstanceOf(FormData)
    expect(body.get('file')).toBe(file) // the exact File, under the exact field name 'file'
    expect(opts).toEqual({ headers: { 'Content-Type': 'multipart/form-data' } })
    expect(screen.getByText('Geico')).toBeInTheDocument()
    expect(screen.getByText('insurancePdfUpload.confidenceHigh')).toBeInTheDocument()
  })

  it('renders each confidence level with its LD3 tone — high→success, medium→warning, low→danger (fails if a tone is swapped or the confidence→tone map regresses)', async () => {
    const user = userEvent.setup()
    postMock.mockResolvedValue({
      data: {
        success: true,
        data: { ...emptyData, provider: 'Geico', policy_number: 'POL-1', deductible: '500' },
        confidence: { provider: 'high', policy_number: 'medium', deductible: 'low' },
        vehicles: [], confidence_score: 80, parser_used: 'generic', warnings: [],
      },
    })
    render(<InsurancePDFUpload onDataExtracted={vi.fn()} onClose={vi.fn()} />)
    await user.upload(fileInput(), new File(['%PDF-1.4'], 'policy.pdf', { type: 'application/pdf' }))
    await user.click(screen.getByRole('button', { name: 'insurancePdfUpload.parse' }))
    await screen.findByText('insurancePdfUpload.parseSuccess')
    // The Chip probe surfaces `tone` as data-tone; assert the LD3 mapping per level.
    expect(screen.getByText('insurancePdfUpload.confidenceHigh')).toHaveAttribute('data-tone', 'success')
    expect(screen.getByText('insurancePdfUpload.confidenceMedium')).toHaveAttribute('data-tone', 'warning')
    expect(screen.getByText('insurancePdfUpload.confidenceLow')).toHaveAttribute('data-tone', 'danger')
  })

  it('shows a confidence badge for the DATES, which every parser reports under one `dates` key (fails if the start_date/end_date alias is dropped: the badge then never renders)', async () => {
    const user = userEvent.setup()
    postMock.mockResolvedValue({
      data: {
        success: true,
        data: { ...emptyData, start_date: '2026-01-01' },
        confidence: { dates: 'medium' },
        vehicles: [], confidence_score: 60, parser_used: 'progressive', warnings: [],
      },
    })
    render(<InsurancePDFUpload onDataExtracted={vi.fn()} onClose={vi.fn()} />)
    await user.upload(fileInput(), new File(['%PDF-1.4'], 'policy.pdf', { type: 'application/pdf' }))
    await user.click(screen.getByRole('button', { name: 'insurancePdfUpload.parse' }))
    await screen.findByText('insurancePdfUpload.parseSuccess')
    expect(screen.getByText('insurancePdfUpload.confidenceMedium')).toHaveAttribute('data-tone', 'warning')
  })

  it('lists every vehicle on the document and marks which ones are in the garage', async () => {
    const user = userEvent.setup()
    postMock.mockResolvedValue({
      data: {
        success: true,
        data: { ...emptyData, provider: 'Progressive' },
        confidence: {},
        vehicles: [
          { vin: 'VINMATCHED0000001', matched: true, vehicle_name: 'Ram', premium_share: '320.00', deductible: '500.00' },
          { vin: 'VINUNKNOWN0000002', matched: false, vehicle_name: null, premium_share: null, deductible: null },
        ],
        confidence_score: 90, parser_used: 'progressive', warnings: [],
      },
    })
    render(<InsurancePDFUpload onDataExtracted={vi.fn()} onClose={vi.fn()} />)
    await user.upload(fileInput(), new File(['%PDF-1.4'], 'policy.pdf', { type: 'application/pdf' }))
    await user.click(screen.getByRole('button', { name: 'insurancePdfUpload.parse' }))
    await screen.findByText('insurancePdfUpload.parseSuccess')
    expect(screen.getByText('Ram')).toBeInTheDocument()
    expect(screen.getByText('insurancePdfUpload.vehicleMatched')).toHaveAttribute('data-tone', 'success')
    expect(screen.getByText('VINUNKNOWN0000002')).toBeInTheDocument()
    expect(screen.getByText('insurancePdfUpload.vehicleNotInGarage')).toHaveAttribute('data-tone', 'muted')
  })

  it('a plate match with no name shows the plate, never a generated key (#226)', async () => {
    const user = userEvent.setup()
    postMock.mockResolvedValue({
      data: {
        success: true,
        data: { ...emptyData, provider: 'MAIF' },
        confidence: {},
        vehicles: [
          { vin: 'QABCDEFGH12345678', plate: 'AB-123-CD', matched: true, matched_by: 'plate', vehicle_name: null, premium_share: null, deductible: null },
        ],
        confidence_score: 60, parser_used: 'maif', warnings: [],
      },
    })
    render(<InsurancePDFUpload onDataExtracted={vi.fn()} onClose={vi.fn()} />)
    await user.upload(fileInput(), new File(['%PDF-1.4'], 'policy.pdf', { type: 'application/pdf' }))
    await user.click(screen.getByRole('button', { name: 'insurancePdfUpload.parse' }))
    await screen.findByText('insurancePdfUpload.parseSuccess')
    expect(screen.getByText('AB-123-CD')).toBeInTheDocument()
    expect(screen.queryByText('QABCDEFGH12345678')).not.toBeInTheDocument()
  })

  it('after a parse, "Use This Data" hands the extracted fields back and closes (fails if the apply-to-form wiring breaks)', async () => {
    const user = userEvent.setup()
    const onDataExtracted = vi.fn()
    const onClose = vi.fn()
    postMock.mockResolvedValue({
      data: { success: true, data: { ...emptyData, provider: 'Geico', policy_number: 'POL-9' }, confidence: { provider: 'high' }, vehicles: [], confidence_score: 80, parser_used: 'generic', warnings: [] },
    })
    render(<InsurancePDFUpload onDataExtracted={onDataExtracted} onClose={onClose} />)
    await user.upload(fileInput(), new File(['%PDF-1.4'], 'policy.pdf', { type: 'application/pdf' }))
    await user.click(screen.getByRole('button', { name: 'insurancePdfUpload.parse' }))
    await user.click(await screen.findByRole('button', { name: 'insurancePdfUpload.useThisData' }))
    // The WHOLE parse goes back, so the form can attach the document's vehicles too.
    expect(onDataExtracted).toHaveBeenCalledTimes(1)
    const handed = onDataExtracted.mock.calls[0][0]
    expect(handed.data).toMatchObject({ provider: 'Geico', policy_number: 'POL-9' })
    expect(handed.vehicles).toEqual([])
    expect(onClose).toHaveBeenCalled()
  })
})

describe('InsurancePDFUpload — Europe and photos (#211)', () => {
  const parsed = (over: Record<string, unknown> = {}) => ({
    success: true,
    source: 'text',
    data: { ...emptyData, provider: 'MAIF', policy_type: 'Third Party Extended', no_claims_class: '0.50' },
    confidence: { provider: 'high', no_claims_class: 'high' },
    vehicles: [],
    plates: [],
    coverages: [],
    confidence_score: 80,
    parser_used: 'FrenchInsurance',
    warnings: [],
    ...over,
  })

  it('the picker takes a photo whatever the AI reading setting, and still refuses a text file (the server read is the backend tests\' job)', async () => {
    const user = userEvent.setup({ applyAccept: false })
    render(<InsurancePDFUpload onDataExtracted={vi.fn()} onClose={vi.fn()} />)
    expect(fileInput().accept).toContain('image/heic')
    expect(screen.getByText('insurancePdfUpload.dragDropAny')).toBeInTheDocument()
    await user.upload(fileInput(), new File(['x'], 'avis.jpg', { type: 'image/jpeg' }))
    expect(screen.queryByText('insurancePdfUpload.errorInvalidTypeAny')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'insurancePdfUpload.parse' })).toBeInTheDocument()
    await user.upload(fileInput(), new File(['x'], 'notes.txt', { type: 'text/plain' }))
    expect(screen.getByText('insurancePdfUpload.errorInvalidTypeAny')).toBeInTheDocument()
  })

  it('a photo the server could not read says so, not that it needs AI', async () => {
    const user = userEvent.setup()
    postMock.mockRejectedValue({ response: { status: 422, data: { detail: 'photo_unreadable' } } })
    render(<InsurancePDFUpload onDataExtracted={vi.fn()} onClose={vi.fn()} />)
    await user.upload(fileInput(), new File(['x'], 'avis.jpg', { type: 'image/jpeg' }))
    await user.click(screen.getByRole('button', { name: 'insurancePdfUpload.parse' }))
    expect(await screen.findByText('insurancePdfUpload.photoUnreadable')).toBeInTheDocument()
    expect(screen.queryByText('insurancePdfUpload.scanNeedsAi')).not.toBeInTheDocument()
  })

  it('a photo over the server\'s pixel budget says it is too large, not unreadable', async () => {
    const user = userEvent.setup()
    postMock.mockRejectedValue({ response: { status: 422, data: { detail: 'photo_too_large' } } })
    render(<InsurancePDFUpload onDataExtracted={vi.fn()} onClose={vi.fn()} />)
    await user.upload(fileInput(), new File(['x'], 'huge.png', { type: 'image/png' }))
    await user.click(screen.getByRole('button', { name: 'insurancePdfUpload.parse' }))
    expect(await screen.findByText('insurancePdfUpload.photoTooLarge')).toBeInTheDocument()
    expect(screen.queryByText('insurancePdfUpload.photoUnreadable')).not.toBeInTheDocument()
  })

  it('a read that ran out of time says so, not unreadable and not the generic error', async () => {
    const user = userEvent.setup()
    postMock.mockRejectedValue({
      message: 'Request failed with status code 422',
      response: { status: 422, data: { detail: 'read_timed_out' } },
    })
    render(<InsurancePDFUpload onDataExtracted={vi.fn()} onClose={vi.fn()} />)
    await user.upload(fileInput(), new File(['x'], 'policy.pdf', { type: 'application/pdf' }))
    await user.click(screen.getByRole('button', { name: 'insurancePdfUpload.parse' }))
    expect(await screen.findByText('common:errors.readTimedOut')).toBeInTheDocument()
    expect(screen.queryByText('insurancePdfUpload.photoUnreadable')).not.toBeInTheDocument()
    expect(screen.queryByText(/read_timed_out|insurancePdfUpload\.parseAction|httpError/)).not.toBeInTheDocument()
  })

  it('a photo read on the server is labelled as read from the photo, not the PDF', async () => {
    const user = userEvent.setup()
    postMock.mockResolvedValue({ data: parsed() })
    render(<InsurancePDFUpload onDataExtracted={vi.fn()} onClose={vi.fn()} />)
    await user.upload(fileInput(), new File(['x'], 'avis.jpg', { type: 'image/jpeg' }))
    await user.click(screen.getByRole('button', { name: 'insurancePdfUpload.parse' }))
    await screen.findByText('insurancePdfUpload.parseSuccess')
    expect(screen.getByText('insurancePdfUpload.readFromPhoto')).toHaveAttribute('data-tone', 'muted')
    expect(screen.queryByText('insurancePdfUpload.readFromPdf')).not.toBeInTheDocument()
  })

  it('says what to do when the reader answers that no vision model is configured', async () => {
    const user = userEvent.setup()
    postMock.mockRejectedValue({ response: { status: 409, data: { detail: 'ai_reading_not_configured' } } })
    render(<InsurancePDFUpload onDataExtracted={vi.fn()} onClose={vi.fn()} />)
    await user.upload(fileInput(), new File(['%PDF-1.4'], 'scan.pdf', { type: 'application/pdf' }))
    await user.click(screen.getByRole('button', { name: 'insurancePdfUpload.parse' }))
    expect(await screen.findByText('insurancePdfUpload.scanNeedsAi')).toBeInTheDocument()
  })

  it('asks before a scan goes to a vision model outside the network, and retries with consent', async () => {
    const user = userEvent.setup()
    postMock
      .mockRejectedValueOnce({
        response: { status: 409, data: { detail: { code: 'vision_consent_required', host: 'openrouter.ai', endpoint: 'ep-openrouter' } } },
      })
      .mockResolvedValueOnce({
        data: { success: true, source: 'llm', data: { ...emptyData, provider: 'MAIF' }, confidence: {}, vehicles: [], confidence_score: 60, parser_used: 'vision:llava', warnings: [] },
      })
    render(<InsurancePDFUpload onDataExtracted={vi.fn()} onClose={vi.fn()} />)
    await user.upload(fileInput(), new File(['%PDF-1.4'], 'scan.pdf', { type: 'application/pdf' }))
    await user.click(screen.getByRole('button', { name: 'insurancePdfUpload.parse' }))

    const dialog = await screen.findByRole('alertdialog')
    expect(dialog).toHaveTextContent('openrouter.ai')
    expect(postMock).toHaveBeenCalledTimes(1)

    await user.click(screen.getByRole('button', { name: 'visionConsent.send' }))
    await screen.findByText('MAIF')
    expect(postMock).toHaveBeenCalledTimes(2)
    const [, , opts] = postMock.mock.calls[1] as [string, FormData, Record<string, unknown>]
    expect(opts).toEqual({
      headers: { 'Content-Type': 'multipart/form-data' },
      params: { approved_endpoint: 'ep-openrouter' },
    })
  })

  it('a consent asked for one file can never send a file picked while it was pending', async () => {
    // The first parse is still out when the person picks another file. Its
    // consent answer then lands: it was for the first file, so it's dropped.
    const user = userEvent.setup()
    let answerFirst: (reason: unknown) => void = () => {}
    postMock.mockImplementationOnce(
      () => new Promise((_resolve, reject) => { answerFirst = reject })
    )
    render(<InsurancePDFUpload onDataExtracted={vi.fn()} onClose={vi.fn()} />)
    const first = new File(['%PDF-1.4 first'], 'first.pdf', { type: 'application/pdf' })
    const second = new File(['%PDF-1.4 second'], 'second.pdf', { type: 'application/pdf' })
    await user.upload(fileInput(), first)
    await user.click(screen.getByRole('button', { name: 'insurancePdfUpload.parse' }))
    await user.upload(fileInput(), second)

    answerFirst({
      response: { status: 409, data: { detail: { code: 'vision_consent_required', host: 'openrouter.ai', endpoint: 'ep-openrouter' } } },
    })
    await screen.findByRole('button', { name: 'insurancePdfUpload.parse' })

    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'visionConsent.send' })).not.toBeInTheDocument()
    // Nothing went out with consent attached, the second file least of all.
    const consented = postMock.mock.calls.filter(
      ([, , opts]) => (opts as { params?: unknown } | undefined)?.params !== undefined
    )
    expect(consented).toEqual([])
  })

  it('confirming sends the file the consent was asked for', async () => {
    const user = userEvent.setup()
    postMock
      .mockRejectedValueOnce({
        response: { status: 409, data: { detail: { code: 'vision_consent_required', host: 'openrouter.ai', endpoint: 'ep-openrouter' } } },
      })
      .mockResolvedValueOnce({
        data: { success: true, source: 'llm', data: { ...emptyData, provider: 'MAIF' }, confidence: {}, vehicles: [], confidence_score: 60, parser_used: 'vision:llava', warnings: [] },
      })
    render(<InsurancePDFUpload onDataExtracted={vi.fn()} onClose={vi.fn()} />)
    const scan = new File(['%PDF-1.4 scan'], 'scan.pdf', { type: 'application/pdf' })
    await user.upload(fileInput(), scan)
    await user.click(screen.getByRole('button', { name: 'insurancePdfUpload.parse' }))
    await screen.findByRole('alertdialog')
    await user.click(screen.getByRole('button', { name: 'visionConsent.send' }))
    await screen.findByText('MAIF')

    const [, sent, opts] = postMock.mock.calls[1] as [string, FormData, Record<string, unknown>]
    expect(sent.get('file')).toBe(scan)
    expect(opts).toMatchObject({ params: { approved_endpoint: 'ep-openrouter' } })
  })

  it('cancelling the consent question sends nothing more', async () => {
    const user = userEvent.setup()
    postMock.mockRejectedValueOnce({
      response: { status: 409, data: { detail: { code: 'vision_consent_required', host: 'openrouter.ai', endpoint: 'ep-openrouter' } } },
    })
    render(<InsurancePDFUpload onDataExtracted={vi.fn()} onClose={vi.fn()} />)
    await user.upload(fileInput(), new File(['%PDF-1.4'], 'scan.pdf', { type: 'application/pdf' }))
    await user.click(screen.getByRole('button', { name: 'insurancePdfUpload.parse' }))
    await screen.findByRole('alertdialog')
    await user.click(screen.getByRole('button', { name: 'visionConsent.cancel' }))
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
    expect(postMock).toHaveBeenCalledTimes(1)
  })

  it('shows the no-claims class, where the document was read from, and a vehicle matched by its plate', async () => {
    const user = userEvent.setup()
    postMock.mockResolvedValue({
      data: parsed({
        source: 'llm',
        plates: ['AB-123-CD', 'EF-456-GH'],
        vehicles: [
          { vin: 'RAMVIN00000000001', plate: 'AB-123-CD', matched: true, matched_by: 'plate', vehicle_name: 'Zoe', premium_share: null, deductible: '300', no_claims_class: '0.50', coverages: [] },
          { vin: null, plate: 'EF-456-GH', matched: false, matched_by: 'plate', vehicle_name: null, premium_share: null, deductible: null, no_claims_class: null, coverages: [] },
        ],
      }),
    })
    render(<InsurancePDFUpload onDataExtracted={vi.fn()} onClose={vi.fn()} />)
    await user.upload(fileInput(), new File(['%PDF-1.4'], 'avis.pdf', { type: 'application/pdf' }))
    await user.click(screen.getByRole('button', { name: 'insurancePdfUpload.parse' }))
    await screen.findByText('insurancePdfUpload.parseSuccess')
    expect(screen.getByText('insuranceFields.noClaimsClass:')).toBeInTheDocument()
    expect(screen.getByText('0.50')).toBeInTheDocument()
    expect(screen.getByText('insurancePdfUpload.readByAi')).toHaveAttribute('data-tone', 'accent')
    expect(screen.getByText('Zoe')).toBeInTheDocument()
    expect(screen.getByText('insurancePdfUpload.vehicleMatchedByPlate')).toBeInTheDocument()
    expect(screen.getByText('EF-456-GH')).toBeInTheDocument()
    expect(screen.getByText('insurancePdfUpload.vehicleNotInGarage')).toBeInTheDocument()
  })

  it('a value the vision model gave that the validators refused is marked rejected', async () => {
    const user = userEvent.setup()
    postMock.mockResolvedValue({
      data: parsed({ confidence: { provider: 'high', policy_type: 'rejected' } }),
    })
    render(<InsurancePDFUpload onDataExtracted={vi.fn()} onClose={vi.fn()} />)
    await user.upload(fileInput(), new File(['%PDF-1.4'], 'avis.pdf', { type: 'application/pdf' }))
    await user.click(screen.getByRole('button', { name: 'insurancePdfUpload.parse' }))
    await screen.findByText('insurancePdfUpload.parseSuccess')
    expect(screen.getByText('insurancePdfUpload.confidenceRejected')).toHaveAttribute('data-tone', 'danger')
    expect(screen.getByText('insurancePdfUpload.readFromPdf')).toBeInTheDocument()
  })
})

describe('InsurancePDFUpload as a dialog', () => {
  let root: HTMLElement
  beforeEach(() => {
    root = document.body.appendChild(document.createElement('div'))
    root.id = 'root'
  })
  afterEach(() => root.remove())

  it('is a named dialog outside #root', () => {
    render(<InsurancePDFUpload onDataExtracted={vi.fn()} onClose={vi.fn()} />, { container: root })
    const dialog = screen.getByRole('dialog', { name: 'insurancePdfUpload.title' })
    expect(root.contains(dialog)).toBe(false)
  })
})

describe('InsurancePDFUpload mid-parse', () => {
  // Pick A, parse, pick B while A is out: A's answer is about a file that's
  // gone, so it never shows under B's name or fills the form from A.
  const parseThenRepick = async (): Promise<{ answer: (outcome: { ok: unknown } | { err: unknown }) => void }> => {
    let settle: (outcome: { ok: unknown } | { err: unknown }) => void = () => {}
    postMock.mockReturnValueOnce(
      new Promise((resolve, reject) => {
        settle = (outcome) => ('ok' in outcome ? resolve(outcome.ok) : reject(outcome.err))
      })
    )
    const user = userEvent.setup()
    render(<InsurancePDFUpload onDataExtracted={vi.fn()} onClose={vi.fn()} />)
    await user.upload(fileInput(), new File(['x'], 'avis.jpg', { type: 'image/jpeg' }))
    await user.click(screen.getByRole('button', { name: 'insurancePdfUpload.parse' }))
    await vi.waitFor(() => expect(postMock).toHaveBeenCalledTimes(1))
    fireEvent.change(fileInput(), {
      target: { files: [new File(['%PDF-1.4'], 'policy.pdf', { type: 'application/pdf' })] },
    })
    return { answer: settle }
  }

  it("a result for a file that's no longer picked is dropped", async () => {
    const { answer } = await parseThenRepick()
    answer({ ok: { data: { success: true, source: 'text', data: { ...emptyData, provider: 'Old Insurer' }, confidence: {}, vehicles: [], confidence_score: 0, parser_used: 'generic', warnings: [] } } })

    // The parse button comes back for the new pick once the old request is done.
    expect(await screen.findByRole('button', { name: 'insurancePdfUpload.parse' })).toBeEnabled()
    expect(screen.getByText('policy.pdf')).toBeInTheDocument()
    expect(screen.queryByText('insurancePdfUpload.parseSuccess')).not.toBeInTheDocument()
    expect(screen.queryByText('Old Insurer')).not.toBeInTheDocument()
  })

  it("an error for a file that's no longer picked is dropped", async () => {
    const { answer } = await parseThenRepick()
    answer({ err: { isAxiosError: true, response: { status: 422, data: { detail: 'photo_unreadable' } } } })

    expect(await screen.findByRole('button', { name: 'insurancePdfUpload.parse' })).toBeEnabled()
    expect(screen.getByText('policy.pdf')).toBeInTheDocument()
    expect(screen.queryByText('insurancePdfUpload.photoUnreadable')).not.toBeInTheDocument()
  })

  it('Escape and the close X leave it open while the parse runs', async () => {
    let finish: (value: unknown) => void = () => {}
    postMock.mockReturnValueOnce(new Promise((resolve) => { finish = resolve }))
    const user = userEvent.setup()
    const onClose = vi.fn()
    render(<InsurancePDFUpload onDataExtracted={vi.fn()} onClose={onClose} />)
    await user.upload(fileInput(), new File(['%PDF-1.4'], 'policy.pdf', { type: 'application/pdf' }))
    await user.click(screen.getByRole('button', { name: 'insurancePdfUpload.parse' }))
    await vi.waitFor(() => expect(postMock).toHaveBeenCalledTimes(1))

    fireEvent.keyDown(document.activeElement ?? document.body, { key: 'Escape' })
    fireEvent.click(screen.getByRole('button', { name: 'common:close' }))
    expect(onClose).not.toHaveBeenCalled()

    finish({ data: { success: true, data: emptyData, confidence: {}, vehicles: [], confidence_score: 0, parser_used: 'generic', warnings: [] } })
    expect(await screen.findByText('insurancePdfUpload.parseSuccess')).toBeInTheDocument()
    fireEvent.keyDown(document.activeElement ?? document.body, { key: 'Escape' })
    expect(onClose).toHaveBeenCalledTimes(1)
  })
})
