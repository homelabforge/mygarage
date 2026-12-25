import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, fireEvent, waitFor } from '@testing-library/react'
import { renderWithQueryClient } from '@/__tests__/queryClient'
import type { Recall } from '../../types/recall'
import type { Vehicle } from '../../types/vehicle'

const useRecallRecordsMock = vi.fn()
const deleteMutate = vi.fn()
const toggleMutate = vi.fn()
const nhtsaMutate = vi.fn()
const invalidateQueries = vi.fn()

vi.mock('../../hooks/queries/useRecallRecords', () => ({
  useRecallRecords: (...a: unknown[]) => useRecallRecordsMock(...a),
  useDeleteRecallRecord: () => ({ mutate: deleteMutate, isPending: false, variables: undefined }),
  useCheckRecalls: () => ({ mutate: nhtsaMutate, isPending: false }),
  useToggleRecallResolved: () => ({ mutate: toggleMutate, isPending: false }),
}))
// Only useQueryClient is faked (to watch the invalidations); useQuery stays
// real, since the public settings come through the shared query.
vi.mock('@tanstack/react-query', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@tanstack/react-query')>()),
  useQueryClient: () => ({ invalidateQueries }),
}))
// Answers per URL: the vehicle for the CarComplaints link, and the public
// settings for the two switches. /settings is admin-only, so it refuses, as it
// does for a non-admin.
const apiGet = vi.hoisted(() => vi.fn())
vi.mock('../../services/api', () => ({ default: { get: apiGet } }))
vi.mock('../../hooks/useDateLocale', () => ({ useDateLocale: () => 'en-US' }))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() } }))

// The country profile an official recall register would come from. Null is
// "no national profile", which keeps the existing tests on their current
// behaviour; the official-register tests below set it explicitly.
const countryState = vi.hoisted(() => ({
  country: 'PT' as string | null,
  profiles: {} as Record<string, {
    data_sources?: { recall_lookup?: { name: string; url: string } | null } | null
  } | null>,
  requestedCountries: [] as (string | null)[],
}))
vi.mock('../../hooks/useResolvedCountry', () => ({
  useResolvedCountry: (vehicle?: { registration_country?: string | null } | null) =>
    vehicle?.registration_country ?? countryState.country,
}))
vi.mock('../../hooks/queries/useCountryProfile', () => ({
  useCountryProfile: (country: string | null) => {
    countryState.requestedCountries.push(country)
    return { data: country ? countryState.profiles[country] ?? null : null }
  },
}))

import { toast } from 'sonner'
import RecallList from '../RecallList'
import { answerConfirm } from '../../__tests__/confirmHelpers'

// The list fetches the vehicle on mount for its CarComplaints link. Waiting
// for the link lets that load land inside the test.
const vehicleLoaded = (): Promise<HTMLElement> => screen.findByText('recallList.viewOnCarComplaints')

const VEHICLE = {
  vin: 'V1', year: 2020, make: 'Honda', model: 'Civic', vehicle_type: 'Car', is_flex_fuel: false,
} as Vehicle

/** Serves `public` as /settings/public (or fails it), the vehicle, and a 403 from /settings. */
function serve(publicSettings: { key: string; value: string }[] | Error = []): void {
  apiGet.mockImplementation((url: string) => {
    if (url === '/settings/public') {
      return publicSettings instanceof Error
        ? Promise.reject(publicSettings)
        : Promise.resolve({ data: { settings: publicSettings } })
    }
    if (url === '/vehicles/V1') return Promise.resolve({ data: VEHICLE })
    return Promise.reject({ response: { status: 403 } })
  })
}

const active = {
  id: 1, vin: 'V1', component: 'Airbag Inflator', nhtsa_campaign_number: '23V123000',
  summary: 'Inflator may rupture', consequence: '', remedy: '', notes: '',
  date_announced: '2026-02-01', is_resolved: false, resolved_at: null,
} as unknown as Recall

const onAddClick = vi.fn()
const onEditClick = vi.fn()
const PROPS = { vin: 'V1', onAddClick, onEditClick, onRefresh: vi.fn() }

beforeEach(() => {
  vi.clearAllMocks()
  countryState.country = 'PT'
  countryState.profiles = {}
  countryState.requestedCountries = []
  serve()
  useRecallRecordsMock.mockReturnValue({ data: { recalls: [active], total: 1, active_count: 1, resolved_count: 0 }, isLoading: false, error: null })
})

