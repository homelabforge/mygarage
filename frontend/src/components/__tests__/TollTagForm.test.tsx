import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, waitFor, render as rtlRender } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { render } from '../../__tests__/test-utils'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { TollTag } from '../../types/toll'

const createMutateAsync = vi.fn().mockResolvedValue({})
const updateMutateAsync = vi.fn().mockResolvedValue({})
vi.mock('../../hooks/queries/useTollRecords', () => ({
  useCreateTollTag: () => ({ mutateAsync: createMutateAsync }),
  useUpdateTollTag: () => ({ mutateAsync: updateMutateAsync }),
}))
// The country guess reads the currency setting. The real hook needs an AuthProvider.
const currency = vi.hoisted(() => ({ code: 'USD' }))
vi.mock('../../hooks/useCurrencyPreference', () => ({
  useCurrencyPreference: () => ({ currencyCode: currency.code, locale: 'en-US', formatCurrency: vi.fn() }),
}))
// #211: the settings' country (person or instance) and the vehicle's own,
// which the form fetches. Both null by default, so the currency guess decides.
const countryState = vi.hoisted(() => ({
  personal: null as string | null,
  vehicle: null as string | null,
}))
vi.mock('../../hooks/useResolvedCountry', () => ({
  useResolvedCountry: (vehicle?: { registration_country?: string | null } | null) =>
    vehicle?.registration_country ?? countryState.personal,
}))
vi.mock('../../services/api', () => ({
  default: {
    get: vi.fn(() => Promise.resolve({ data: { registration_country: countryState.vehicle } })),
  },
}))

// Real react-i18next hands out a new t when the language changes, and the form
// rebuilds its schema off that. The global mock's t never changes, so this file
// keeps one t per language: English echoes the key, others prefix it. Each t is
// memoized, for the same reason setup.ts hoists its own.
const i18nMock = vi.hoisted(() => {
  const ts = new Map<string, (key: string) => string>()
  const tFor = (lang: string): ((key: string) => string) => {
    let t = ts.get(lang)
    if (!t) {
      t = (key: string) => (lang === 'en' ? key : `[${lang}] ${key}`)
      ts.set(lang, t)
    }
    return t
  }
  return { i18n: { language: 'en', changeLanguage: () => Promise.resolve() }, tFor }
})
vi.mock('react-i18next', () => ({
  useTranslation: () => ({ t: i18nMock.tFor(i18nMock.i18n.language), i18n: i18nMock.i18n }),
  Trans: ({ children }: { children: React.ReactNode }) => children,
  initReactI18next: { type: '3rdParty', init: () => {} },
}))

import TollTagForm from '../TollTagForm'

beforeEach(() => {
  vi.clearAllMocks()
  currency.code = 'USD'
  i18nMock.i18n.language = 'en'
  countryState.personal = null
  countryState.vehicle = null
})

const OTHER = '__other__'
const control = <T extends HTMLElement>(id: string) => document.getElementById(id) as T
const countrySelect = () => screen.getByLabelText('toll.country *')
const systemSelect = () => screen.getByLabelText('toll.tollSystem *')
const nameInput = () => screen.getByLabelText('toll.tollSystemName *')
const tagOf = (toll_system: string): TollTag =>
  ({ id: 4, vin: 'V1', toll_system, tag_number: 'PP123', status: 'active', notes: '' }) as unknown as TollTag

async function fillTagNumber(user: ReturnType<typeof userEvent.setup>) {
  await user.clear(screen.getByLabelText('toll.tagNumber *'))
  await user.type(screen.getByLabelText('toll.tagNumber *'), '0012345678')
}

