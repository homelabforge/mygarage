/**
 * The description list offers what the household typed before (#320): their
 * own rows first, then the built-ins they haven't already typed some way.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, fireEvent, within } from '@testing-library/react'
import type { ReactElement, ReactNode } from 'react'
import { render } from '../../__tests__/test-utils'
import type { ServiceVisitFormLineItem } from '../../types/serviceVisit'

// Real German labels for two built-ins, so the fold is tested on an ß.
vi.mock('react-i18next', () => {
  const GERMAN: Record<string, string> = {
    'lineItemEditor.misc.suggestions.bumperReplacement': 'Stoßstangenwechsel',
    'lineItemEditor.misc.suggestions.fenderReplacement': 'Kotflügelwechsel',
  }
  const t = (key: string): string => GERMAN[key] ?? key
  const i18n = { language: 'de', changeLanguage: () => Promise.resolve() }
  return {
    useTranslation: () => ({ t, i18n }),
    Trans: ({ children }: { children: ReactNode }) => children,
    initReactI18next: { type: '3rdParty', init: () => {} },
  }
})
vi.mock('../../hooks/useCurrencyPreference', () => ({
  useCurrencyPreference: () => ({ formatCurrency: (n: number) => `$${n}` }),
}))
vi.mock('../../hooks/useReminders', () => ({
  useMaintenanceTypes: () => ({ data: [] }),
}))

import LineItemEditor from '../LineItemEditor'

const onChange = vi.fn()

const ITEM: ServiceVisitFormLineItem = {
  tempId: -1,
  description: '',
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

const OIL = 'lineItemEditor.misc.suggestions.oilChange'
const ROTATION = 'lineItemEditor.misc.suggestions.tireRotation'
// Maintenance has 27 built-ins.
const MAINTENANCE_BUILT_INS = 27

function editor(remembered: string[], item: Partial<ServiceVisitFormLineItem> = {}): ReactElement {
  return (
    <LineItemEditor
      item={{ ...ITEM, ...item }}
      index={0}
      vin="V1"
      supplies={[]}
      unitsBySupplyId={new Map()}
      failedInspections={[]}
      onChange={onChange}
      onRemove={vi.fn()}
      categories={['Maintenance', 'Collision']}
      rememberedDescriptions={remembered}
    />
  )
}

const description = (): HTMLInputElement =>
  screen.getByLabelText(/lineItemEditor\.misc\.descriptionLabel/) as HTMLInputElement

/** Focus the box and read the rows it offers, top to bottom. */
function openRows(): string[] {
  fireEvent.focus(description())
  const list = screen.queryByRole('listbox')
  return list ? within(list).getAllByRole('option').map((o) => o.textContent ?? '') : []
}

beforeEach(() => {
  vi.clearAllMocks()
})

describe('LineItemEditor remembered descriptions (#320)', () => {
  it('puts what you typed before above the built-ins', () => {
    render(editor(['Valve adjustment', 'Diff service']))
    const rows = openRows()
    expect(rows.slice(0, 3)).toEqual(['Valve adjustment', 'Diff service', OIL])
  })

  it('marks only the remembered rows', () => {
    render(editor(['Valve adjustment']))
    fireEvent.focus(description())
    const [mine, builtIn] = within(screen.getByRole('listbox')).getAllByRole('option')
    expect(mine.querySelector('svg[aria-hidden="true"]')).not.toBeNull()
    expect(builtIn.querySelector('svg')).toBeNull()
  })

  it('a built-in you typed in another case is offered once, the way you typed it', () => {
    render(editor(['stoßstangenWECHSEL'], { category: 'Collision' }))
    const rows = openRows()
    expect(rows[0]).toBe('stoßstangenWECHSEL')
    expect(rows).not.toContain('Stoßstangenwechsel')
    expect(rows).toContain('Kotflügelwechsel')
  })

  it('ß and ss are one row, and either finds it', () => {
    // The backend merges them, so the list must too, or a row the backend spelled
    // STOSS hides from "stoß". One fold for the dedupe and the filter.
    render(editor(['STOSSSTANGENWECHSEL'], { category: 'Collision', description: 'stoß' }))
    expect(openRows()).toEqual(['STOSSSTANGENWECHSEL'])
  })

  it("reads a PDF's ligature or a decomposed accent as what you type", () => {
    // What the invoice reader saved: "\ufb01" for fi, e plus a combining accent.
    const mine = ['Air \ufb01lter', 'Cafe\u0301 wash']
    const { rerender } = render(editor(mine, { description: 'air fi' }))
    expect(openRows()).toEqual(['Air \ufb01lter'])
    rerender(editor(mine, { description: 'caf\u00e9' }))
    expect(openRows()).toEqual(['Cafe\u0301 wash'])
  })

  it('the filter reads remembered rows like built-ins, case and spacing aside', () => {
    render(editor(['Valve adjustment', 'Diff service'], { description: 'VALVE  ADJ' }))
    expect(openRows()).toEqual(['Valve adjustment'])
  })

  it('no longer stops at 8 rows, so the built-ins are still there below yours', () => {
    const mine = Array.from({ length: 10 }, (_, n) => `My job ${n}`)
    render(editor(mine))
    const rows = openRows()
    expect(rows).toHaveLength(mine.length + MAINTENANCE_BUILT_INS)
    expect(rows.slice(0, 10)).toEqual(mine)
    expect(rows).toContain(OIL)
  })

  it('offers nothing before a category is picked', () => {
    render(editor(['Valve adjustment'], { category: '' }))
    expect(openRows()).toEqual([])
  })

  it('rows arriving under an open list drop the highlight, so Enter never picks a row that moved', () => {
    // The fetch lands after the list is up: Tire Rotation was highlighted at
    // index 1, and the same index is Oil Change once a remembered row is on top.
    const { rerender } = render(editor([]))
    fireEvent.focus(description())
    fireEvent.keyDown(description(), { key: 'ArrowDown' })
    fireEvent.keyDown(description(), { key: 'ArrowDown' })
    expect(description()).toHaveAttribute('aria-activedescendant', screen.getByRole('option', { name: ROTATION }).id)

    rerender(editor(['Valve adjustment']))
    expect(within(screen.getByRole('listbox')).getAllByRole('option')[0]).toHaveTextContent('Valve adjustment')
    expect(description()).not.toHaveAttribute('aria-activedescendant')
    fireEvent.keyDown(description(), { key: 'Enter' })
    expect(onChange).not.toHaveBeenCalled()
  })
})