describe('RecallList — rendering + row actions', () => {
  it('renders the component title and the NHTSA campaign identifier (fails if the title or the Mono campaign chip is dropped)', async () => {
    renderWithQueryClient(<RecallList {...PROPS} />)
    expect(screen.getByText('Airbag Inflator')).toBeInTheDocument()
    expect(screen.getByText('23V123000')).toBeInTheDocument()
    await vehicleLoaded()
  })

  it('clicking Edit calls onEditClick with THE WHOLE recall (fails if edit is unwired or passes a truncated object)', async () => {
    renderWithQueryClient(<RecallList {...PROPS} />)
    fireEvent.click(screen.getByRole('button', { name: 'common:edit' }))
    expect(onEditClick).toHaveBeenCalledWith(active)
    await vehicleLoaded()
  })

  it('clicking Delete (confirm accepted) calls the delete mutation with the recall id (fails if delete is unwired or the confirm gate is dropped)', async () => {
    renderWithQueryClient(<RecallList {...PROPS} />)
    fireEvent.click(screen.getByRole('button', { name: 'common:delete' }))
    await answerConfirm('confirm', 'recallList.confirmDelete')
    expect(deleteMutate).toHaveBeenCalledWith(1, expect.anything())
  })
})

describe('RecallList — mark-resolved toggles BOTH directions (status true AND false)', () => {
  it('an ACTIVE recall offers markResolved → toggles to isResolved:true (fails if the toggle target is inverted)', async () => {
    renderWithQueryClient(<RecallList {...PROPS} />)
    fireEvent.click(screen.getByRole('button', { name: 'recallList.markResolved' }))
    expect(toggleMutate).toHaveBeenCalledWith({ recallId: 1, isResolved: true }, expect.anything())
    await vehicleLoaded()
  })

  it('a RESOLVED recall offers markActive → toggles to isResolved:false (fails if the false branch is missing or swapped)', async () => {
    useRecallRecordsMock.mockReturnValue({ data: { recalls: [{ ...active, is_resolved: true, resolved_at: '2026-03-01' }], total: 1, active_count: 0, resolved_count: 1 }, isLoading: false, error: null })
    renderWithQueryClient(<RecallList {...PROPS} />)
    fireEvent.click(screen.getByRole('button', { name: 'recallList.markActive' }))
    expect(toggleMutate).toHaveBeenCalledWith({ recallId: 1, isResolved: false }, expect.anything())
    await vehicleLoaded()
  })
})

describe('RecallList — status filter + empty state + refresh wiring', () => {
  it('changing the status filter re-queries with the selected filter (fails if the select is unwired)', async () => {
    renderWithQueryClient(<RecallList {...PROPS} />)
    fireEvent.change(screen.getByRole('combobox'), { target: { value: 'active' } })
    expect(useRecallRecordsMock).toHaveBeenLastCalledWith('V1', 'active')
    await vehicleLoaded()
  })

  it('with zero recalls, the "add manual entry" CTA fires onAddClick (fails if the two-CTA empty state is unwired)', async () => {
    useRecallRecordsMock.mockReturnValue({ data: { recalls: [], total: 0, active_count: 0, resolved_count: 0 }, isLoading: false, error: null })
    renderWithQueryClient(<RecallList {...PROPS} />)
    expect(screen.getByText('recallList.noRecords')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'recallList.addManualEntry' }))
    expect(onAddClick).toHaveBeenCalled()
    await vehicleLoaded()
  })

  it('a recalls-refresh window event invalidates the recalls query (fails if the restyle disturbs the event subscription)', async () => {
    renderWithQueryClient(<RecallList {...PROPS} />)
    window.dispatchEvent(new Event('recalls-refresh'))
    await waitFor(() => expect(invalidateQueries).toHaveBeenCalledWith({ queryKey: ['recalls', 'V1'] }))
  })
})

describe('RecallList — resolved timestamp', () => {
  it('renders the resolved date from the wire-shaped datetime (fails with "Invalid Date" if it is fed to the date-only formatter)', async () => {
    // resolved_at is a backend datetime, serialised naive: no Z, no offset.
    useRecallRecordsMock.mockReturnValue({ data: { recalls: [{ ...active, is_resolved: true, resolved_at: '2026-03-01T12:00:00' }], total: 1, active_count: 0, resolved_count: 1 }, isLoading: false, error: null })
    renderWithQueryClient(<RecallList {...PROPS} />)
    expect(screen.getByText('Mar 1, 2026')).toBeInTheDocument()
    expect(screen.queryByText(/Invalid Date/)).toBeNull()
    await vehicleLoaded()
  })
})