// M1: fill via the LABEL→control association (getByLabelText) with async userEvent: realistic
// typing/selection, never fireEvent.change, so a dropped Field htmlFor/id link fails the test.
// Reading a control's value by id is fine. The i18n mock echoes keys, so Field renders these exact
// accessible names (label + ' *' on required fields).
describe('TollTagForm: routing + exact payload (SDQ-C)', () => {
  it('create submits the COMPLETE payload INCLUDING vin, and NEVER calls update', async () => {
    const user = userEvent.setup()
    render(<TollTagForm vin="V1" onClose={vi.fn()} onSuccess={vi.fn()} />)
    await user.selectOptions(systemSelect(), 'E-ZPass')
    await fillTagNumber(user)
    await user.type(screen.getByLabelText('common:notes'), 'primary tag')
    await user.click(screen.getByRole('button', { name: 'toll.addTag' }))
    await waitFor(() => expect(createMutateAsync).toHaveBeenCalledTimes(1))
    // Country and the typed name are form-only. Only toll_system reaches the API.
    expect(createMutateAsync.mock.calls[0][0]).toStrictEqual({
      toll_system: 'E-ZPass',
      tag_number: '0012345678',
      status: 'active',
      notes: 'primary tag',
      vin: 'V1',
    })
    expect(updateMutateAsync).not.toHaveBeenCalled()
  })

  it('edit submits the UPDATE payload, routing id + edited field, NO vin, and NEVER calls create', async () => {
    const user = userEvent.setup()
    render(<TollTagForm vin="V1" tag={{ ...tagOf('SunPass'), tag_number: 'ABC', status: 'inactive' } as TollTag} onClose={vi.fn()} onSuccess={vi.fn()} />)
    await user.clear(screen.getByLabelText('toll.tagNumber *'))
    await user.type(screen.getByLabelText('toll.tagNumber *'), 'XYZ')
    await user.click(screen.getByRole('button', { name: 'toll.updateTag' }))
    await waitFor(() => expect(updateMutateAsync).toHaveBeenCalledTimes(1))
    expect(updateMutateAsync.mock.calls[0][0]).toStrictEqual({
      id: 4,
      toll_system: 'SunPass',
      tag_number: 'XYZ',
      status: 'inactive',
      notes: '',
    })
    expect(createMutateAsync).not.toHaveBeenCalled()
  })

  it('the Field labels resolve to the controls carrying the expected ids', async () => {
    const user = userEvent.setup()
    render(<TollTagForm vin="V1" onClose={vi.fn()} onSuccess={vi.fn()} />)
    expect(countrySelect()).toHaveAttribute('id', 'toll_country')
    expect(systemSelect()).toHaveAttribute('id', 'toll_system')
    expect(screen.getByLabelText('toll.tagNumber *')).toHaveAttribute('id', 'tag_number')
    await user.selectOptions(systemSelect(), OTHER)
    expect(nameInput()).toHaveAttribute('id', 'toll_system_other')
  })
})

