/**
 * Quick Entry offers what the vehicle page offers, by the same rules
 * (`vehicleLogKinds`). It used to offer every vehicle Fuel Up and Mileage: a
 * fifth wheel got the engine fuel form, never propane, and an odometer it does
 * not have.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, useNavigate } from 'react-router-dom'
import { toast } from 'sonner'

const h = vi.hoisted(() => ({
  vehicles: [] as Array<Record<string, unknown>>,
  online: true,
  loading: false,
  error: false,
  user: { id: 1 } as { id: number } | null,
}))

// The saved toast names its record kind, so the t mock shows the label it was given.
vi.mock('react-i18next', () => {
  const t = (key: string, options?: { type?: string }): string =>
    options?.type !== undefined ? `${key}[${options.type}]` : key
  const i18n = { language: 'en', changeLanguage: () => Promise.resolve() }
  return {
    useTranslation: () => ({ t, i18n }),
    Trans: ({ children }: { children: React.ReactNode }) => children,
    initReactI18next: { type: '3rdParty', init: () => {} },
  }
})
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
vi.mock('../../hooks/useOnlineStatus', () => ({ useOnlineStatus: () => h.online }))
vi.mock('../../hooks/queries/useQuickEntryVehicles', () => ({
  useQuickEntryVehicles: () => ({
    data: h.vehicles,
    isLoading: h.loading,
    isError: h.error,
    isFetching: false,
    refetch: vi.fn(),
  }),
}))
vi.mock('../../contexts/AuthContext', () => ({ useAuth: () => ({ user: h.user }) }))

// Each form is its own suite; here only which one opens matters.
vi.mock('../../components/FuelRecordForm', () => ({ default: () => <div>form:fuel</div> }))
vi.mock('../../components/PropaneRecordForm', () => ({ default: () => <div>form:propane</div> }))
vi.mock('../../components/DEFRecordForm', () => ({ default: () => <div>form:def</div> }))
vi.mock('../../components/ServiceVisitForm', () => ({ default: () => <div>form:service</div> }))
vi.mock('../../components/OdometerRecordForm', () => ({ default: () => <div>form:odometer</div> }))
vi.mock('../../components/HoursRecordForm', () => ({ default: () => <div>form:hours</div> }))
// The new ones show the vin they were given, and a save or close to press.
vi.mock('../../components/NoteForm', () => ({
  default: ({ vin, onSuccess }: { vin: string; onSuccess: () => void }) => (
    <div>
      <span>{`form:note:${vin}`}</span>
      <button onClick={onSuccess}>save-form</button>
    </div>
  ),
}))
vi.mock('../../components/SpotRentalForm', () => ({
  default: ({ vin, onSuccess }: { vin: string; onSuccess: () => void }) => (
    <div>
      <span>{`form:spotRental:${vin}`}</span>
      <button onClick={onSuccess}>save-form</button>
    </div>
  ),
}))
vi.mock('../../components/quick-entry/QuickTireCheck', () => ({
  default: ({ vin, onClose }: { vin: string; onClose: () => void }) => (
    <div>
      <span>{`form:tires:${vin}`}</span>
      <button onClick={onClose}>close-form</button>
    </div>
  ),
}))
vi.mock('../../components/quick-entry/QuickBrakeLog', () => ({
  default: ({ vin, onClose }: { vin: string; onClose: () => void }) => (
    <div>
      <span>{`form:brakes:${vin}`}</span>
      <button onClick={onClose}>close-form</button>
    </div>
  ),
}))

import QuickEntry, { ACTION_ALIASES } from '../QuickEntry'

const VIN = 'VIN00000000000001'

const vehicle = (over: Record<string, unknown>) => ({
  vin: VIN,
  nickname: 'Test',
  year: 2023,
  make: 'Make',
  model: 'Model',
  vehicle_type: 'Car',
  usage_unit: 'distance',
  secondary_usage_enabled: false,
  fuel_type: 'gasoline',
  fuel_type_secondary: null,
  thumbnail_url: null,
  effective_wheel_layout: 'four',
  ...over,
})

// A fifth wheel's row as the API sends it: tandem axles, brakes on.
const fifthWheel = () =>
  vehicle({ vehicle_type: 'FifthWheel', fuel_type: null, effective_wheel_layout: 'trailer_tandem', brakes_tracked: true })
const FIFTH_WHEEL_OFFERS = ['propane', 'serviceVisit', 'tireCheck', 'brakes', 'note', 'spotRental']
const CAR_OFFERS = ['fuelUp', 'serviceVisit', 'mileage', 'tireCheck', 'brakes', 'note']

function renderAt(url = '/quick-entry'): void {
  render(
    <MemoryRouter initialEntries={[url]}>
      <QuickEntry />
    </MemoryRouter>,
  )
}

/** The action buttons, by their title key, in the order shown. */
const offered = (): string[] =>
  screen
    .getAllByRole('button')
    .map((b) => b.textContent?.match(/quickEntry\.(\w+?)(?=quickEntry|$)/)?.[1] ?? '')
    .filter(Boolean)