describe('RecallList — the NHTSA and CarComplaints switches come from /settings/public', () => {
  // One check for every source (#211); NHTSA off doesn't disable it, since
  // another source may cover the vehicle's country. The backend skips NHTSA.
  const checkButton = (): HTMLElement => screen.getByRole('button', { name: 'recallList.checkAll' })

  it('with nhtsa_enabled "false", a line says where to switch it on and the check stays available', async () => {
    serve([{ key: 'nhtsa_enabled', value: 'false' }])
    renderWithQueryClient(<RecallList {...PROPS} />)

    expect(await screen.findByText('recallList.nhtsaSwitchedOff')).toBeInTheDocument()
    expect(checkButton()).toBeEnabled()
  })

  it('with nhtsa_enabled off, the empty state\'s check stays available too', async () => {
    useRecallRecordsMock.mockReturnValue({ data: { recalls: [], total: 0, active_count: 0, resolved_count: 0 }, isLoading: false, error: null })
    serve([{ key: 'nhtsa_enabled', value: 'off' }])
    renderWithQueryClient(<RecallList {...PROPS} />)

    await screen.findByText('recallList.nhtsaSwitchedOff')
    for (const button of screen.getAllByRole('button', { name: 'recallList.checkAll' })) {
      expect(button).toBeEnabled()
    }
  })

  // The fallback: absent or unreadable reads as on, the backend's default, so
  // a failed read never takes the button away; the 409 rules. Main never hid
  // it either, so the enabled half is a regression guard; the
  // /settings/public read is what's new.
  it.each([
    ['absent', []],
    ['unreadable', new Error('down')],
  ] as const)('with the switch %s, the check stays enabled', async (_case, payload) => {
    serve(payload instanceof Error ? payload : [...payload])
    renderWithQueryClient(<RecallList {...PROPS} />)

    await waitFor(() => expect(apiGet).toHaveBeenCalledWith('/settings/public'))
    await waitFor(() => expect(apiGet).toHaveBeenCalledWith('/vehicles/V1'))
    expect(checkButton()).toBeEnabled()
    expect(screen.queryByText('recallList.nhtsaSwitchedOff')).not.toBeInTheDocument()
  })

  // Regression guard: getActionErrorMessage already shows a 409's detail. It
  // pins that the switched-off 409 reaches the user as the backend wrote it.
  it("a 409 from the check toasts the backend's detail", async () => {
    const detail = 'NHTSA recalls are switched off in Settings > Integrations'
    nhtsaMutate.mockImplementationOnce((_vars: unknown, opts: { onError: (e: unknown) => void }) =>
      opts.onError({ isAxiosError: true, message: 'Request failed', response: { status: 409, data: { detail } } }),
    )
    renderWithQueryClient(<RecallList {...PROPS} />)
    await waitFor(() => expect(apiGet).toHaveBeenCalledWith('/vehicles/V1'))

    fireEvent.click(checkButton())

    expect(vi.mocked(toast.error)).toHaveBeenCalledWith(detail)
  })

  it('with carcomplaints_enabled "true" in the public payload, a non-admin gets the CarComplaints link', async () => {
    serve([{ key: 'carcomplaints_enabled', value: 'true' }])
    renderWithQueryClient(<RecallList {...PROPS} />)

    expect(await screen.findByText('recallList.viewOnCarComplaints')).toBeInTheDocument()
    expect(apiGet).not.toHaveBeenCalledWith('/settings')
  })

  // Absent reads as on, its seeded value and what Settings > Integrations
  // shows; only an explicit off hides the link.
  it('with carcomplaints_enabled absent, the CarComplaints link shows', async () => {
    renderWithQueryClient(<RecallList {...PROPS} />)

    expect(await screen.findByText('recallList.viewOnCarComplaints')).toBeInTheDocument()
  })

  it('with carcomplaints_enabled "false", there is no CarComplaints link', async () => {
    serve([{ key: 'carcomplaints_enabled', value: 'false' }])
    renderWithQueryClient(<RecallList {...PROPS} />)

    await waitFor(() => expect(apiGet).toHaveBeenCalledWith('/vehicles/V1'))
    await waitFor(() => expect(apiGet).toHaveBeenCalledWith('/settings/public'))
    expect(screen.queryByText('recallList.viewOnCarComplaints')).not.toBeInTheDocument()
  })
})

