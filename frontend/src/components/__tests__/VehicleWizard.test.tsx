import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import type { ReactNode } from 'react'
import userEvent from '@testing-library/user-event'
import { render, screen, fireEvent, waitFor } from '../../__tests__/test-utils'
import VehicleWizard from '../VehicleWizard'
import { FUEL_TYPE_VALUES } from '../../constants/fuel'
import type { VINDecodeResponse } from '../../types/vin'
import { toast } from 'sonner'

// VIN decode/validate/duplicate-check network calls — mocked so the wizard's
// VINInput child never hits the real API.
vi.mock('@/services/vinService', () => ({
  vinService: {
    validate: vi.fn().mockResolvedValue({ valid: true, vin: '1HGCM82633A004352' }),
    decode: vi.fn(),
    decodeVersion: vi.fn(),
    exists: vi.fn().mockResolvedValue(false),
    providers: vi.fn().mockResolvedValue({ available: ['nhtsa'], preferred: 'nhtsa' }),
  },
}))

// The wizard's review step formats the purchase price via useCurrencyPreference(),
// which reads the signed-in user through useAuth(). The shared test render has no
// AuthProvider, so stub the context module out.
vi.mock('../../contexts/AuthContext', () => ({
  useAuth: () => ({ user: null }),
}))

// Not exercised by these tests (only hit on final submit), but the module is
// imported at the top of VehicleWizard.tsx.
vi.mock('../../services/vehicleService', () => ({
  default: {
    create: vi.fn(),
    uploadPhoto: vi.fn(),
    setMainPhoto: vi.fn(),
  },
}))

const publicSettings = vi.hoisted(() => ({ values: {} as Record<string, string> }))
vi.mock('../../hooks/queries/usePublicSettings', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../hooks/queries/usePublicSettings')>()),
  usePublicSettings: () => publicSettings.values,
}))

// The global mock hands back the bare key, so a toast's file names and reasons
// never show. A test that checks them turns `interpolate` on.
const i18nMock = vi.hoisted(() => ({ interpolate: false }))
vi.mock('react-i18next', () => {
  const t = (key: string, options?: Record<string, unknown>): string =>
    i18nMock.interpolate && options ? `${key} ${JSON.stringify(options)}` : key
  const i18n = { language: 'en', changeLanguage: (): Promise<void> => Promise.resolve() }
  return {
    useTranslation: () => ({ t, i18n }),
    Trans: ({ children }: { children: ReactNode }) => children,
    initReactI18next: { type: '3rdParty', init: () => {} },
  }
})

// A test that serves a cap mustn't hand it to the next one.
beforeEach(() => {
  publicSettings.values = {}
  i18nMock.interpolate = false
  // A queued Once outlives a test that bails early, and the next test eats it.
  // clearAllMocks keeps the queue, so these get a full reset.
  vi.mocked(vehicleService.uploadPhoto).mockReset()
  vi.mocked(vehicleService.setMainPhoto).mockReset()
  vi.mocked(registrationCertificateService.parse).mockReset()
  vi.mocked(visionConsentAsk).mockReset()
  vi.mocked(vinService.decode).mockReset()
})

import { vinService } from '@/services/vinService'

const mockedVinService = vi.mocked(vinService)
const TEST_VIN = '1HGCM82633A004352'

function renderAndEnterVin(): void {
  render(<VehicleWizard onClose={vi.fn()} />)

  const vinInput = screen.getByPlaceholderText('vinInput.placeholder')
  fireEvent.change(vinInput, { target: { value: TEST_VIN } })
}

async function goToStep2(): Promise<void> {
  renderAndEnterVin()

  const nextButton = await screen.findByRole('button', { name: 'wizard.next' })
  await waitFor(() => expect(nextButton).not.toBeDisabled())
  fireEvent.click(nextButton)

  await screen.findByLabelText('wizard.fuelType')
}

async function decodeWithEngine(engine: VINDecodeResponse['engine']): Promise<void> {
  mockedVinService.decode.mockResolvedValue({
    vin: TEST_VIN,
    year: 2020,
    make: 'Ford',
    model: 'Escape',
    engine,
  })

  renderAndEnterVin()

  const decodeButton = await screen.findByRole('button', { name: 'vinInput.decode' })
  await waitFor(() => expect(decodeButton).not.toBeDisabled())
  fireEvent.click(decodeButton)

  await waitFor(() => expect(mockedVinService.decode.mock.calls[0]?.[0]).toBe(TEST_VIN))

  const nextButton = await screen.findByRole('button', { name: 'wizard.next' })
  fireEvent.click(nextButton)

  await screen.findByLabelText('wizard.fuelType')
}

describe('VehicleWizard — canonical fuel-type select', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockedVinService.validate.mockResolvedValue({ valid: true, vin: TEST_VIN })
    mockedVinService.exists.mockResolvedValue(false)
  })

  it('renders a select with the empty option plus all 10 canonical fuel types', async () => {
    await goToStep2()

    const select = screen.getByLabelText('wizard.fuelType') as HTMLSelectElement
    const options = Array.from(select.options)

    expect(options).toHaveLength(FUEL_TYPE_VALUES.length + 1)
    expect(options[0].value).toBe('')

    FUEL_TYPE_VALUES.forEach((value, index) => {
      const option = options[index + 1]
      expect(option.value).toBe(value)
      // The option label is rendered via t(`forms:fuel.fuelTypes.${value}`);
      // under the vitest i18n mock (t: key => key) that resolves to the key.
      expect(option.textContent).toBe(`forms:fuel.fuelTypes.${value}`)
    })
  })

  it('prefills fuel_type from the NHTSA-normalized value, not the raw string', async () => {
    await decodeWithEngine({
      displacement_l: '2.0',
      cylinders: 4,
      fuel_type: 'Gasoline/E85 (dual fuel)',
      fuel_type_normalized: 'e85',
    })

    const select = screen.getByLabelText('wizard.fuelType') as HTMLSelectElement
    expect(select.value).toBe('e85')
  })

  it('falls back to the empty selection when NHTSA normalization failed', async () => {
    await decodeWithEngine({
      displacement_l: '2.0',
      cylinders: 4,
      fuel_type: 'Not Applicable',
      fuel_type_normalized: null,
    })

    const select = screen.getByLabelText('wizard.fuelType') as HTMLSelectElement
    expect(select.value).toBe('')
  })

  it('renders as a Drawer with the step-progress subtitle and closes', () => {
    const onClose = vi.fn()
    render(<VehicleWizard onClose={onClose} />)

    // Drawer shell.
    expect(screen.getByRole('dialog')).toBeInTheDocument()
    // First body row: the "Step X of 4" progress subtitle (key under the i18n mock).
    expect(screen.getByText('wizard.misc.stepProgress')).toBeInTheDocument()
    // The Drawer's built-in close button (aria-label = common:close) fires onClose.
    fireEvent.click(screen.getByRole('button', { name: 'common:close' }))
    expect(onClose).toHaveBeenCalled()
  })

  it('advances to step 2 via the Next button lifted into the Drawer footer', async () => {
    renderAndEnterVin()

    const nextButton = await screen.findByRole('button', { name: 'wizard.next' })
    // Prove the control lives in the Drawer's <footer> slot, not the body.
    expect(nextButton.closest('footer')).not.toBeNull()

    await waitFor(() => expect(nextButton).not.toBeDisabled())
    fireEvent.click(nextButton)
    // Step 2 heading proves the footer click advanced the wizard.
    expect(await screen.findByText('edit.vehicleDetails')).toBeInTheDocument()
  })
})

