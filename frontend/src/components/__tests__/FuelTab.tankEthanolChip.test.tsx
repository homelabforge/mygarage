/**
 * The list's LiveLink chip against an edit opened mid-save (ethanol blend fix wave).
 *
 * The form seeds from the row it's opened with. Opened while the chip's save was
 * out, or after it landed but before the list had the figure, it seeded the old
 * blank, and its next save (a note, say) cleared the figure again. Real list,
 * form and hooks over a fake server whose save and list reads can be held.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { render } from '../../__tests__/test-utils'
import FuelTab from '../tabs/FuelTab'

vi.mock('react-i18next', async () => (await import('@/__tests__/i18nEn')).reactI18nextEn({ strict: true }))

const mockedApiGet = vi.fn()
const mockedApiPut = vi.fn()

vi.mock('../../services/api', () => ({
  default: {
    get: (...args: unknown[]) => mockedApiGet(...args),
    post: vi.fn(() => Promise.resolve({ data: {} })),
    put: (...args: unknown[]) => mockedApiPut(...args),
    delete: vi.fn(() => Promise.resolve({ data: {} })),
  },
}))
vi.mock('../../hooks/useUnitPreference', async () => {
  const { METRIC_UNITS } = await import('@/__tests__/factories')
  const preference = () => ({ system: 'metric', showBoth: false, units: METRIC_UNITS, gallonStandard: 'us' })
  return { useUnitPreference: preference, useAccountUnitPreference: preference }
})
vi.mock('../../contexts/AuthContext', () => ({ useAuth: () => ({ user: null }) }))
vi.mock('../../hooks/useTimeFormat', () => ({ useTimeFormat: () => ({ timeFormat: '24h' }) }))
vi.mock('sonner', () => ({ toast: { error: vi.fn(), success: vi.fn(), warning: vi.fn() } }))

import { toast } from 'sonner'

const VIN = 'TEST12345678901234'
const ID = 7
const CHIP = "Save E42 from LiveLink as this fill-up's tank ethanol"

type Held = Array<() => void>

/** What the fake server holds. A held call waits until the case lets it go. */
const server = {
  row: {} as Record<string, unknown>,
  holdSave: false,
  holdList: false,
  heldSaves: [] as Held,
  heldLists: [] as Held,
  saves: [] as Record<string, unknown>[],
}

const wait = (hold: boolean, held: Held): Promise<void> =>
  hold ? new Promise((resolve) => held.push(resolve)) : Promise.resolve()

async function letGo(held: Held): Promise<void> {
  await act(async () => {
    for (const go of held.splice(0)) go()
  })
}

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  server.row = {
    id: ID,
    vin: VIN,
    date: '2026-12-01',
    filled_at: null,
    odometer_km: '1000',
    liters: '40',
    price_per_unit: '1.5',
    price_basis: 'per_volume',
    cost: '60',
    is_full_tank: true,
    is_hauling: false,
    missed_fillup: false,
    tank_ethanol_pct: null,
    notes: null,
    attachment_count: 1,
    lines: [],
  }
  server.holdSave = false
  server.holdList = false
  server.heldSaves = []
  server.heldLists = []
  server.saves = []
  mockedApiGet.mockImplementation(async (url: string) => {
    if (url === `/vehicles/${VIN}`) {
      return { data: { vin: VIN, fuel_type: 'gasoline', fuel_type_secondary: 'e85', is_flex_fuel: true, usage_unit: 'distance' } }
    }
    if (url.startsWith(`/vehicles/${VIN}/fuel?`)) {
      // Read when it's asked, answered when it's let go.
      const records = [{ ...server.row }]
      await wait(server.holdList, server.heldLists)
      return { data: { records, total: 1 } }
    }
    if (url === `/vehicles/${VIN}/fuel/tank-ethanol-suggestions`) {
      const offered = server.row.tank_ethanol_pct == null
      return {
        data: {
          suggestions: offered
            ? [
                {
                  record_id: ID,
                  suggestion: {
                    ethanol_pct: 42,
                    first_read_at: '2026-12-01T10:13:00',
                    minutes_after_fill: null,
                    reading_count: 5,
                    param_key: '52-EthanolFuel',
                    same_day_as_fill: true,
                  },
                },
              ]
            : [],
        },
      }
    }
    if (url === `/vehicles/${VIN}/fuel/tank-ethanol-suggestion`) return { data: { suggestion: null } }
    if (url === `/vehicles/${VIN}/fuel`) return { data: { records: [] } }
    if (url.endsWith('/attachments')) return { data: { attachments: [], total: 0 } }
    return { data: {} }
  })
  mockedApiPut.mockImplementation(async (url: string, body: Record<string, unknown>) => {
    expect(url).toBe(`/vehicles/${VIN}/fuel/${ID}`)
    server.saves.push(body)
    await wait(server.holdSave, server.heldSaves)
    Object.assign(server.row, body)
    return { data: { ...server.row, l_per_100km: null } }
  })
})

afterEach(async () => {
  server.holdSave = false
  server.holdList = false
  await letGo(server.heldSaves)
  await letGo(server.heldLists)
})