describe('RecallList — recall sources (#211)', () => {
  it('shows the source, the match confidence and a link to the notice for a RappelConso recall', async () => {
    useRecallRecordsMock.mockReturnValue({
      data: {
        recalls: [
          {
            ...active,
            id: 2,
            nhtsa_campaign_number: null,
            source: 'rappelconso',
            external_id: '2024-03-0123',
            external_url: 'https://rappel.conso.gouv.fr/fiche-rappel/12345/Interne',
            match_confidence: 95,
          },
        ],
        total: 1,
        active_count: 1,
        resolved_count: 0,
      },
      isLoading: false,
      error: null,
    })
    renderWithQueryClient(<RecallList {...PROPS} />)
    expect(screen.getByTestId('recall-source')).toHaveTextContent('recallList.source.rappelconso')
    expect(screen.getByTestId('recall-confidence')).toBeInTheDocument()
    expect(screen.getByText('recallList.matchedByModel')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /recallList.viewNotice/ })).toHaveAttribute(
      'href',
      'https://rappel.conso.gouv.fr/fiche-rappel/12345/Interne',
    )
    await vehicleLoaded()
  })

  it('an NHTSA recall shows its source and no confidence chip', async () => {
    useRecallRecordsMock.mockReturnValue({
      data: {
        recalls: [{ ...active, source: 'nhtsa', external_id: '23V123000', external_url: null, match_confidence: 100 }],
        total: 1,
        active_count: 1,
        resolved_count: 0,
      },
      isLoading: false,
      error: null,
    })
    renderWithQueryClient(<RecallList {...PROPS} />)
    expect(screen.getByTestId('recall-source')).toHaveTextContent('recallList.source.nhtsa')
    expect(screen.queryByTestId('recall-confidence')).not.toBeInTheDocument()
    expect(screen.queryByText('recallList.matchedByModel')).not.toBeInTheDocument()
    await vehicleLoaded()
  })

  it('« Check recalls » asks every source and reports what came back', async () => {
    const { toast } = await import('sonner')
    nhtsaMutate.mockImplementation((_arg: unknown, options: { onSuccess: (r: unknown) => void }) =>
      options.onSuccess({ providers_checked: ['rappelconso'], new_count: 2, warnings: ['nhtsa: request failed'] }),
    )
    renderWithQueryClient(<RecallList {...PROPS} />)
    fireEvent.click(screen.getByRole('button', { name: /recallList.checkAll/ }))
    expect(nhtsaMutate).toHaveBeenCalled()
    expect(toast.success).toHaveBeenCalledWith('recallList.checkAllSuccess')
    expect(toast.warning).toHaveBeenCalledWith('recallList.checkAllWarning')
    await vehicleLoaded()
  })

  it('says so when no source covers the country', async () => {
    const { toast } = await import('sonner')
    nhtsaMutate.mockImplementation((_arg: unknown, options: { onSuccess: (r: unknown) => void }) =>
      options.onSuccess({ providers_checked: [], new_count: 0, warnings: [] }),
    )
    renderWithQueryClient(<RecallList {...PROPS} />)
    fireEvent.click(screen.getByRole('button', { name: /recallList.checkAll/ }))
    expect(toast.info).toHaveBeenCalledWith('recallList.noProviderForCountry')
    await vehicleLoaded()
  })
})

describe('RecallList: a vehicle without a VIN (#226)', () => {
  const Q_VEHICLE = { ...VEHICLE, vin: 'V1', identifier_type: 'serial', identifier: 'KBT-1', has_vin: false }

  function serveVehicle(vehicle: object, publicSettings: { key: string; value: string }[] = []): void {
    apiGet.mockImplementation((url: string) => {
      if (url === '/settings/public') return Promise.resolve({ data: { settings: publicSettings } })
      if (url === '/vehicles/V1') return Promise.resolve({ data: vehicle })
      return Promise.reject({ response: { status: 403 } })
    })
  }

  it('says NHTSA is not asked, instead of the switched-off line, and keeps the check', async () => {
    serveVehicle(Q_VEHICLE, [{ key: 'nhtsa_enabled', value: 'false' }])
    renderWithQueryClient(<RecallList {...PROPS} />)
    expect(await screen.findByText('recallList.noVinNote')).toBeInTheDocument()
    expect(screen.queryByText('recallList.nhtsaSwitchedOff')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'recallList.checkAll' })).toBeEnabled()
  })

  it('a check with no source says why for a vehicle without a VIN', async () => {
    serveVehicle(Q_VEHICLE)
    nhtsaMutate.mockImplementation((_arg: unknown, options: { onSuccess: (r: unknown) => void }) =>
      options.onSuccess({ providers_checked: [], new_count: 0, warnings: [] }),
    )
    renderWithQueryClient(<RecallList {...PROPS} />)
    await screen.findByText('recallList.noVinNote')
    fireEvent.click(screen.getByRole('button', { name: /recallList.checkAll/ }))
    expect(toast.info).toHaveBeenCalledWith('recallList.noVinNoProvider')
  })

  it('a vehicle with a VIN gets no such note', async () => {
    serveVehicle({ ...VEHICLE, identifier_type: 'vin', has_vin: true })
    renderWithQueryClient(<RecallList {...PROPS} />)
    await waitFor(() => expect(apiGet).toHaveBeenCalledWith('/vehicles/V1'))
    expect(screen.queryByText('recallList.noVinNote')).not.toBeInTheDocument()
  })
})