describe('VehicleWizard — duplicate-VIN warning (issue #69)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockedVinService.validate.mockResolvedValue({ valid: true, vin: TEST_VIN })
  })

  it('warns as soon as a complete VIN matches an existing vehicle', async () => {
    mockedVinService.exists.mockResolvedValue(true)
    renderAndEnterVin()

    expect(await screen.findByText('vinInput.alreadyExists')).toBeInTheDocument()
    expect(mockedVinService.exists).toHaveBeenCalledWith(TEST_VIN)
  })
})

describe('VehicleWizard: every label names its control', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockedVinService.validate.mockResolvedValue({ valid: true, vin: TEST_VIN })
    mockedVinService.exists.mockResolvedValue(false)
  })

  // Label (the i18n key under the test mock) -> the RHF field its control registers.
  const STEP_2_FIELDS: Array<[string | RegExp, string]> = [
    [/^wizard\.nickname/, 'nickname'],
    [/^edit\.vehicleType/, 'vehicle_type'],
    ['wizard.year', 'year'],
    ['wizard.make', 'make'],
    ['wizard.model', 'model'],
    ['wizard.color', 'color'],
    ['edit.licensePlate', 'license_plate'],
    ['edit.purchaseDate', 'purchase_date'],
    ['edit.purchasePrice', 'purchase_price'],
    ['wizard.trim', 'trim'],
    ['edit.bodyClass', 'body_class'],
    ['edit.driveType', 'drive_type'],
    ['edit.doors', 'doors'],
    ['edit.displacement', 'displacement_l'],
    ['edit.cylinders', 'cylinders'],
    ['wizard.fuelType', 'fuel_type'],
    ['edit.transmissionType', 'transmission_type'],
    ['edit.transmissionSpeeds', 'transmission_speeds'],
  ]

  it.each(STEP_2_FIELDS)('step 2: %s resolves to the %s control', async (label, field) => {
    await goToStep2()
    expect(screen.getByLabelText(label)).toHaveAttribute('name', field)
  })

  it('the four number fields are the NumberInputs, found by their labels', async () => {
    await goToStep2()
    for (const label of ['wizard.year', 'edit.purchasePrice', 'edit.doors', 'edit.cylinders']) {
      expect(screen.getByLabelText(label)).toHaveAttribute('inputMode', 'decimal')
    }
  })

  it('step 3: the photo picker is labelled', async () => {
    await goToStep2()
    fireEvent.change(screen.getByLabelText(/^wizard\.nickname/), { target: { value: 'Tow rig' } })
    fireEvent.click(screen.getByRole('button', { name: 'wizard.next' }))
    expect(await screen.findByLabelText('wizard.misc.uploadPhotos')).toHaveAttribute('type', 'file')
  })
})

describe('VehicleWizard: unreadable text in the year (#332)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockedVinService.validate.mockResolvedValue({ valid: true, vin: TEST_VIN })
    mockedVinService.exists.mockResolvedValue(false)
  })

  it('★ a decode that brings no year still names the vehicle instead of throwing', async () => {
    mockedVinService.decode.mockResolvedValue({ vin: TEST_VIN, year: null, make: 'Ford', model: 'Escape' } as never)
    await goToStep2()
    fireEvent.change(screen.getByLabelText('wizard.year'), { target: { value: 'abc' } })
    fireEvent.click(screen.getByRole('button', { name: 'wizard.misc.previous' }))

    const decodeButton = await screen.findByRole('button', { name: 'vinInput.decode' })
    await waitFor(() => expect(decodeButton).not.toBeDisabled())
    fireEvent.click(decodeButton)
    await waitFor(() => expect(mockedVinService.decode).toHaveBeenCalled())
    fireEvent.click(await screen.findByRole('button', { name: 'wizard.next' }))

    expect(await screen.findByPlaceholderText('wizard.misc.nicknamePlaceholder')).toHaveValue('Ford Escape')
  })
})

// The certificate import (#211): its hook reads the public settings through
// react-query, which the shared render does not provide; the service is the
// seam the wizard talks to.
vi.mock('@/hooks/queries/useAiDocumentReading', () => ({
  useAiDocumentReading: () => ({ enabled: false, isLoading: false }),
}))
vi.mock('../../services/registrationCertificateService', () => {
  // One object behind both exports: the wizard imports the default, the
  // import component the named one, and the test programs `parse` once.
  const service = {
    parse: vi.fn(),
    importForVehicle: vi.fn(),
  }
  return {
  default: service,
  registrationCertificateService: service,
  AI_READING_NOT_CONFIGURED: 'ai_reading_not_configured',
  CERTIFICATE_ACCEPT: 'application/pdf',
  CERTIFICATE_MIME_TYPES: ['application/pdf'],
  CERTIFICATE_MAX_BYTES: 25 * 1024 * 1024,
  isAiNotConfigured: () => false,
  visionConsentAsk: vi.fn(() => null),
  isPdf: (file: File) => file.type === 'application/pdf',
  }
})

import registrationCertificateService, { visionConsentAsk } from '../../services/registrationCertificateService'
import vehicleService from '../../services/vehicleService'