const table = (): HTMLElement => screen.getByRole('table')
const chip = (): HTMLElement | null => within(table()).queryByRole('button', { name: CHIP })
const editButton = (): HTMLElement => within(table()).getByRole('button', { name: 'Edit' })
const paperclip = (): HTMLElement => within(table()).getByRole('button', { name: '1 attachment' })
const box = (): HTMLInputElement | null => document.getElementById('tank_ethanol_pct') as HTMLInputElement | null
const drawerForm = (): HTMLFormElement => screen.getByRole('dialog').querySelector('form') as HTMLFormElement

/** The Tank E% cell of the one row. */
function tankCell(): HTMLElement {
  const headers = within(table()).getAllByRole('columnheader')
  const column = headers.findIndex((header) => header.textContent === 'Tank E%')
  expect(column).toBeGreaterThanOrEqual(0)
  return within(within(table()).getAllByRole('row')[1]).getAllByRole('cell')[column]
}

/** Opens the row's edit form and saves a note, untouched otherwise. */
async function saveANote(open: () => HTMLElement): Promise<void> {
  fireEvent.click(open())
  await waitFor(() => expect(box()).toBeInTheDocument())
  fireEvent.change(document.getElementById('notes') as HTMLTextAreaElement, { target: { value: 'receipt found' } })
  fireEvent.submit(drawerForm())
  await waitFor(() => expect(server.saves).toHaveLength(2))
}

describe("the chip's save holds the row until the list has the figure", () => {
  it.each([
    ['Edit', 'the save', editButton],
    ['Edit', 'the refetch', editButton],
    ['the paperclip', 'the save', paperclip],
    ['the paperclip', 'the refetch', paperclip],
  ] as const)('%s, while %s is out, opens on the saved figure, and a note keeps it', async (_entry, held, open) => {
    render(<FuelTab vin={VIN} />)
    await waitFor(() => expect(chip()).toBeInTheDocument())

    server.holdSave = held === 'the save'
    server.holdList = held === 'the refetch'
    fireEvent.click(chip() as HTMLElement)

    if (held === 'the save') {
      await waitFor(() => expect(server.heldSaves).toHaveLength(1))
      // Opened now, the form would seed the blank the save is about to replace.
      expect(open()).toBeDisabled()
      server.holdSave = false
      await letGo(server.heldSaves)
    } else {
      // The save has landed; the list's own read of it hasn't.
      await waitFor(() => expect(server.heldLists.length).toBeGreaterThan(0))
      expect(server.row.tank_ethanol_pct).toBe(42)
    }

    // Let go only once the row shows what was saved.
    await waitFor(() => expect(open()).toBeEnabled())
    expect(tankCell()).toHaveTextContent(/^42$/)
    expect(toast.error).not.toHaveBeenCalled()
    await saveANote(open)
    await waitFor(() => expect(box()).not.toBeInTheDocument())

    expect(server.saves[1]).toMatchObject({ notes: 'receipt found', tank_ethanol_pct: 42 })
    expect(server.row.tank_ethanol_pct).toBe(42)
    server.holdList = false
    await letGo(server.heldLists)
    await waitFor(() => expect(tankCell()).toHaveTextContent(/^42$/))
  })

  it("with no record in the save's answer, the row waits for the list's own read", async () => {
    mockedApiPut.mockImplementation(async (_url: string, body: Record<string, unknown>) => {
      server.saves.push(body)
      Object.assign(server.row, body)
      return { data: {} }
    })
    render(<FuelTab vin={VIN} />)
    await waitFor(() => expect(chip()).toBeInTheDocument())

    const listReads = (): number =>
      mockedApiGet.mock.calls.filter(([url]) => String(url).startsWith(`/vehicles/${VIN}/fuel?`)).length
    const before = listReads()
    server.holdList = true
    fireEvent.click(chip() as HTMLElement)
    await waitFor(() => expect(server.row.tank_ethanol_pct).toBe(42))
    await waitFor(() => expect(server.heldLists.length).toBeGreaterThan(0))
    await act(async () => {})
    expect(editButton()).toBeDisabled()

    server.holdList = false
    await letGo(server.heldLists)
    await waitFor(() => expect(editButton()).toBeEnabled())
    expect(tankCell()).toHaveTextContent(/^42$/)
    // It waited on the read the save already started, not a second one.
    expect(listReads() - before).toBe(1)
  })

  it('a figure cleared on the form after the chip saved it still clears', async () => {
    render(<FuelTab vin={VIN} />)
    await waitFor(() => expect(chip()).toBeInTheDocument())
    fireEvent.click(chip() as HTMLElement)
    await waitFor(() => expect(tankCell()).toHaveTextContent(/^42$/))
    await waitFor(() => expect(editButton()).toBeEnabled())

    fireEvent.click(editButton())
    await waitFor(() => expect(box()?.value).toBe('42'))
    fireEvent.change(box() as HTMLInputElement, { target: { value: '' } })
    fireEvent.submit(drawerForm())
    await waitFor(() => expect(server.saves).toHaveLength(2))

    expect(server.saves[1].tank_ethanol_pct).toBeNull()
    expect(server.row.tank_ethanol_pct).toBeNull()
  })
})