describe('RecallList — official recall register', () => {
  const LOOKUP = { name: 'ACAP RECALL', url: 'https://recall.motordata.pt/' }

  beforeEach(() => {
    countryState.profiles.PT = { data_sources: { recall_lookup: LOOKUP } }
  })

  it('opens the official register in a new tab and explains that it is a lookup', async () => {
    renderWithQueryClient(<RecallList {...PROPS} />)
    const link = await screen.findByRole('link', { name: 'recallList.openOfficialRegister' })
    expect(link).toHaveAttribute('href', LOOKUP.url)
    expect(link).toHaveAttribute('target', '_blank')
    expect(link).toHaveAttribute('rel', 'noopener noreferrer')
    expect(screen.getByText('recallList.officialRegisterHint')).toBeInTheDocument()
    await vehicleLoaded()
  })

  it('does not show a register link when the profile has none', async () => {
    countryState.profiles.PT = { data_sources: {} }
    renderWithQueryClient(<RecallList {...PROPS} />)
    await waitFor(() => expect(apiGet).toHaveBeenCalledWith('/vehicles/V1'))
    expect(screen.queryByRole('link', { name: 'recallList.openOfficialRegister' })).not.toBeInTheDocument()
  })

  it("waits for the vehicle, then uses the vehicle's country, not the viewer's", async () => {
    let releaseVehicle: (value: { data: Vehicle }) => void = () => {}
    apiGet.mockImplementation((url: string) => {
      if (url === '/settings/public') return Promise.resolve({ data: { settings: [] } })
      if (url === '/vehicles/V1') {
        return new Promise<{ data: Vehicle }>((resolve) => { releaseVehicle = resolve })
      }
      return Promise.reject({ response: { status: 403 } })
    })
    renderWithQueryClient(<RecallList {...PROPS} />)

    // The viewer is Portuguese, but the vehicle has not loaded: no ACAP flash.
    expect(screen.queryByRole('link', { name: 'recallList.openOfficialRegister' })).not.toBeInTheDocument()
    expect(countryState.requestedCountries).not.toContain('PT')

    releaseVehicle({ data: { ...VEHICLE, registration_country: 'FR' } })
    await screen.findByText('recallList.viewOnCarComplaints')
    await waitFor(() => expect(countryState.requestedCountries).toContain('FR'))

    expect(countryState.requestedCountries).not.toContain('PT')
    expect(screen.queryByRole('link', { name: 'recallList.openOfficialRegister' })).not.toBeInTheDocument()
  })

  it('does not show a register link without a resolved country', async () => {
    countryState.country = null
    renderWithQueryClient(<RecallList {...PROPS} />)
    await waitFor(() => expect(apiGet).toHaveBeenCalledWith('/vehicles/V1'))
    expect(screen.queryByRole('link', { name: 'recallList.openOfficialRegister' })).not.toBeInTheDocument()
  })

  it('keeps the register link for a vehicle without a VIN', async () => {
    apiGet.mockImplementation((url: string) => {
      if (url === '/settings/public') return Promise.resolve({ data: { settings: [] } })
      if (url === '/vehicles/V1') {
        return Promise.resolve({ data: { ...VEHICLE, identifier_type: 'serial', has_vin: false } })
      }
      return Promise.reject({ response: { status: 403 } })
    })
    renderWithQueryClient(<RecallList {...PROPS} />)
    await screen.findByText('recallList.noVinNote')
    const link = screen.getByRole('link', { name: 'recallList.openOfficialRegister' })
    expect(link).toHaveAttribute('href', LOOKUP.url)
    expect(link.getAttribute('href')).not.toContain('V1')
  })
})
