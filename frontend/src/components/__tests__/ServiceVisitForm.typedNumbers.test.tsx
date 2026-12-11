/**
 * The service form's numbers are typed text read in the user's language
 * (G5a-12). They used to be native number boxes read with parseFloat, so what
 * a German typed depended on the browser: "12,50" either came through or
 * read as blank and the cost was dropped.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import type { ReactNode } from 'react'
import { act, screen, fireEvent, waitFor } from '@testing-library/react'
import { render } from '../../__tests__/test-utils'
import { setActiveDecimalSeparator, setActiveLocale } from '@/constants/i18n'
import ServiceVisitForm from '../ServiceVisitForm'
import type { Supply } from '../../types/supplies'

const mockedApiGet = vi.fn()
const mockedApiPost = vi.fn().mockResolvedValue({ data: {} })

vi.mock('../../services/api', () => ({
  default: {
    get: (...args: unknown[]) => mockedApiGet(...args),
    post: (...args: unknown[]) => mockedApiPost(...args),
    put: vi.fn().mockResolvedValue({ data: {} }),
  },
}))

vi.mock('../../hooks/useUnitPreference', async () => {
  const { METRIC_UNITS } = await import('@/__tests__/factories')
  const unitPreference = () => ({ system: 'metric', showBoth: false, units: METRIC_UNITS, gallonStandard: 'us' })
  return { useUnitPreference: unitPreference, useAccountUnitPreference: unitPreference }
})

// Keeps interpolated values, so a row's name can be checked for its supply.
vi.mock('react-i18next', () => {
  const t = (key: string, options?: Record<string, unknown>): string => {
    const values = Object.entries(options ?? {}).map(([name, value]) => `${name}=${String(value)}`)
    return values.length > 0 ? `${key}(${values.join(', ')})` : key
  }
  const i18n = { language: 'en', changeLanguage: () => Promise.resolve() }
  return {
    useTranslation: () => ({ t, i18n }),
    Trans: ({ children }: { children: ReactNode }) => children,
    initReactI18next: { type: '3rdParty', init: () => {} },
  }
})

vi.mock('../../hooks/useReminders', () => ({
  useMaintenanceTypes: () => ({ data: [] }),
  invalidateMaintenanceQueries: () => {},
}))
vi.mock('../../hooks/useCurrencyPreference', () => ({
  useCurrencyPreference: () => ({ currencyCode: 'EUR', locale: 'de-DE', formatCurrency: () => '0,00 €' }),
}))

const OIL_FILTER: Supply = {
  id: 1, name: 'Oil Filter', unit_type: 'count', avg_unit_cost: '10.00', on_hand: '20', is_active: true,
  is_negative: false, created_at: '2026-01-01T00:00:00', category: null, notes: null, part_number: null,
  updated_at: null, vin: null,
}
const COOLANT: Supply = { ...OIL_FILTER, id: 2, name: 'Coolant', unit_type: 'volume', volume_unit: 'L' }

vi.mock('../../hooks/queries/useSupplies', () => ({
  useSupplies: () => ({ data: { supplies: [OIL_FILTER, COOLANT], total: 2 }, isSuccess: true, isLoading: false, isError: false }),
}))
// The line items' recall and warranty pickers; nothing to offer here.
vi.mock('../../hooks/queries/useRecallRecords', () => ({ useRecallRecords: () => ({ data: { recalls: [] } }) }))
vi.mock('../../hooks/queries/useWarrantyRecords', () => ({ useWarrantyRecords: () => ({ data: [] }) }))
vi.mock('../VendorSearch', () => ({ default: () => <div data-testid="vendor-search" /> }))
vi.mock('../RecordAttachmentUpload', () => ({ default: () => <div /> }))
vi.mock('../RecordAttachmentList', () => ({ default: () => <div /> }))
vi.mock('sonner', () => ({ toast: { error: vi.fn(), success: vi.fn() } }))

const drawerForm = (): HTMLFormElement => screen.getByRole('dialog').querySelector('form') as HTMLFormElement
const type = (el: HTMLElement, value: string) => fireEvent.change(el, { target: { value } })
// By placeholder and by the box under the label text, so the parsing cases go
// red on main for the parsing and not for the missing label wiring.
const description = () => screen.getByPlaceholderText('lineItemEditor.misc.typeOrSelect')
const cost = () =>
  screen.getByText('lineItemEditor.costPartsLabor').parentElement?.querySelector('input') as HTMLInputElement

type Posted = {
  odometer_km?: number
  engine_hours?: number
  tax_amount?: number
  shop_supplies?: number
  misc_fees?: number
  line_items: { cost?: number; supplies_used: { supply_id: number; quantity: number }[] }[]
}

async function submitAndRead(): Promise<Posted> {
  fireEvent.submit(drawerForm())
  await waitFor(() => expect(mockedApiPost).toHaveBeenCalled())
  return mockedApiPost.mock.calls.at(-1)?.[1] as Posted
}

beforeEach(() => {
  vi.clearAllMocks()
  // Dual-metered, so both the odometer and the hours box show.
  mockedApiGet.mockImplementation((url: string) =>
    Promise.resolve(
      url === '/vehicles/TEST123'
        ? { data: { vin: 'TEST123', usage_unit: 'distance', secondary_usage_enabled: true } }
        : { data: { items: [] } }
    )
  )
})

// Still on screen here, and a language switch re-renders its number boxes.
afterEach(() => {
  act(() => {
    setActiveDecimalSeparator(null)
    setActiveLocale('en')
  })
})

describe('ServiceVisitForm: numbers read in the user language', () => {
  it('finds the line-item description and cost by their labels', async () => {
    render(<ServiceVisitForm vin="TEST123" onClose={vi.fn()} onSuccess={vi.fn()} />)
    expect(screen.getByLabelText(/lineItemEditor\.misc\.descriptionLabel/)).toBe(description())
    expect(screen.getByLabelText('lineItemEditor.costPartsLabor')).toHaveAttribute('inputmode', 'decimal')
    // The vehicle tracks hours too, so its hours box shows once the vehicle fetch lands.
    await screen.findByLabelText(/common:engineHours/)
  })

  it('de: a 12,50 line-item cost saves 12.5', async () => {
    setActiveLocale('de')
    render(<ServiceVisitForm vin="TEST123" onClose={vi.fn()} onSuccess={vi.fn()} />)
    type(description(), 'Ölwechsel')
    type(cost(), '12,50')
    const body = await submitAndRead()
    expect(body.line_items[0].cost).toBe(12.5)
  })

  it('a typed abc cost says the cost is not a number and posts nothing', async () => {
    render(<ServiceVisitForm vin="TEST123" onClose={vi.fn()} onSuccess={vi.fn()} />)
    type(description(), 'Oil change')
    type(cost(), 'abc')
    fireEvent.submit(drawerForm())
    expect(await screen.findByText('service.lineItemCostInvalid(number=1)')).toBeInTheDocument()
    expect(mockedApiPost).not.toHaveBeenCalled()
  })

  it('de: the visit odometer, hours, tax and fees read with a comma decimal', async () => {
    setActiveLocale('de')
    render(<ServiceVisitForm vin="TEST123" onClose={vi.fn()} onSuccess={vi.fn()} />)
    type(description(), 'Ölwechsel')
    // 72.420 is grouping in German, so 72420 km, not 72.42.
    type(screen.getByLabelText(/common:mileage/), '72.420')
    type(await screen.findByLabelText(/common:engineHours/), '812,4')
    type(screen.getByLabelText('service.tax'), '12,50')
    type(screen.getByLabelText('service.shopSupplies'), '3,25')
    type(screen.getByLabelText('service.miscFees'), '1,5')
    const body = await submitAndRead()
    expect(body.odometer_km).toBe(72420)
    expect(body.engine_hours).toBe(812.4)
    expect(body.tax_amount).toBe(12.5)
    expect(body.shop_supplies).toBe(3.25)
    expect(body.misc_fees).toBe(1.5)
  })

  it('a Number format switch reads a hinted supply quantity the new way and keeps the other row\'s number', async () => {
    // #332: both rows change in one switch, before the form re-renders. The visit's own
    // amounts allow at most two decimals, so only the supply quantities can hold "0.946".
    render(<ServiceVisitForm vin="TEST123" onClose={vi.fn()} onSuccess={vi.fn()} />)
    type(description(), 'Oil change')
    fireEvent.click(screen.getByRole('button', { name: /suppliesAddRow/ }))
    fireEvent.click(screen.getByRole('button', { name: /suppliesAddRow/ }))
    const filter = screen.getByRole('textbox', { name: 'service.suppliesQuantityOf(supply=Oil Filter)' })
    const coolant = screen.getByRole('textbox', { name: 'service.suppliesQuantityOf(supply=Coolant)' })
    // Read as 1000, with the hint up; and 0.946 L.
    type(filter, '1,000')
    type(coolant, '0.946')
    act(() => {
      setActiveDecimalSeparator('comma')
    })
    expect(filter).toHaveValue('1,000')
    expect(coolant).toHaveValue('0,946')
    const body = await submitAndRead()
    expect(body.line_items[0].supplies_used).toEqual([
      { supply_id: 1, quantity: 1 },
      { supply_id: 2, quantity: 0.946 },
    ])
  })

  it('a visit amount that is not a number is refused on the field', async () => {
    render(<ServiceVisitForm vin="TEST123" onClose={vi.fn()} onSuccess={vi.fn()} />)
    type(description(), 'Oil change')
    // A supply puts the fee breakdown on screen, which reads the NaN too and mustn't print it.
    fireEvent.click(screen.getByRole('button', { name: /suppliesAddRow/ }))
    type(screen.getByRole('textbox', { name: 'service.suppliesQuantityOf(supply=Oil Filter)' }), '1')
    type(screen.getByLabelText('service.tax'), 'abc')
    expect(screen.getByText('service.suppliesTotal:')).toBeInTheDocument()
    expect(screen.getByRole('dialog').textContent).not.toContain('NaN')
    fireEvent.submit(drawerForm())
    expect(await screen.findByText('common:mustBeANumber')).toBeInTheDocument()
    expect(screen.getByLabelText('service.tax')).toHaveValue('abc')
    expect(mockedApiPost).not.toHaveBeenCalled()
  })

  it('each supply row names its quantity box and remove button after the supply', async () => {
    setActiveLocale('de')
    render(<ServiceVisitForm vin="TEST123" onClose={vi.fn()} onSuccess={vi.fn()} />)
    type(description(), 'Ölwechsel')
    fireEvent.click(screen.getByRole('button', { name: /suppliesAddRow/ }))
    fireEvent.click(screen.getByRole('button', { name: /suppliesAddRow/ }))
    const filter = screen.getByRole('textbox', { name: 'service.suppliesQuantityOf(supply=Oil Filter)' })
    const coolant = screen.getByRole('textbox', { name: 'service.suppliesQuantityOf(supply=Coolant)' })
    expect(screen.getByRole('button', { name: 'service.suppliesRemoveNamed(supply=Oil Filter)' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'service.suppliesRemoveNamed(supply=Coolant)' })).toBeInTheDocument()

    type(filter, '1')
    type(coolant, '1,5')
    const body = await submitAndRead()
    expect(body.line_items[0].supplies_used).toEqual([
      { supply_id: 1, quantity: 1 },
      { supply_id: 2, quantity: 1.5 },
    ])
  })

  it('removing a supply row keeps what the row below it holds', async () => {
    render(<ServiceVisitForm vin="TEST123" onClose={vi.fn()} onSuccess={vi.fn()} />)
    type(description(), 'Oil change')
    fireEvent.click(screen.getByRole('button', { name: /suppliesAddRow/ }))
    fireEvent.click(screen.getByRole('button', { name: /suppliesAddRow/ }))
    type(screen.getByRole('textbox', { name: 'service.suppliesQuantityOf(supply=Oil Filter)' }), '2')
    type(screen.getByRole('textbox', { name: 'service.suppliesQuantityOf(supply=Coolant)' }), '1.75')
    fireEvent.click(screen.getByRole('button', { name: 'service.suppliesRemoveNamed(supply=Oil Filter)' }))
    expect(screen.getByRole('textbox', { name: 'service.suppliesQuantityOf(supply=Coolant)' })).toHaveValue('1.75')
    const body = await submitAndRead()
    expect(body.line_items[0].supplies_used).toEqual([{ supply_id: 2, quantity: 1.75 }])
  })
})

// #332 review F-2: a vehicle type that stops being motorized hides the odometer and
// hour meter, but the form keeps their text. A Number format switch while they're
// hidden must not bring 1.200 back reading as 1200.
describe('ServiceVisitForm: an odometer and hours a vehicle type hid', () => {
  const form = (vehicleType: string) => (
    <ServiceVisitForm vin="TEST123" vehicleType={vehicleType as never} onClose={vi.fn()} onSuccess={vi.fn()} />
  )

  it('come back in the new notation and send the same numbers', async () => {
    const view = render(form('Car'))
    type(description(), 'Oil change')
    type(screen.getByLabelText(/common:mileage/), '1.200')
    // Read as 1500 with the hint up, so the switch reads it the new way.
    type(await screen.findByLabelText(/common:engineHours/), '1,500')
    view.rerender(form('Trailer'))
    expect(screen.queryByLabelText(/common:mileage/)).toBeNull()
    expect(screen.queryByLabelText(/common:engineHours/)).toBeNull()
    act(() => {
      setActiveDecimalSeparator('comma')
    })
    view.rerender(form('Car'))

    expect(screen.getByLabelText(/common:mileage/)).toHaveValue('1,200')
    expect(screen.getByLabelText(/common:engineHours/)).toHaveValue('1,500')
    const body = await submitAndRead()
    expect(body.odometer_km).toBe(1.2)
    expect(body.engine_hours).toBe(1.5)
  })
  // #332 review R1-M3: a hidden box can't show its error, so it can't block the
  // save either. A meter the form doesn't show stays out of what it sends.
  it("don't block the save or get sent while they're hidden", async () => {
    const view = render(form('Car'))
    type(description(), 'Oil change')
    // Below zero, and an error nobody can see once the box is gone.
    type(screen.getByLabelText(/common:mileage/), '-5')
    // Reads 1.234 after the switch: one decimal too many for an hour meter.
    type(await screen.findByLabelText(/common:engineHours/), '1,234')
    view.rerender(form('Trailer'))
    act(() => {
      setActiveDecimalSeparator('comma')
    })

    // Undefined, so it never makes it into the request.
    const body = await submitAndRead()
    expect(body.odometer_km).toBeUndefined()
    expect(body.engine_hours).toBeUndefined()
  })
})