describe('TollTagForm: country, then toll system', () => {
  it('a new tag starts on the guessed country with no toll system, and will not save without one', async () => {
    const user = userEvent.setup()
    render(<TollTagForm vin="V1" onClose={vi.fn()} onSuccess={vi.fn()} />)
    expect(control<HTMLSelectElement>('toll_country').value).toBe('US')
    expect(control<HTMLSelectElement>('toll_system').value).toBe('')
    await fillTagNumber(user)
    await user.click(screen.getByRole('button', { name: 'toll.addTag' }))
    expect(await screen.findByText('common:validation.tollTag.systemRequired')).toBeInTheDocument()
    expect(createMutateAsync).not.toHaveBeenCalled()
  })

  it('with no single country to guess, the toll system waits for one', async () => {
    currency.code = 'GBP'
    const user = userEvent.setup()
    render(<TollTagForm vin="V1" onClose={vi.fn()} onSuccess={vi.fn()} />)
    expect(control<HTMLSelectElement>('toll_country').value).toBe('')
    expect(systemSelect()).toBeDisabled()
    await fillTagNumber(user)
    await user.click(screen.getByRole('button', { name: 'toll.addTag' }))
    expect(await screen.findByText('common:validation.tollTag.countryRequired')).toBeInTheDocument()
    expect(createMutateAsync).not.toHaveBeenCalled()
  })

  it('changing country clears a system the new country does not list', async () => {
    const user = userEvent.setup()
    render(<TollTagForm vin="V1" onClose={vi.fn()} onSuccess={vi.fn()} />)
    await user.selectOptions(systemSelect(), 'E-ZPass')
    await user.selectOptions(countrySelect(), 'MY')
    expect(control<HTMLSelectElement>('toll_system').value).toBe('')
    const offered = [...control<HTMLSelectElement>('toll_system').options].map((o) => o.value)
    expect(offered).toContain('Touch \'n Go RFID')
    expect(offered).not.toContain('E-ZPass')
    // Cleared in form state, not just in the DOM: back on US, a save must not
    // quietly send the E-ZPass the select no longer shows.
    await user.selectOptions(countrySelect(), 'US')
    expect(control<HTMLSelectElement>('toll_system').value).toBe('')
    await fillTagNumber(user)
    await user.click(screen.getByRole('button', { name: 'toll.addTag' }))
    expect(await screen.findByText('common:validation.tollTag.systemRequired')).toBeInTheDocument()
    expect(createMutateAsync).not.toHaveBeenCalled()
    await user.selectOptions(countrySelect(), 'MY')
    await user.selectOptions(systemSelect(), 'Touch \'n Go RFID')
    await user.click(screen.getByRole('button', { name: 'toll.addTag' }))
    await waitFor(() => expect(createMutateAsync).toHaveBeenCalledTimes(1))
    expect(createMutateAsync.mock.calls[0][0]).toMatchObject({ toll_system: 'Touch \'n Go RFID' })
  })

  it('country Other focuses the name field and saves the tidied typed name', async () => {
    const user = userEvent.setup()
    render(<TollTagForm vin="V1" onClose={vi.fn()} onSuccess={vi.fn()} />)
    await user.selectOptions(countrySelect(), OTHER)
    await waitFor(() => expect(nameInput()).toHaveFocus())
    expect(systemSelect()).toBeDisabled()
    expect(control<HTMLSelectElement>('toll_system').value).toBe(OTHER)
    await user.type(nameInput(), '  Via   Verde ')
    await fillTagNumber(user)
    await user.click(screen.getByRole('button', { name: 'toll.addTag' }))
    await waitFor(() => expect(createMutateAsync).toHaveBeenCalledTimes(1))
    expect(createMutateAsync.mock.calls[0][0]).toMatchObject({ toll_system: 'Via Verde' })
  })

  it('a typed name that is on the list says so and saves the listed spelling', async () => {
    const user = userEvent.setup()
    render(<TollTagForm vin="V1" onClose={vi.fn()} onSuccess={vi.fn()} />)
    await user.selectOptions(systemSelect(), OTHER)
    expect(control('toll_system_other-hint')).toHaveTextContent('toll.tollSystemNameHint')
    await user.type(nameInput(), 'ezpass')
    expect(control('toll_system_other-hint')).toHaveTextContent('toll.tollSystemSavesAs')
    await fillTagNumber(user)
    await user.click(screen.getByRole('button', { name: 'toll.addTag' }))
    await waitFor(() => expect(createMutateAsync).toHaveBeenCalledTimes(1))
    expect(createMutateAsync.mock.calls[0][0]).toMatchObject({ toll_system: 'E-ZPass' })
  })

  it('Other with nothing typed will not save', async () => {
    const user = userEvent.setup()
    render(<TollTagForm vin="V1" onClose={vi.fn()} onSuccess={vi.fn()} />)
    await user.selectOptions(systemSelect(), OTHER)
    await fillTagNumber(user)
    await user.click(screen.getByRole('button', { name: 'toll.addTag' }))
    expect(await screen.findByText('common:validation.tollTag.systemNameRequired')).toBeInTheDocument()
    expect(createMutateAsync).not.toHaveBeenCalled()
  })
})