describe('VehicleWizard — registration certificate (#211)', () => {
  const CERTIFICATE_VIN = 'VF1RFB00X56123456'
  const PARSE = {
    source: 'text',
    country: 'FR',
    confidence: 100,
    fields: { vin: CERTIFICATE_VIN, plate: 'AB-123-CD', taxes: {} },
    field_confidence: {},
    vehicle_patch: {
      vin: CERTIFICATE_VIN,
      license_plate: 'AB-123-CD',
      first_registration_date: '2023-03-12',
      make: 'RENAULT',
      model: 'CLIO',
      fuel_type: 'gasoline',
      vehicle_type: 'Car',
      registration_country: 'FR',
      power_kw: 74,
      fiscal_power: 5,
    },
    inspection_due_date: '2026-02-10',
    suggested_tax_records: [{ code: 'Y.1', tax_type: 'registration_tax', amount: '162.50', date: '2023-03-12' }],
    warnings: [],
    model: null,
    pages: 0,
  }

  it('fills the VIN and the step-2 fields from the certificate and moves on', async () => {
    vi.mocked(registrationCertificateService.parse).mockResolvedValue(PARSE as never)
    render(<VehicleWizard onClose={vi.fn()} />)

    const file = new File(['%PDF-1.4'], 'carte-grise.pdf', { type: 'application/pdf' })
    fireEvent.change(screen.getByTestId('registration-certificate-file'), { target: { files: [file] } })
    fireEvent.click(screen.getByRole('button', { name: 'registrationImport.read' }))

    // Step 2 opens with the notice to check the values (shown, and in the status region)…
    expect(await screen.findAllByText('registrationImport.checkFields')).toHaveLength(2)
    // …and the certificate's values in the form, still editable.
    expect(screen.getByPlaceholderText('wizard.misc.licensePlatePlaceholder')).toHaveValue('AB-123-CD')
    expect(screen.getByPlaceholderText('wizard.misc.nicknamePlaceholder')).toHaveValue('2023 RENAULT CLIO')
    expect(screen.getByLabelText('wizard.fuelType')).toHaveValue('gasoline')
    // No country resolves here (no account, no instance default): the hint is absent.
    expect(registrationCertificateService.parse).toHaveBeenCalledWith(file, undefined, null)
  })

  it('★ a certificate fills the year over unreadable text in it (#332)', async () => {
    vi.mocked(registrationCertificateService.parse).mockResolvedValue(PARSE as never)
    await goToStep2()
    fireEvent.change(screen.getByLabelText('wizard.year'), { target: { value: 'abc' } })
    fireEvent.click(screen.getByRole('button', { name: 'wizard.misc.previous' }))

    const file = new File(['%PDF-1.4'], 'carte-grise.pdf', { type: 'application/pdf' })
    fireEvent.change(screen.getByTestId('registration-certificate-file'), { target: { files: [file] } })
    fireEvent.click(screen.getByRole('button', { name: 'registrationImport.read' }))

    expect(await screen.findAllByText('registrationImport.checkFields')).toHaveLength(2)
    expect(screen.getByPlaceholderText('wizard.misc.nicknamePlaceholder')).toHaveValue('2023 RENAULT CLIO')
  })

  it('says to check the fields in a status region that was there before step 2', async () => {
    vi.mocked(registrationCertificateService.parse).mockResolvedValue(PARSE as never)
    render(<VehicleWizard onClose={vi.fn()} />)
    // Step 2's notice mounts with its text, so the wizard reads it out through
    // its own region, there and empty from step 1.
    const status = screen.getByTestId('wizard-certificate-status')
    expect(status).toHaveAttribute('role', 'status')
    expect(status).toBeEmptyDOMElement()

    const file = new File(['%PDF-1.4'], 'carte-grise.pdf', { type: 'application/pdf' })
    fireEvent.change(screen.getByTestId('registration-certificate-file'), { target: { files: [file] } })
    fireEvent.click(screen.getByRole('button', { name: 'registrationImport.read' }))

    await waitFor(() => expect(status).toHaveTextContent('registrationImport.checkFields'))
    expect(screen.getByTestId('wizard-certificate-status')).toBe(status)
    // Said once: the visible notice isn't a region of its own.
    const shown = screen.getAllByText('registrationImport.checkFields').filter((el) => !status.contains(el))
    expect(shown).toHaveLength(1)
    expect(shown[0].closest('[role="status"]')).toBeNull()

    // Back to step 1 the notice goes, and the region empties.
    fireEvent.click(screen.getByRole('button', { name: 'wizard.misc.previous' }))
    expect(screen.getByTestId('wizard-certificate-status')).toBe(status)
    expect(status).toBeEmptyDOMElement()
  })

  it('files the certificate with the parse token and only the ticked taxes (B5)', async () => {
    vi.mocked(registrationCertificateService.parse).mockResolvedValue({
      ...PARSE,
      parse_token: 'tok-1',
      suggested_tax_records: [
        { code: 'Y.1', tax_type: 'registration_tax', amount: '162.50', date: '2023-03-12' },
        { code: 'Y.3', tax_type: 'co2_malus', amount: '50.00', date: '2023-03-12' },
      ],
    } as never)
    vi.mocked(vehicleService.create).mockResolvedValue({ vin: CERTIFICATE_VIN } as never)
    vi.mocked(registrationCertificateService.importForVehicle).mockResolvedValue({} as never)
    render(<VehicleWizard onClose={vi.fn()} />)

    const file = new File(['%PDF-1.4'], 'carte-grise.pdf', { type: 'application/pdf' })
    fireEvent.change(screen.getByTestId('registration-certificate-file'), { target: { files: [file] } })
    fireEvent.click(screen.getByRole('button', { name: 'registrationImport.read' }))
    await screen.findAllByText('registrationImport.checkFields')

    fireEvent.click(screen.getByRole('button', { name: 'wizard.next' }))
    await screen.findByLabelText('wizard.misc.uploadPhotos')
    fireEvent.click(screen.getByRole('button', { name: 'wizard.next' }))
    const review = await screen.findByTestId('wizard-certificate-review')
    const boxes = review.querySelectorAll('input[type="checkbox"]')
    expect(boxes).toHaveLength(2)
    fireEvent.click(boxes[0]) // untick Y.1
    fireEvent.click(screen.getByRole('button', { name: /wizard\.misc\.createVehicle/ }))

    await waitFor(() => expect(registrationCertificateService.importForVehicle).toHaveBeenCalled())
    expect(registrationCertificateService.importForVehicle).toHaveBeenCalledWith(CERTIFICATE_VIN, file, {
      parseToken: 'tok-1',
      approvedEndpoint: null,
      taxCodes: ['Y.3'],
    })
  })

  it('forwards the consent given at the read to the import (FB-7)', async () => {
    // The read went to a model outside the network after a yes. Should the
    // import read the file again (an expired token), it must not ask again
    // with nobody left to answer: the wizard's toast would be all that shows.
    vi.mocked(visionConsentAsk).mockReturnValueOnce({ host: 'openrouter.ai', endpoint: 'ep-openrouter' })
    vi.mocked(registrationCertificateService.parse)
      .mockRejectedValueOnce(new Error('409'))
      .mockResolvedValueOnce({ ...PARSE, parse_token: 'tok-2' } as never)
    vi.mocked(vehicleService.create).mockResolvedValue({ vin: CERTIFICATE_VIN } as never)
    vi.mocked(registrationCertificateService.importForVehicle).mockResolvedValue({} as never)
    render(<VehicleWizard onClose={vi.fn()} />)

    const file = new File(['%PDF-1.4'], 'carte-grise.pdf', { type: 'application/pdf' })
    fireEvent.change(screen.getByTestId('registration-certificate-file'), { target: { files: [file] } })
    fireEvent.click(screen.getByRole('button', { name: 'registrationImport.read' }))
    fireEvent.click(await screen.findByRole('button', { name: 'visionConsent.send' }))
    await screen.findAllByText('registrationImport.checkFields')
    expect(registrationCertificateService.parse).toHaveBeenLastCalledWith(file, undefined, 'ep-openrouter')

    fireEvent.click(screen.getByRole('button', { name: 'wizard.next' }))
    await screen.findByLabelText('wizard.misc.uploadPhotos')
    fireEvent.click(screen.getByRole('button', { name: 'wizard.next' }))
    await screen.findByTestId('wizard-certificate-review')
    fireEvent.click(screen.getByRole('button', { name: /wizard\.misc\.createVehicle/ }))

    await waitFor(() => expect(registrationCertificateService.importForVehicle).toHaveBeenCalled())
    expect(registrationCertificateService.importForVehicle).toHaveBeenCalledWith(
      CERTIFICATE_VIN,
      file,
      expect.objectContaining({ parseToken: 'tok-2', approvedEndpoint: 'ep-openrouter' }),
    )
  })
})

