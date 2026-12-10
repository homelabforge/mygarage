import { describe, it, expect, vi, afterEach } from 'vitest'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { act, fireEvent, screen } from '@testing-library/react'
import { setActiveDecimalSeparator } from '@/constants/i18n'
import { render } from '../../__tests__/test-utils'
import type { ServiceVisitFormLineItem } from '../../types/serviceVisit'

vi.mock('../../hooks/useCurrencyPreference', () => ({
  useCurrencyPreference: () => ({ formatCurrency: (n: number) => `$${n}` }),
}))
vi.mock('../../hooks/useReminders', () => ({
  useMaintenanceTypes: () => ({ data: [] }),
}))

import LineItemEditor from '../LineItemEditor'

/**
 * The line cost is what the shop charged, parts and labor (#302/#306/#307).
 * It used to say "Labor / shop cost", which sent dealer parts through the
 * Supplies picker instead. Supplies are the household's own stock.
 */

const item: ServiceVisitFormLineItem = {
  tempId: -1,
  description: 'Oil change',
  category: 'Maintenance',
  cost: undefined,
  notes: '',
  is_inspection: false,
  inspection_result: '',
  inspection_severity: '',
  triggered_by_inspection_id: undefined,
  is_recall: false,
  recall_id: null,
  is_warranty: false,
  warranty_id: null,
  supplies_used: [],
}

function renderEditor({ partsCost = 0 }: { partsCost?: number } = {}): void {
  render(
    <LineItemEditor
      item={item}
      index={0}
      partsCost={partsCost}
      vin="V1"
      supplies={[]}
      unitsBySupplyId={new Map()}
      failedInspections={[]}
      onChange={vi.fn()}
      onRemove={vi.fn()}
      categories={['Maintenance']}
    />,
  )
}

const LOCALES = resolve(__dirname, '..', '..', 'locales', 'en')
const en = (ns: string): Record<string, unknown> =>
  JSON.parse(readFileSync(resolve(LOCALES, `${ns}.json`), 'utf8')) as Record<string, unknown>
const at = (bundle: Record<string, unknown>, key: string): unknown =>
  key.split('.').reduce<unknown>((node, part) => (node as Record<string, unknown> | undefined)?.[part], bundle)

describe('LineItemEditor line cost says parts and labor', () => {
  it('labels the cost field from the parts + labor key', () => {
    renderEditor()
    expect(screen.getByLabelText('lineItemEditor.costPartsLabor')).toHaveAttribute('id', 'line-item-0-cost')
    expect(screen.queryByText('lineItemEditor.cost')).not.toBeInTheDocument()
  })

  it('leaves the own-stock hint to the visit form, even on the first line item', () => {
    renderEditor()
    expect(screen.getByText('service.suppliesUsed')).toBeInTheDocument()
    expect(screen.queryByText('service.suppliesOwnStockHint')).not.toBeInTheDocument()
  })

  it('captions the supplies under the cost as Supplies, not Parts', () => {
    renderEditor({ partsCost: 9.52 })
    expect(screen.getByText('lineItemEditor.suppliesCost')).toBeInTheDocument()
    expect(screen.queryByText('lineItemEditor.partsCost')).not.toBeInTheDocument()
  })
})

describe('line cost copy (English)', () => {
  it('reads "Cost (parts + labor)" and the hint sends shop parts to the cost', () => {
    const vehicles = en('vehicles')
    expect(at(vehicles, 'lineItemEditor.costPartsLabor')).toBe('Cost (parts + labor)')
    expect(at(en('forms'), 'service.suppliesOwnStockHint')).toBe(
      'Supplies come out of your own stock. Parts the shop supplied go in the cost.',
    )
    // The read views say the same thing as the editor.
    expect(at(vehicles, 'serviceList.detail.partsLabor')).toBe('Parts + labor')
    expect(at(vehicles, 'serviceList.partsLaborCost')).toBe('Parts + labor {{amount}}')
  })

  it('calls the supply side Supplies wherever it sits beside parts + labor', () => {
    const vehicles = en('vehicles')
    expect(at(vehicles, 'lineItemEditor.suppliesCost')).toBe('Supplies: {{amount}}')
    expect(at(vehicles, 'serviceList.suppliesCost')).toBe('Supplies {{amount}}')
    expect(at(vehicles, 'serviceList.detail.suppliesCost')).toBe('Supplies')
    expect(at(en('forms'), 'service.suppliesTotal')).toBe('Supplies')
  })

  it('drops the labor-only and parts keys nothing reads any more', () => {
    const vehicles = en('vehicles')
    expect(at(vehicles, 'serviceList.laborCost')).toBeUndefined()
    expect(at(vehicles, 'serviceList.detail.labor')).toBeUndefined()
    expect(at(vehicles, 'lineItemEditor.cost')).toBeUndefined()
    expect(at(vehicles, 'lineItemEditor.partsCost')).toBeUndefined()
    expect(at(vehicles, 'serviceList.partsCost')).toBeUndefined()
    expect(at(vehicles, 'serviceList.detail.parts')).toBeUndefined()
    expect(at(en('forms'), 'service.partsSupplies')).toBeUndefined()
  })
})

// #332 F-4: collapsing the line hides the cost box while its text stays in the
// editor. A Number format switch while it's hidden must not bring 1.250 back
// reading as 1250.
describe('LineItemEditor: the cost hidden through a Number format switch', () => {
  afterEach(() => {
    act(() => {
      setActiveDecimalSeparator(null)
    })
  })

  const renderWith = (onChange: React.ComponentProps<typeof LineItemEditor>['onChange']): void => {
    render(
      <LineItemEditor
        item={item}
        index={0}
        partsCost={0}
        vin="V1"
        supplies={[]}
        unitsBySupplyId={new Map()}
        failedInspections={[]}
        onChange={onChange}
        onRemove={vi.fn()}
        categories={['Maintenance']}
      />,
    )
  }
  const costBox = (): HTMLInputElement => screen.getByLabelText('lineItemEditor.costPartsLabor')
  const toggleLine = (): void => {
    fireEvent.click(document.querySelector('.border-b button') as HTMLElement)
  }

  it('typed with its hint up, it comes back reading the new way, and so does the cost sent', () => {
    // 1,250 under a period is 1250 with a "Read as" hint; after the switch to comma it's 1.25.
    const onChange = vi.fn()
    renderWith(onChange)
    fireEvent.change(costBox(), { target: { value: '1,250' } })
    expect(onChange).toHaveBeenLastCalledWith(0, 'cost', 1250)
    toggleLine()
    act(() => {
      setActiveDecimalSeparator('comma')
    })
    toggleLine()

    expect(costBox()).toHaveValue('1,250')
    expect(onChange).toHaveBeenLastCalledWith(0, 'cost', 1.25)
  })

  it('comes back in the new notation, still the same number', () => {
    const onChange = vi.fn()
    renderWith(onChange)
    fireEvent.change(costBox(), { target: { value: '1.250' } })
    expect(onChange).toHaveBeenLastCalledWith(0, 'cost', 1.25)

    toggleLine()
    expect(screen.queryByLabelText('lineItemEditor.costPartsLabor')).not.toBeInTheDocument()
    act(() => {
      setActiveDecimalSeparator('comma')
    })
    toggleLine()

    expect(costBox()).toHaveValue('1,250')
    expect(onChange).toHaveBeenLastCalledWith(0, 'cost', 1.25)
  })
})