describe('TollTagForm: tags saved off the list', () => {
  async function saveUntouched(user: ReturnType<typeof userEvent.setup>) {
    await user.click(screen.getByRole('button', { name: 'toll.updateTag' }))
    await waitFor(() => expect(updateMutateAsync).toHaveBeenCalledTimes(1))
    return updateMutateAsync.mock.calls[0][0]
  }

  it('an off-list name opens on Other with the name filled in and re-saves unchanged', async () => {
    const user = userEvent.setup()
    render(<TollTagForm vin="V1" tag={tagOf('PikePass')} onClose={vi.fn()} onSuccess={vi.fn()} />)
    expect(control<HTMLSelectElement>('toll_country').value).toBe('US')
    expect(control<HTMLSelectElement>('toll_system').value).toBe(OTHER)
    expect(control<HTMLInputElement>('toll_system_other').value).toBe('PikePass')
    // The drawer slides in on the next frame. Let that land first, or it can
    // land in the timeout below, outside act.
    await waitFor(() => expect(screen.getByRole('dialog')).toHaveClass('translate-x-0'))
    // setFocus focuses on a setTimeout, so let one pass before checking it didn't.
    await new Promise((r) => setTimeout(r, 0))
    expect(nameInput()).not.toHaveFocus()
    expect(await saveUntouched(user)).toMatchObject({ toll_system: 'PikePass' })
  })

  it('the old literal "Other" opens the same way and re-saves unchanged', async () => {
    const user = userEvent.setup()
    render(<TollTagForm vin="V1" tag={tagOf('Other')} onClose={vi.fn()} onSuccess={vi.fn()} />)
    expect(control<HTMLInputElement>('toll_system_other').value).toBe('Other')
    expect(await saveUntouched(user)).toMatchObject({ toll_system: 'Other' })
  })

  it('with no country to guess, an off-list name opens on country Other', async () => {
    currency.code = 'GBP'
    const user = userEvent.setup()
    render(<TollTagForm vin="V1" tag={tagOf('PikePass')} onClose={vi.fn()} onSuccess={vi.fn()} />)
    expect(control<HTMLSelectElement>('toll_country').value).toBe(OTHER)
    expect(await saveUntouched(user)).toMatchObject({ toll_system: 'PikePass' })
  })

  it('a loose spelling of a listed system opens on it and saves the listed spelling', async () => {
    const user = userEvent.setup()
    render(<TollTagForm vin="V1" tag={tagOf('sunpass ')} onClose={vi.fn()} onSuccess={vi.fn()} />)
    expect(control<HTMLSelectElement>('toll_system').value).toBe('SunPass')
    expect(await saveUntouched(user)).toMatchObject({ toll_system: 'SunPass' })
  })

  it('switching to a listed system saves it, not the hidden name', async () => {
    const user = userEvent.setup()
    render(<TollTagForm vin="V1" tag={tagOf('PikePass')} onClose={vi.fn()} onSuccess={vi.fn()} />)
    await user.selectOptions(systemSelect(), 'SunPass')
    expect(screen.queryByLabelText('toll.tollSystemName *')).toBeNull()
    expect(await saveUntouched(user)).toStrictEqual({
      id: 4, toll_system: 'SunPass', tag_number: 'PP123', status: 'active', notes: '',
    })
  })

  it('switching away from Other and back brings the saved name back', async () => {
    const user = userEvent.setup()
    render(<TollTagForm vin="V1" tag={tagOf('PikePass')} onClose={vi.fn()} onSuccess={vi.fn()} />)
    await user.selectOptions(systemSelect(), 'SunPass')
    await user.selectOptions(systemSelect(), OTHER)
    expect(control<HTMLInputElement>('toll_system_other').value).toBe('PikePass')
    expect(await saveUntouched(user)).toMatchObject({ toll_system: 'PikePass' })
  })
})

describe('TollTagForm: review focus', () => {
  it('a language change while open keeps what was entered and rebuilds the messages in the new language', async () => {
    const user = userEvent.setup()
    const { rerender } = render(<TollTagForm vin="V1" onClose={vi.fn()} onSuccess={vi.fn()} />)
    await user.selectOptions(countrySelect(), 'MY')
    await user.selectOptions(systemSelect(), 'Touch \'n Go RFID')
    await user.type(screen.getByLabelText('toll.tagNumber *'), '0012345678')
    // Malay, because its country order differs from English (Italian's doesn't).
    i18nMock.i18n.language = 'ms'
    rerender(<TollTagForm vin="V1" onClose={vi.fn()} onSuccess={vi.fn()} />)
    expect(control<HTMLSelectElement>('toll_country').value).toBe('MY')
    expect(control<HTMLSelectElement>('toll_system').value).toBe('Touch \'n Go RFID')
    expect(control<HTMLInputElement>('tag_number').value).toBe('0012345678')
    const countries = [...control<HTMLSelectElement>('toll_country').options].filter((o) => o.value !== '' && o.value !== OTHER)
    expect(countries.map((o) => o.text)).toEqual(['Amerika Syarikat', 'Itali', 'Malaysia', 'Perancis', 'Portugal', 'Sepanyol'])
    // The schema was rebuilt with the Malay t, so its messages are Malay too.
    await user.clear(control('tag_number'))
    await user.click(screen.getByRole('button', { name: '[ms] toll.addTag' }))
    expect(await screen.findByText('[ms] common:validation.tollTag.tagNumberRequired')).toBeInTheDocument()
    expect(createMutateAsync).not.toHaveBeenCalled()
    await user.type(control('tag_number'), '0012345678')
    await user.click(screen.getByRole('button', { name: '[ms] toll.addTag' }))
    await waitFor(() => expect(createMutateAsync).toHaveBeenCalledTimes(1))
    expect(createMutateAsync.mock.calls[0][0]).toMatchObject({ toll_system: 'Touch \'n Go RFID', tag_number: '0012345678' })
  })

  it('a server error on the toll system shows under the name field when the name is in use', async () => {
    updateMutateAsync.mockRejectedValueOnce({
      isAxiosError: true,
      message: 'Request failed with status code 422',
      response: {
        status: 422,
        data: { error: true, message: 'Validation error', details: [{ type: 'string_too_long', loc: ['body', 'toll_system'], msg: 'String should have at most 50 characters' }] },
      },
    })
    const user = userEvent.setup()
    render(<TollTagForm vin="V1" tag={tagOf('PikePass')} onClose={vi.fn()} onSuccess={vi.fn()} />)
    await user.click(screen.getByRole('button', { name: 'toll.updateTag' }))
    await waitFor(() => expect(control('toll_system_other-error')).not.toBeNull())
    expect(control('toll_system_other-error')).toHaveTextContent(/at most 50 characters/)
    expect(control('toll_system-error')).toBeNull()
  })
})