describe('VehicleWizard: filing the certificate after the vehicle exists', () => {
  const VIN = 'VF1RFB00X56123457'
  const PARSE = {
    source: 'llm',
    country: 'FR',
    confidence: 90,
    fields: { vin: VIN, taxes: {} },
    field_confidence: {},
    vehicle_patch: { vin: VIN, make: 'RENAULT', model: 'CLIO', vehicle_type: 'Car' },
    inspection_due_date: null,
    suggested_tax_records: [],
    warnings: [],
    model: 'llava',
    pages: 1,
    parse_token: 'tok-3',
  }

  async function createWithImportFailing(failure: unknown, photos: File[] = []): Promise<ReturnType<typeof vi.fn>> {
    vi.mocked(registrationCertificateService.parse).mockResolvedValue(PARSE as never)
    vi.mocked(vehicleService.create).mockResolvedValue({ vin: VIN } as never)
    vi.mocked(registrationCertificateService.importForVehicle).mockRejectedValue(failure)
    const onSuccess = vi.fn()
    render(<VehicleWizard onClose={vi.fn()} onSuccess={onSuccess} />)

    const file = new File(['%PDF-1.4'], 'carte-grise.pdf', { type: 'application/pdf' })
    fireEvent.change(screen.getByTestId('registration-certificate-file'), { target: { files: [file] } })
    fireEvent.click(screen.getByRole('button', { name: 'registrationImport.read' }))
    await screen.findAllByText('registrationImport.checkFields')
    fireEvent.click(screen.getByRole('button', { name: 'wizard.next' }))
    const photoInput = await screen.findByLabelText('wizard.misc.uploadPhotos')
    if (photos.length > 0) fireEvent.change(photoInput, { target: { files: photos } })
    fireEvent.click(screen.getByRole('button', { name: 'wizard.next' }))
    await screen.findByTestId('wizard-certificate-review')
    fireEvent.click(screen.getByRole('button', { name: /wizard\.misc\.createVehicle/ }))
    await waitFor(() => expect(onSuccess).toHaveBeenCalledWith(VIN))
    return onSuccess
  }

  it('a re-read that ran out of time says so, and that the vehicle exists', async () => {
    const warning = vi.spyOn(toast, 'warning').mockImplementation(() => 0)
    await createWithImportFailing({
      message: 'Request failed with status code 422',
      response: { status: 422, data: { detail: 'read_timed_out' } },
    })
    expect(warning).toHaveBeenCalledWith('registrationImport.importTimedOutAfterCreate')
    expect(warning).not.toHaveBeenCalledWith('registrationImport.importFailedAfterCreate')
    warning.mockRestore()
  })

  it('any other failure keeps the plain filing warning', async () => {
    const warning = vi.spyOn(toast, 'warning').mockImplementation(() => 0)
    await createWithImportFailing({ message: 'Network Error' })
    expect(warning).toHaveBeenCalledWith('registrationImport.importFailedAfterCreate')
    warning.mockRestore()
  })

  it('a certificate and a photo that both fail are one warning, the certificate first', async () => {
    i18nMock.interpolate = true
    const warning = vi.spyOn(toast, 'warning').mockImplementation(() => 0)
    vi.mocked(vehicleService.uploadPhoto).mockRejectedValueOnce({
      isAxiosError: true,
      message: 'Request failed with status code 413',
      response: { status: 413, data: { detail: 'File size exceeds maximum of 10.0MB' } },
    })
    await createWithImportFailing({ message: 'Network Error' }, [new File(['x'], 'front.jpg', { type: 'image/jpeg' })])

    // Two stacked, and the photo one covered the certificate one.
    expect(warning).toHaveBeenCalledTimes(1)
    expect(warning).toHaveBeenCalledWith('wizard.misc.addedWithProblems', {
      description: [
        'registrationImport.importFailedAfterCreate',
        `wizard.misc.photoNotUploadedDetail ${JSON.stringify({ name: 'front.jpg', reason: 'File size exceeds maximum of 10.0MB' })}`,
      ].join('\n'),
    })
    warning.mockRestore()
  })
})