/** A button that follows a deep link, the way a PWA shortcut would. */
function GoTo({ to }: { to: string }): React.ReactElement {
  const navigate = useNavigate()
  return <button onClick={() => navigate(to)}>go</button>
}

/** Whatever entry is open, if any. */
const openForm = (): HTMLElement | null => screen.queryByText(/^form:/)

beforeEach(() => {
  h.vehicles = []
  h.online = true
  h.loading = false
  h.error = false
  h.user = { id: 1 }
  sessionStorage.clear()
  vi.mocked(toast.success).mockClear()
})

describe('QuickEntry actions follow the vehicle', () => {
  it('offers a fifth wheel propane and service, and no fuel or mileage', () => {
    h.vehicles = [fifthWheel()]
    renderAt()

    expect(offered()).toEqual(FIFTH_WHEEL_OFFERS)
  })

  it('offers a motorhome fuel and propane, service and mileage', () => {
    h.vehicles = [vehicle({ vehicle_type: 'RV' })]
    renderAt()

    expect(offered()).toEqual([
      'fuelUp',
      'propane',
      'serviceVisit',
      'mileage',
      'tireCheck',
      'brakes',
      'note',
      'spotRental',
    ])
  })

  it('offers a diesel DEF beside its fuel', () => {
    h.vehicles = [vehicle({ vehicle_type: 'Truck', fuel_type: 'diesel' })]
    renderAt()

    expect(offered()).toEqual(['fuelUp', 'def', 'serviceVisit', 'mileage', 'tireCheck', 'brakes', 'note'])
  })

  it('offers an hours-only machine hours instead of mileage', () => {
    h.vehicles = [vehicle({ vehicle_type: 'Tractor', usage_unit: 'hours' })]
    renderAt()

    expect(offered()).toEqual(['fuelUp', 'serviceVisit', 'engineHours', 'tireCheck', 'brakes', 'note'])
  })

  it('offers a vehicle whose type the app does not know the full logging set', () => {
    // The API reads an unknown stored type as null; the vehicle is still motorized.
    h.vehicles = [vehicle({ vehicle_type: null })]
    renderAt()

    expect(offered()).toEqual(CAR_OFFERS)
  })

  it('offers mileage, not hours, when the usage mode is unknown (guard)', () => {
    // Guard, passes at t=0: an unknown usage mode falls back to distance.
    // Mutant: make getUsageTracking fall back to hours instead.
    h.vehicles = [vehicle({ usage_unit: null })]
    renderAt()

    expect(offered()).toEqual(CAR_OFFERS)
  })

  it('offers a car tire check, brakes and a note', () => {
    h.vehicles = [vehicle({})]
    renderAt()

    expect(offered()).toEqual(CAR_OFFERS)
  })

  it('offers a fifth wheel a note, a spot rental, the tire check and brakes', () => {
    h.vehicles = [fifthWheel()]
    renderAt()

    expect(offered()).toContain('note')
    expect(offered()).toContain('spotRental')
    expect(offered()).toContain('tireCheck')
    expect(offered()).toContain('brakes')
  })

  it('offers a none-layout car no tires or brakes', () => {
    h.vehicles = [vehicle({ effective_wheel_layout: 'none' })]
    renderAt()

    expect(offered()).toEqual(['fuelUp', 'serviceVisit', 'mileage', 'note'])
  })

  it('opens the propane form from the propane button', async () => {
    h.vehicles = [fifthWheel()]
    renderAt()

    await userEvent.click(screen.getByRole('button', { name: /quickEntry\.propane\b/ }))

    expect(screen.getByText('form:propane')).toBeInTheDocument()
  })

  it('opens the tire check from its button', async () => {
    h.vehicles = [vehicle({})]
    renderAt()

    await userEvent.click(screen.getByRole('button', { name: /quickEntry\.tireCheck\b/ }))
    expect(screen.getByText(`form:tires:${VIN}`)).toBeInTheDocument()

    // The drawer toasts its own save, so closing it just closes it.
    await userEvent.click(screen.getByText('close-form'))
    expect(openForm()).not.toBeInTheDocument()
    expect(toast.success).not.toHaveBeenCalled()
  })

  it('opens the note form', async () => {
    h.vehicles = [vehicle({})]
    renderAt()

    await userEvent.click(screen.getByRole('button', { name: /quickEntry\.note\b/ }))
    expect(screen.getByText(`form:note:${VIN}`)).toBeInTheDocument()

    await userEvent.click(screen.getByText('save-form'))
    expect(toast.success).toHaveBeenCalledWith('quickEntry.recordSaved[quickEntry.noteRecord]')
    expect(openForm()).not.toBeInTheDocument()
  })

  it('opens the spot rental form on an RV', async () => {
    h.vehicles = [vehicle({ vehicle_type: 'RV' })]
    renderAt()

    await userEvent.click(screen.getByRole('button', { name: /quickEntry\.spotRental\b/ }))
    expect(screen.getByText(`form:spotRental:${VIN}`)).toBeInTheDocument()

    await userEvent.click(screen.getByText('save-form'))
    expect(toast.success).toHaveBeenCalledWith('quickEntry.recordSaved[quickEntry.spotRentalRecord]')
    expect(openForm()).not.toBeInTheDocument()
  })

  it('shows the offline banner when offline', () => {
    h.online = false
    h.vehicles = [vehicle({})]
    renderAt()

    const banner = screen.getByText('offlineBanner.message')
    // At the top, before anything on the page.
    expect(banner.compareDocumentPosition(screen.getByText('quickEntry.title'))).toBe(
      Node.DOCUMENT_POSITION_FOLLOWING,
    )
  })
})