describe('TollTagForm: the country the settings resolve (#211)', () => {
  it("a new tag opens on the person's country when it is listed, whatever the currency", async () => {
    countryState.personal = 'FR'
    render(<TollTagForm vin="V1" onClose={vi.fn()} onSuccess={vi.fn()} />)
    expect(control<HTMLSelectElement>('toll_country').value).toBe('FR')
    const offered = [...control<HTMLSelectElement>('toll_system').options].map((o) => o.value)
    expect(offered).toEqual(expect.arrayContaining(['Bip&Go', 'Fulli', 'Ulys']))
  })

  it("the vehicle's own registration country refines the guess once fetched", async () => {
    countryState.personal = 'FR'
    countryState.vehicle = 'ES'
    render(<TollTagForm vin="V1" onClose={vi.fn()} onSuccess={vi.fn()} />)
    await waitFor(() => expect(control<HTMLSelectElement>('toll_country').value).toBe('ES'))
    const offered = [...control<HTMLSelectElement>('toll_system').options].map((o) => o.value)
    expect(offered).toContain('Via-T')
  })

  it('reads the vehicle through the shared query cache, not a fetch of its own (B9)', async () => {
    countryState.personal = 'FR'
    const api = (await import('../../services/api')).default
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: 60_000 } } })
    client.setQueryData(['vehicle', 'V1'], { vin: 'V1', registration_country: 'ES' })
    rtlRender(
      <QueryClientProvider client={client}>
        <TollTagForm vin="V1" onClose={vi.fn()} onSuccess={vi.fn()} />
      </QueryClientProvider>,
    )
    await waitFor(() => expect(control<HTMLSelectElement>('toll_country').value).toBe('ES'))
    expect(api.get).not.toHaveBeenCalled()
  })

  it('a resolved country without a row leaves the pick to the person, even with the euro', async () => {
    currency.code = 'EUR'
    countryState.personal = 'BE'
    render(<TollTagForm vin="V1" onClose={vi.fn()} onSuccess={vi.fn()} />)
    expect(control<HTMLSelectElement>('toll_country').value).toBe('')
    expect(systemSelect()).toBeDisabled()
  })

  it('a country the person already picked is not moved by the vehicle fetch', async () => {
    countryState.personal = 'FR'
    countryState.vehicle = 'ES'
    // Hold the fetch until after the person has chosen.
    let release: (value: { data: { registration_country: string } }) => void = () => {}
    const api = (await import('../../services/api')).default
    vi.mocked(api.get).mockImplementationOnce(() => new Promise((resolve) => { release = resolve }))
    const user = userEvent.setup()
    // Its own client, so the test can tell when the vehicle query has landed.
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    rtlRender(
      <QueryClientProvider client={client}>
        <TollTagForm vin="V1" onClose={vi.fn()} onSuccess={vi.fn()} />
      </QueryClientProvider>,
    )
    // The drawer slides in on the next frame. Let that land first, so it can't
    // land later outside act.
    await waitFor(() => expect(screen.getByRole('dialog')).toHaveClass('translate-x-0'))
    await user.selectOptions(countrySelect(), 'US')
    release({ data: { registration_country: 'ES' } })
    // The query hands its result to the form on a timer of its own, and this
    // wait's last tick lets that timer through. So the form has the vehicle's
    // country by the check below.
    await waitFor(() => expect(client.getQueryState(['vehicle', 'V1'])?.status).toBe('success'))
    expect(control<HTMLSelectElement>('toll_country').value).toBe('US')
  })
})