describe('VehicleWizard: No VIN (#226)', () => {
  const Q_KEY = 'QABCDEFGH12345678'

  beforeEach(() => {
    vi.clearAllMocks()
    mockedVinService.validate.mockResolvedValue({ valid: true, vin: TEST_VIN })
    mockedVinService.exists.mockResolvedValue(false)
  })

  function chooseNoVin(): void {
    fireEvent.click(screen.getByRole('tab', { name: 'identifier.noVin' }))
  }

  it('gates step 1 on the identifier unless the type is none', async () => {
    render(<VehicleWizard onClose={vi.fn()} />)
    const next = screen.getByRole('button', { name: 'wizard.next' })
    expect(next).toBeDisabled()

    chooseNoVin()
    expect(screen.queryByPlaceholderText('vinInput.placeholder')).not.toBeInTheDocument()
    expect(screen.getByText('identifier.noVinHelp')).toBeInTheDocument()
    expect(next).toBeDisabled()

    const value = screen.getByLabelText(/^identifier\.valueLabel/)
    fireEvent.change(value, { target: { value: '   ' } })
    expect(next).toBeDisabled()
    fireEvent.change(value, { target: { value: 'BX23S-1' } })
    expect(next).not.toBeDisabled()

    fireEvent.change(value, { target: { value: '' } })
    expect(next).toBeDisabled()
    fireEvent.change(screen.getByLabelText('identifier.typeLabel'), { target: { value: 'none' } })
    expect(screen.queryByLabelText(/^identifier\.valueLabel/)).not.toBeInTheDocument()
    expect(next).not.toBeDisabled()

    // Back to VIN: the 17-character gate is back.
    fireEvent.click(screen.getByRole('tab', { name: 'identifier.hasVin' }))
    expect(screen.getByRole('button', { name: 'wizard.next' })).toBeDisabled()
  })

  it('offers the identifier types a vehicle without a VIN can have', () => {
    render(<VehicleWizard onClose={vi.fn()} />)
    chooseNoVin()
    const select = screen.getByLabelText('identifier.typeLabel') as HTMLSelectElement
    expect(Array.from(select.options).map((o) => o.value)).toEqual(['serial', 'hin', 'chassis', 'asset_tag', 'none'])
    expect(Array.from(select.options).map((o) => o.textContent)).toContain('vehicles:identifier.types.hin')
  })

  it('creates without a vin and uploads the photos under the key the server returns', async () => {
    vi.mocked(vehicleService.create).mockResolvedValue({ vin: Q_KEY } as never)
    vi.mocked(vehicleService.uploadPhoto).mockResolvedValue({ filename: 'a.jpg' } as never)
    vi.mocked(vehicleService.setMainPhoto).mockResolvedValue({} as never)
    const onSuccess = vi.fn()
    render(<VehicleWizard onClose={vi.fn()} onSuccess={onSuccess} />)

    chooseNoVin()
    fireEvent.change(screen.getByLabelText(/^identifier\.valueLabel/), { target: { value: '  BX23S-1 ' } })
    fireEvent.click(screen.getByRole('button', { name: 'wizard.next' }))

    await screen.findByText('edit.vehicleDetails')
    // Equipment types lead the type list when there's no VIN; the type itself is untouched.
    const typeSelect = screen.getByLabelText(/^edit\.vehicleType/) as HTMLSelectElement
    expect(typeSelect.value).toBe('Car')
    expect(Array.from(typeSelect.options).slice(0, 6).map((o) => o.value).sort()).toEqual(
      ['Attachment', 'Equipment', 'Generator', 'Mower', 'SmallEngine', 'Tractor'],
    )
    fireEvent.change(typeSelect, { target: { value: 'Tractor' } })
    fireEvent.change(screen.getByLabelText(/^wizard\.nickname/), { target: { value: 'Kubota' } })
    fireEvent.click(screen.getByRole('button', { name: 'wizard.next' }))

    const photo = new File(['jpg'], 'tractor.jpg', { type: 'image/jpeg' })
    fireEvent.change(await screen.findByLabelText('wizard.misc.uploadPhotos'), { target: { files: [photo] } })
    fireEvent.click(screen.getByRole('button', { name: 'wizard.next' }))

    const review = await screen.findByTestId('wizard-review-identifier')
    expect(review).toHaveTextContent('vehicles:identifier.types.serial')
    expect(review).toHaveTextContent('BX23S-1')
    fireEvent.click(screen.getByRole('button', { name: /wizard\.misc\.createVehicle/ }))

    await waitFor(() => expect(onSuccess).toHaveBeenCalledWith(Q_KEY))
    const payload = vi.mocked(vehicleService.create).mock.calls[0][0]
    expect(payload).not.toHaveProperty('vin')
    expect(payload).toMatchObject({
      identifier_type: 'serial',
      identifier: 'BX23S-1',
      vehicle_type: 'Tractor',
      usage_unit: 'hours',
    })
    expect(vehicleService.uploadPhoto).toHaveBeenCalledWith(Q_KEY, photo)
    expect(vehicleService.setMainPhoto).toHaveBeenCalledWith(Q_KEY, 'a.jpg')
  })

  async function toPhotoStep(): Promise<HTMLElement> {
    chooseNoVin()
    fireEvent.change(screen.getByLabelText(/^identifier\.valueLabel/), { target: { value: 'BX23S-1' } })
    fireEvent.click(screen.getByRole('button', { name: 'wizard.next' }))
    fireEvent.change(await screen.findByLabelText(/^wizard\.nickname/), { target: { value: 'Kubota' } })
    fireEvent.click(screen.getByRole('button', { name: 'wizard.next' }))
    return screen.findByLabelText('wizard.misc.uploadPhotos')
  }

  it('says each photo over the size limit on its own line when it is picked, and leaves only those out', async () => {
    i18nMock.interpolate = true
    publicSettings.values = { upload_max_bytes: String(10 * 1024 * 1024) }
    render(<VehicleWizard onClose={vi.fn()} />)
    const input = await toPhotoStep()
    const big = new File(['x'], 'big.png', { type: 'image/png' })
    Object.defineProperty(big, 'size', { value: 10 * 1024 * 1024 + 1 })
    const huge = new File(['x'], 'huge.png', { type: 'image/png' })
    Object.defineProperty(huge, 'size', { value: 20 * 1024 * 1024 })
    const exact = new File(['x'], 'exact.png', { type: 'image/png' })
    Object.defineProperty(exact, 'size', { value: 10 * 1024 * 1024 })

    fireEvent.change(input, { target: { files: [big, huge, exact] } })
    const line = (name: string): string =>
      `wizard.misc.photoNotUploadedDetail ${JSON.stringify({ name, reason: `photoUpload.errorTooLarge ${JSON.stringify({ size: 10 })}` })}`
    const alert = screen.getByRole('alert')
    expect(alert.textContent).toBe(`${line('big.png')}\n${line('huge.png')}`)
    // Without it the line break renders as a space.
    expect(alert).toHaveClass('whitespace-pre-line')
    expect(screen.getAllByText(/^wizard\.misc\.photoFileEntry/)).toHaveLength(1)

    fireEvent.change(input, { target: { files: [exact] } })
    expect(screen.queryByText(/photoUpload\.errorTooLarge/)).not.toBeInTheDocument()
  })

  it('clears the picker when it leaves a photo out, so it never counts more files than the list', async () => {
    publicSettings.values = { upload_max_bytes: String(10 * 1024 * 1024) }
    render(<VehicleWizard onClose={vi.fn()} />)
    const input = (await toPhotoStep()) as HTMLInputElement
    const big = new File(['x'], 'big.png', { type: 'image/png' })
    Object.defineProperty(big, 'size', { value: 10 * 1024 * 1024 + 1 })
    const fits = new File(['x'], 'fits.png', { type: 'image/png' })

    await userEvent.setup({ applyAccept: false }).upload(input, [big, fits])
    expect(screen.getAllByText('wizard.misc.photoFileEntry')).toHaveLength(1)
    expect(input.files).toHaveLength(0)
    expect(input.value).toBe('')
  })

  const refusal = (status: number, detail: string): unknown => ({
    isAxiosError: true,
    message: `Request failed with status code ${status}`,
    response: { status, data: { detail } },
  })
  const TOO_BIG = 'File size exceeds maximum of 10.0MB'
  const BAD_TYPE = 'Invalid file type. Allowed: image/heic, image/heif, image/jpeg, image/png, image/webp'

  /** Picks the photos, creates the vehicle and waits for the wizard to finish. */
  async function createWithPhotos(names: string[]): Promise<{ onSuccess: ReturnType<typeof vi.fn>; onClose: ReturnType<typeof vi.fn> }> {
    vi.mocked(vehicleService.create).mockResolvedValue({ vin: Q_KEY } as never)
    const onSuccess = vi.fn()
    const onClose = vi.fn()
    render(<VehicleWizard onClose={onClose} onSuccess={onSuccess} />)
    const input = await toPhotoStep()
    fireEvent.change(input, { target: { files: names.map((name) => new File(['x'], name, { type: 'image/jpeg' })) } })
    fireEvent.click(screen.getByRole('button', { name: 'wizard.next' }))
    fireEvent.click(await screen.findByRole('button', { name: /wizard\.misc\.createVehicle/ }))
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1))
    return { onSuccess, onClose }
  }

  it('a photo the server refuses is a warning with its reason, and the wizard still completes and closes', async () => {
    i18nMock.interpolate = true
    const toastWarning = vi.spyOn(toast, 'warning')
    vi.mocked(vehicleService.uploadPhoto)
      .mockRejectedValueOnce(refusal(413, TOO_BIG))
      .mockResolvedValueOnce({ filename: 'b.jpg' } as never)
    vi.mocked(vehicleService.setMainPhoto).mockResolvedValue({} as never)
    const { onSuccess } = await createWithPhotos(['a.jpg', 'b.jpg'])

    // Completed and closed, so the create can't fire a second time.
    expect(onSuccess).toHaveBeenCalledTimes(1)
    expect(onSuccess).toHaveBeenCalledWith(Q_KEY)
    expect(vehicleService.create).toHaveBeenCalledTimes(1)
    expect(screen.queryByText(/wizard\.misc\.createAction/)).toBeNull()
    expect(vehicleService.setMainPhoto).toHaveBeenCalledWith(Q_KEY, 'b.jpg')
    expect(toastWarning).toHaveBeenCalledTimes(1)
    expect(toastWarning).toHaveBeenCalledWith(`wizard.misc.photosNotUploaded ${JSON.stringify({ count: 1 })}`, {
      description: `wizard.misc.photoNotUploadedDetail ${JSON.stringify({ name: 'a.jpg', reason: TOO_BIG })}`,
    })
  })

  it('several photo failures are one warning naming each file, the main photo one included', async () => {
    i18nMock.interpolate = true
    const toastWarning = vi.spyOn(toast, 'warning')
    const toastError = vi.spyOn(toast, 'error')
    vi.mocked(vehicleService.uploadPhoto)
      .mockRejectedValueOnce(refusal(413, TOO_BIG))
      .mockResolvedValueOnce({ filename: 'stored-b.jpg' } as never)
      .mockRejectedValueOnce(refusal(400, BAD_TYPE))
    vi.mocked(vehicleService.setMainPhoto).mockRejectedValueOnce(refusal(404, 'Photo not found'))
    await createWithPhotos(['a.jpg', 'b.jpg', 'c.jpg'])

    expect(vehicleService.uploadPhoto).toHaveBeenCalledTimes(3)
    expect(vehicleService.setMainPhoto).toHaveBeenCalledWith(Q_KEY, 'stored-b.jpg')
    expect(toastError).not.toHaveBeenCalled()
    expect(toastWarning).toHaveBeenCalledTimes(1)
    expect(toastWarning).toHaveBeenCalledWith(`wizard.misc.photosNotUploaded ${JSON.stringify({ count: 2 })}`, {
      description: [
        `wizard.misc.photoNotUploadedDetail ${JSON.stringify({ name: 'a.jpg', reason: TOO_BIG })}`,
        `wizard.misc.photoNotUploadedDetail ${JSON.stringify({ name: 'c.jpg', reason: BAD_TYPE })}`,
        `wizard.misc.mainPhotoNotSetDetail ${JSON.stringify({ name: 'b.jpg', reason: 'Photo not found' })}`,
      ].join('\n'),
    })
  })

  it('a main photo that is not set, with every upload through, says that alone', async () => {
    i18nMock.interpolate = true
    const toastWarning = vi.spyOn(toast, 'warning')
    vi.mocked(vehicleService.uploadPhoto).mockResolvedValueOnce({ filename: 'stored-a.jpg' } as never)
    vi.mocked(vehicleService.setMainPhoto).mockRejectedValueOnce(refusal(404, 'Photo not found'))
    await createWithPhotos(['a.jpg'])

    expect(toastWarning).toHaveBeenCalledTimes(1)
    expect(toastWarning).toHaveBeenCalledWith('wizard.misc.mainPhotoNotSet', {
      description: `wizard.misc.mainPhotoNotSetDetail ${JSON.stringify({ name: 'a.jpg', reason: 'Photo not found' })}`,
    })
  })

  it('photos that all go up raise no warning', async () => {
    const toastWarning = vi.spyOn(toast, 'warning')
    vi.mocked(vehicleService.uploadPhoto).mockResolvedValue({ filename: 'stored-a.jpg' } as never)
    vi.mocked(vehicleService.setMainPhoto).mockResolvedValue({} as never)
    await createWithPhotos(['a.jpg', 'b.jpg'])

    expect(vehicleService.setMainPhoto).toHaveBeenCalledWith(Q_KEY, 'stored-a.jpg')
    expect(toastWarning).not.toHaveBeenCalled()
  })

  it('sends a null identifier for "none"', async () => {
    vi.mocked(vehicleService.create).mockResolvedValue({ vin: Q_KEY } as never)
    render(<VehicleWizard onClose={vi.fn()} onSuccess={vi.fn()} />)
    chooseNoVin()
    fireEvent.change(screen.getByLabelText('identifier.typeLabel'), { target: { value: 'none' } })
    fireEvent.click(screen.getByRole('button', { name: 'wizard.next' }))
    fireEvent.change(await screen.findByLabelText(/^wizard\.nickname/), { target: { value: 'Head' } })
    fireEvent.click(screen.getByRole('button', { name: 'wizard.next' }))
    fireEvent.click(await screen.findByRole('button', { name: 'wizard.next' }))
    expect(await screen.findByTestId('wizard-review-identifier')).toHaveTextContent(
      'vehicles:identifier.types.none',
    )
    fireEvent.click(screen.getByRole('button', { name: /wizard\.misc\.createVehicle/ }))
    await waitFor(() => expect(vehicleService.create).toHaveBeenCalled())
    const payload = vi.mocked(vehicleService.create).mock.calls[0][0]
    expect(payload).not.toHaveProperty('vin')
    expect(payload).toMatchObject({ identifier_type: 'none', identifier: null })
  })

  it('a certificate whose field E is short lands in No VIN with the chassis number', async () => {
    vi.mocked(registrationCertificateService.parse).mockResolvedValue({
      source: 'text',
      country: 'FR',
      confidence: 70,
      fields: { vin: null, chassis_number: '1121234567', plate: 'AB-123-CD', taxes: {} },
      field_confidence: { chassis_number: 'medium' },
      vehicle_patch: { license_plate: 'AB-123-CD', make: 'RENAULT', model: '4', registration_country: 'FR' },
      inspection_due_date: null,
      suggested_tax_records: [],
      warnings: ['E: not a 17-character VIN, read as the chassis number'],
      model: null,
      pages: 0,
      parse_token: 'tok-4l',
    } as never)
    vi.mocked(vehicleService.create).mockResolvedValue({ vin: Q_KEY } as never)
    vi.mocked(registrationCertificateService.importForVehicle).mockResolvedValue({} as never)
    render(<VehicleWizard onClose={vi.fn()} onSuccess={vi.fn()} />)

    const file = new File(['%PDF-1.4'], 'carte-grise.pdf', { type: 'application/pdf' })
    fireEvent.change(screen.getByTestId('registration-certificate-file'), { target: { files: [file] } })
    fireEvent.click(screen.getByRole('button', { name: 'registrationImport.read' }))

    expect(await screen.findAllByText('registrationImport.chassisRouted')).toHaveLength(2)
    fireEvent.click(screen.getByRole('button', { name: 'wizard.misc.previous' }))
    expect(screen.getByRole('tab', { name: 'identifier.noVin' })).toHaveAttribute('aria-selected', 'true')
    expect(screen.getByLabelText('identifier.typeLabel')).toHaveValue('chassis')
    expect(screen.getByLabelText(/^identifier\.valueLabel/)).toHaveValue('1121234567')

    fireEvent.click(screen.getByRole('button', { name: 'wizard.next' }))
    fireEvent.click(await screen.findByRole('button', { name: 'wizard.next' }))
    fireEvent.click(await screen.findByRole('button', { name: 'wizard.next' }))
    const review = await screen.findByTestId('wizard-review-identifier')
    expect(review).toHaveTextContent('vehicles:identifier.types.chassis')
    expect(review).toHaveTextContent('1121234567')
    fireEvent.click(screen.getByRole('button', { name: /wizard\.misc\.createVehicle/ }))

    await waitFor(() => expect(registrationCertificateService.importForVehicle).toHaveBeenCalled())
    const payload = vi.mocked(vehicleService.create).mock.calls[0][0]
    expect(payload).not.toHaveProperty('vin')
    expect(payload).toMatchObject({ identifier_type: 'chassis', identifier: '1121234567', make: 'RENAULT' })
    expect(registrationCertificateService.importForVehicle).toHaveBeenCalledWith(Q_KEY, file, {
      parseToken: 'tok-4l',
      approvedEndpoint: null,
      taxCodes: [],
    })
  })
})