describe('QuickEntry deep links follow the vehicle', () => {
  it('reads the "add fuel" shortcut as propane on a fifth wheel', () => {
    h.vehicles = [fifthWheel()]
    renderAt('/quick-entry?action=add-fuel')

    expect(screen.getByText('form:propane')).toBeInTheDocument()
    expect(screen.queryByText('form:fuel')).not.toBeInTheDocument()
  })

  it('opens nothing for the odometer shortcut on a trailer', () => {
    h.vehicles = [fifthWheel()]
    renderAt('/quick-entry?action=odometer')

    expect(screen.queryByText('form:odometer')).not.toBeInTheDocument()
  })

  it('still opens the fuel form for a car', () => {
    h.vehicles = [vehicle({})]
    renderAt('/quick-entry?action=add-fuel')

    expect(screen.getByText('form:fuel')).toBeInTheDocument()
  })

  it('opens the tire check for ?action=tires on a car', () => {
    h.vehicles = [vehicle({})]
    renderAt('/quick-entry?action=tires')

    expect(screen.getByText(`form:tires:${VIN}`)).toBeInTheDocument()
  })

  it('opens the tire check for tires on a fifth wheel', () => {
    h.vehicles = [fifthWheel()]
    renderAt('/quick-entry?action=tires')

    expect(screen.getByText(`form:tires:${VIN}`)).toBeInTheDocument()
  })

  it('opens the brake log for brakes on a braked fifth wheel', () => {
    // Fails on main, where a trailer gets no brakes at all. It also kills a mutant
    // that keeps a trailer's Brakes button but drops its brakes link.
    h.vehicles = [fifthWheel()]
    renderAt('/quick-entry?action=brakes')

    expect(screen.getByText(`form:brakes:${VIN}`)).toBeInTheDocument()
  })

  it('drops ?action=brakes on a trailer without brakes', () => {
    // Brake Type None, or a plain trailer with none set: tires yes, brakes no.
    const CAR_VIN = 'VIN00000000000002'
    h.vehicles = [
      vehicle({ vehicle_type: 'Trailer', fuel_type: null, effective_wheel_layout: 'trailer_single', brakes_tracked: false }),
      vehicle({ vin: CAR_VIN, nickname: 'Car' }),
    ]
    renderAt(`/quick-entry?action=brakes&vin=${VIN}`)
    expect(openForm()).not.toBeInTheDocument()
    expect(offered()).toEqual(['serviceVisit', 'tireCheck', 'note'])

    // Dropped, not held: picking a car with brakes doesn't open them out of nowhere.
    fireEvent.change(screen.getByRole('combobox'), { target: { value: CAR_VIN } })

    expect(openForm()).not.toBeInTheDocument()
    expect(offered()).toEqual(CAR_OFFERS)
  })

  it('drops a link the linked vehicle cannot log, so picking another opens nothing', () => {
    const CAR_VIN = 'VIN00000000000002'
    h.vehicles = [fifthWheel(), vehicle({ vin: CAR_VIN, nickname: 'Car' })]
    renderAt(`/quick-entry?action=odometer&vin=${VIN}`)
    expect(openForm()).not.toBeInTheDocument()

    fireEvent.change(screen.getByRole('combobox'), { target: { value: CAR_VIN } })

    expect(openForm()).not.toBeInTheDocument()
    expect(offered()).toEqual(CAR_OFFERS)
  })

  it('holds a shortcut with no vehicle until one is picked', () => {
    // A home-screen shortcut names no vin; with two vehicles the person picks one first.
    const CAR_VIN = 'VIN00000000000002'
    h.vehicles = [fifthWheel(), vehicle({ vin: CAR_VIN, nickname: 'Car' })]
    renderAt('/quick-entry?action=add-fuel')
    expect(openForm()).not.toBeInTheDocument()

    fireEvent.change(screen.getByRole('combobox'), { target: { value: CAR_VIN } })

    expect(screen.getByText('form:fuel')).toBeInTheDocument()
  })

  it('drops a link vin that is none of the vehicles, and holds the action for the one picked', () => {
    // A mistyped or sold vehicle's vin used to leave the picker blank over a
    // service-and-note menu for a vehicle that isn't there.
    const CAR_VIN = 'VIN00000000000002'
    h.vehicles = [fifthWheel(), vehicle({ vin: CAR_VIN, nickname: 'Car' })]
    renderAt('/quick-entry?action=add-fuel&vin=VIN0000000000000')

    expect(screen.queryByText('quickEntry.serviceVisit')).not.toBeInTheDocument()
    expect(screen.getByRole('combobox')).toHaveValue('')

    fireEvent.change(screen.getByRole('combobox'), { target: { value: CAR_VIN } })

    expect(screen.getByText('form:fuel')).toBeInTheDocument()
  })

  it('lands a one-vehicle account on its vehicle when the link vin is wrong', () => {
    h.vehicles = [vehicle({})]
    renderAt('/quick-entry?action=add-fuel&vin=VIN0000000000000')

    expect(screen.getByText('form:fuel')).toBeInTheDocument()
  })

  it('drops a wrong vin from a link followed while the page is open', async () => {
    const CAR_VIN = 'VIN00000000000002'
    h.vehicles = [fifthWheel(), vehicle({ vin: CAR_VIN, nickname: 'Car' })]
    render(
      <MemoryRouter initialEntries={['/quick-entry']}>
        <QuickEntry />
        <GoTo to="/quick-entry?action=note&vin=VIN0000000000000" />
      </MemoryRouter>,
    )

    await userEvent.click(screen.getByText('go'))

    expect(screen.queryByText('quickEntry.serviceVisit')).not.toBeInTheDocument()
    expect(screen.getByRole('combobox')).toHaveValue('')
  })

  it.each([
    ['loading', 'loading'],
    ['a failed load that retries', 'error'],
  ] as const)('keeps a link vin through %s', (_label, state) => {
    const CAR_VIN = 'VIN00000000000002'
    h[state] = true
    const { rerender } = render(
      <MemoryRouter initialEntries={[`/quick-entry?action=add-fuel&vin=${CAR_VIN}`]}>
        <QuickEntry />
      </MemoryRouter>,
    )

    h[state] = false
    h.vehicles = [fifthWheel(), vehicle({ vin: CAR_VIN, nickname: 'Car' })]
    rerender(
      <MemoryRouter initialEntries={[`/quick-entry?action=add-fuel&vin=${CAR_VIN}`]}>
        <QuickEntry />
      </MemoryRouter>,
    )

    expect(screen.getByText('form:fuel')).toBeInTheDocument()
  })

  it('opens nothing for a spot rental on a car', () => {
    h.vehicles = [vehicle({})]
    renderAt('/quick-entry?action=spot-rental')

    expect(openForm()).not.toBeInTheDocument()
    expect(offered()).toEqual(CAR_OFFERS)
  })

  it('opens DEF for ?action=def on a diesel', () => {
    h.vehicles = [vehicle({ vehicle_type: 'Truck', fuel_type: 'diesel' })]
    renderAt('/quick-entry?action=def')

    expect(screen.getByText('form:def')).toBeInTheDocument()
  })

  it('reads only its own aliases, never an Object.prototype name', async () => {
    // A link to ?action=constructor is a name it doesn't know, so the open note stays.
    h.vehicles = [vehicle({})]
    render(
      <MemoryRouter initialEntries={['/quick-entry?action=note']}>
        <QuickEntry />
        <GoTo to="/quick-entry?action=constructor" />
      </MemoryRouter>,
    )
    expect(screen.getByText(`form:note:${VIN}`)).toBeInTheDocument()

    await userEvent.click(screen.getByText('go'))
    expect(screen.getByText(`form:note:${VIN}`)).toBeInTheDocument()
  })

  it('reads the action in any case', () => {
    h.vehicles = [vehicle({})]
    renderAt('/quick-entry?action=Tire-Check')

    expect(screen.getByText(`form:tires:${VIN}`)).toBeInTheDocument()
  })

  it('every entry kind has a deep link', () => {
    expect([...new Set(Object.values(ACTION_ALIASES))].sort()).toEqual(
      ['brakes', 'def', 'fuel', 'hours', 'note', 'odometer', 'propane', 'service', 'spotRental', 'tires'],
    )
  })

  // A diesel motorhome that tracks hours too logs every kind, so each link opens.
  it.each([
    ['fuel', 'fuel'],
    ['add-fuel', 'fuel'],
    ['def', 'def'],
    ['add-def', 'def'],
    ['propane', 'propane'],
    ['add-propane', 'propane'],
    ['service', 'service'],
    ['add-service', 'service'],
    ['odometer', 'odometer'],
    ['add-odometer', 'odometer'],
    ['hours', 'hours'],
    ['add-hours', 'hours'],
    ['engine-hours', 'hours'],
    ['tires', 'tires'],
    ['tire-check', 'tires'],
    ['brakes', 'brakes'],
    ['brake-check', 'brakes'],
    ['note', 'note'],
    ['add-note', 'note'],
    ['spot-rental', 'spotRental'],
    ['add-spot-rental', 'spotRental'],
  ])('?action=%s opens the %s entry', (action, kind) => {
    h.vehicles = [
      vehicle({ vehicle_type: 'RV', fuel_type: 'diesel', secondary_usage_enabled: true }),
    ]
    renderAt(`/quick-entry?action=${action}&vin=${VIN}`)

    expect(openForm()?.textContent).toMatch(new RegExp(`^form:${kind}(:${VIN})?$`))
  })
})

// Opening Quick Entry counts as this session's trip there, so Dashboard stays put after.
describe('QuickEntry marks the session', () => {
  it('for the signed-in user', () => {
    renderAt()

    expect(sessionStorage.getItem('qe_redirected:1')).toBe('1')
  })

  it('for this browser with sign-in off', () => {
    h.user = null
    renderAt()

    expect(sessionStorage.getItem('qe_redirected:device')).toBe('1')
  })

  // A private window or blocked site data throws on any storage write.
  it('still opens when the browser keeps nothing', () => {
    h.user = null
    h.vehicles = [vehicle({})]
    const refuse = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('SecurityError')
    })
    try {
      renderAt()

      expect(offered()).toEqual(CAR_OFFERS)
    } finally {
      refuse.mockRestore()
    }
  })
})