// The make/model picker (#219 takeover).
describe('VehicleWizard: make and model pickers', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockedVinService.validate.mockResolvedValue({ valid: true, vin: TEST_VIN })
    mockedVinService.exists.mockResolvedValue(false)
  })

  // Hands back the Decode button once it's enabled. The click goes at the call
  // site, right before the wait for the answer, or the answer lands outside act.
  async function findEnabledDecodeButton(): Promise<HTMLElement> {
    const button = await screen.findByRole('button', { name: 'vinInput.decode' })
    await waitFor(() => expect(button).not.toBeDisabled())
    return button
  }

  it('shows a decoded make with its logo and offers its models', async () => {
    mockedVinService.decode.mockResolvedValue({ vin: TEST_VIN, make: 'Mitsubishi', model: null })
    renderAndEnterVin()
    fireEvent.click(await findEnabledDecodeButton())
    await waitFor(() => expect(mockedVinService.decode).toHaveBeenCalled())
    fireEvent.click(await screen.findByRole('button', { name: 'wizard.next' }))
    await screen.findByLabelText('wizard.fuelType')

    expect(screen.getByLabelText('wizard.make')).toHaveValue('Mitsubishi')
    expect(screen.getByTestId('make-logo').querySelector('img')).toHaveAttribute(
      'src',
      expect.stringContaining('/brand-logos/mitsubishi.png'),
    )
    fireEvent.change(screen.getByLabelText('wizard.model'), { target: { value: 'mir' } })
    expect(screen.getByRole('option', { name: 'Mirage' })).toBeInTheDocument()
  })

  it('a second decoder fills what it knows and keeps what the first one filled', async () => {
    // Codex diff R1-H1: a sparser second answer must not blank the form.
    mockedVinService.providers.mockResolvedValue({ available: ['nhtsa', 'autoref'], preferred: 'nhtsa' })
    mockedVinService.decode
      .mockResolvedValueOnce({
        vin: TEST_VIN,
        make: 'Renault',
        model: null,
        trim: 'Initiale',
        decode_quality: 'partial',
        decoded_by: 'nhtsa',
      })
      .mockResolvedValueOnce({
        vin: TEST_VIN,
        make: 'Renault',
        model: 'Clio',
        decode_quality: 'full',
        decoded_by: 'autoref',
      })
    renderAndEnterVin()
    fireEvent.click(await findEnabledDecodeButton())
    fireEvent.click(await screen.findByRole('button', { name: 'vinInput.tryAutoRef' }))
    // Only the second answer has Clio. The decodedBy line is up since the first.
    await screen.findByText('Clio')
    expect(mockedVinService.decode).toHaveBeenCalledTimes(2)
    fireEvent.click(await screen.findByRole('button', { name: 'wizard.next' }))
    await screen.findByLabelText('wizard.fuelType')

    expect(screen.getByLabelText('wizard.model')).toHaveValue('Clio')
    expect(screen.getByLabelText('wizard.trim')).toHaveValue('Initiale')
  })

  it('a picked AutoRef version fills the details', async () => {
    const version = (id: string, label: string, kw: number, fuel: string) => ({
      record_type: 'TG' as const, id, label, model_full: label, fuel_type: fuel, kw,
      transmission: 'Manual', gearbox_code: 'M' as const, grouped: false,
    })  // prettier-ignore
    const gte = version('311017', 'Golf VII GTE', 110, 'hybrid')
    mockedVinService.decode.mockResolvedValue({
      vin: TEST_VIN,
      make: 'Volkswagen',
      model: null,
      decode_quality: 'partial',
      decoded_by: 'autoref',
      notes: ['autoref_pick_version'],
      candidates: [version('310899', 'Golf VII R 5T', 221, 'gasoline'), gte],
    })
    mockedVinService.decodeVersion.mockResolvedValue({
      vin: TEST_VIN,
      make: 'Volkswagen',
      model: 'Golf',
      trim: 'VII GTE',
      engine: { kw: 110, hp: 148, fuel_type_normalized: 'hybrid' },
      decode_quality: 'full',
      decoded_by: 'autoref',
    })
    renderAndEnterVin()
    fireEvent.click(await findEnabledDecodeButton())
    const picker = await screen.findByRole('combobox', { name: 'vinInput.version' })
    fireEvent.change(picker, { target: { value: 'TG:311017' } })
    await waitFor(() => expect(mockedVinService.decodeVersion).toHaveBeenCalledWith(TEST_VIN, gte))
    await screen.findByText('Golf')
    fireEvent.click(await screen.findByRole('button', { name: 'wizard.next' }))
    await screen.findByLabelText('wizard.fuelType')

    expect(screen.getByLabelText('wizard.model')).toHaveValue('Golf')
    expect(screen.getByLabelText('wizard.trim')).toHaveValue('VII GTE')
    expect(screen.getByLabelText('wizard.fuelType')).toHaveValue('hybrid')
  })

  // NHTSA reads a Porsche's year from the VIN and no model; AutoRef the model
  // and no year. The nickname the first answer wrote isn't the person's, so
  // the second answer rewrites it (dev test 2026-11-06 saved "2019 Porsche").
  function mockPorscheAnswers(): void {
    mockedVinService.providers.mockResolvedValue({ available: ['nhtsa', 'autoref'], preferred: 'nhtsa' })
    mockedVinService.decode
      .mockResolvedValueOnce({ vin: TEST_VIN, year: 2019, make: 'Porsche', model: null,
                               decode_quality: 'partial', decoded_by: 'nhtsa' })
      .mockResolvedValueOnce({ vin: TEST_VIN, year: null, make: 'Porsche', model: 'Macan',
                               decode_quality: 'full', decoded_by: 'autoref' })  // prettier-ignore
  }

  async function toStep2(): Promise<void> {
    await screen.findByText('vinInput.decodedBy')
    fireEvent.click(await screen.findByRole('button', { name: 'wizard.next' }))
    await screen.findByLabelText('wizard.fuelType')
  }

  it("a second decoder's model goes into the nickname the wizard wrote", async () => {
    mockPorscheAnswers()
    renderAndEnterVin()
    fireEvent.click(await findEnabledDecodeButton())
    fireEvent.click(await screen.findByRole('button', { name: 'vinInput.tryAutoRef' }))
    // Same as above: Macan is only in the second answer.
    await screen.findByText('Macan')
    expect(mockedVinService.decode).toHaveBeenCalledTimes(2)
    await toStep2()

    expect(screen.getByLabelText(/^wizard\.nickname/)).toHaveValue('2019 Porsche Macan')
  })

  it('a nickname the person typed stays through a second decode', async () => {
    mockPorscheAnswers()
    renderAndEnterVin()
    fireEvent.click(await findEnabledDecodeButton())
    await toStep2()
    fireEvent.change(screen.getByLabelText(/^wizard\.nickname/), { target: { value: 'Red one' } })
    fireEvent.click(screen.getByRole('button', { name: 'wizard.misc.previous' }))
    fireEvent.click(await findEnabledDecodeButton())
    await waitFor(() => expect(mockedVinService.decode).toHaveBeenCalledTimes(2))
    await toStep2()

    expect(screen.getByLabelText('wizard.model')).toHaveValue('Macan')
    expect(screen.getByLabelText(/^wizard\.nickname/)).toHaveValue('Red one')
  })

  it('keeps a make the catalog does not know', async () => {
    await goToStep2()
    const make = screen.getByLabelText('wizard.make')
    fireEvent.change(make, { target: { value: 'KZ-RV' } })
    fireEvent.blur(make)
    expect(make).toHaveValue('KZ-RV')
    expect(screen.queryByTestId('make-logo')).not.toBeInTheDocument()
  })
})

describe('VehicleWizard: the purchase price comes back from RHF after a step away', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockedVinService.validate.mockResolvedValue({ valid: true, vin: TEST_VIN })
    mockedVinService.exists.mockResolvedValue(false)
    vi.mocked(vehicleService.create).mockResolvedValue({ vin: TEST_VIN } as never)
  })
  afterEach(() => localStorage.removeItem('currency_code'))

  const price = (): HTMLInputElement => screen.getByLabelText('edit.purchasePrice') as HTMLInputElement
  /** One change per key, the way a person types. */
  const typeKeys = (input: HTMLElement, value: string): void => {
    for (let end = 1; end <= value.length; end++) fireEvent.change(input, { target: { value: value.slice(0, end) } })
  }
  const nameIt = (): void => {
    fireEvent.change(screen.getByLabelText(/^wizard\.nickname/), { target: { value: 'Tow rig' } })
  }
  /** Step 2 unmounts on the way to step 3, and RHF writes the held number into the new box on the way back. */
  const stepAwayAndBack = async (): Promise<void> => {
    fireEvent.click(screen.getByRole('button', { name: 'wizard.next' }))
    await screen.findByLabelText('wizard.misc.uploadPhotos')
    fireEvent.click(screen.getByRole('button', { name: 'wizard.misc.previous' }))
    await screen.findByLabelText('wizard.fuelType')
  }
  /** From step 2 on to the review, then create. Hands back the purchase price the create got. */
  const createdPrice = async (): Promise<unknown> => {
    fireEvent.click(screen.getByRole('button', { name: 'wizard.next' }))
    await screen.findByLabelText('wizard.misc.uploadPhotos')
    fireEvent.click(screen.getByRole('button', { name: 'wizard.next' }))
    fireEvent.click(await screen.findByRole('button', { name: /wizard\.misc\.createVehicle/ }))
    await waitFor(() => expect(vehicleService.create).toHaveBeenCalledTimes(1))
    return vi.mocked(vehicleService.create).mock.calls[0][0].purchase_price
  }

  it('★ typed 11.60 comes back as 11.60 after a step away, and saves as 11.6', async () => {
    await goToStep2()
    nameIt()
    typeKeys(price(), '11.60')
    expect(price()).toHaveValue('11.60')

    await stepAwayAndBack()
    expect(price()).toHaveValue('11.60')
    // The box pads, the form keeps the number.
    expect(await createdPrice()).toBe(11.6)
  })

  // What's typed stays as typed while the box is up. A step away hands the box
  // back to RHF, so it comes back at the currency's cents like any code write.
  it('★ typed 11.6 stays 11.6 on step 2, and a step away brings it back as 11.60', async () => {
    await goToStep2()
    nameIt()
    typeKeys(price(), '11.6')
    fireEvent.blur(price())
    // Guard: typed text is never padded.
    expect(price()).toHaveValue('11.6')

    await stepAwayAndBack()
    expect(price()).toHaveValue('11.60')
    expect(await createdPrice()).toBe(11.6)
  })

  it('yen: typed 11600 comes back as 11600 after a step away, and saves as 11600', async () => {
    // Guard: main shows 11600 too, but a box stuck at 2 places doesn't.
    localStorage.setItem('currency_code', 'JPY')
    await goToStep2()
    nameIt()
    typeKeys(price(), '11600')

    await stepAwayAndBack()
    expect(price()).toHaveValue('11600')
    expect(await createdPrice()).toBe(11600)
  })
})
