/**
 * RecurrenceFields keeps the distance box's text while the box is hidden: the
 * vehicle can stop tracking distance with the form open (#332 review R2-H1). A
 * Number format switch then must still move that text to the new notation.
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { useState } from 'react'
import { act, fireEvent, screen } from '@testing-library/react'
import { render } from '../../__tests__/test-utils'
import { setActiveDecimalSeparator } from '@/constants/i18n'
import RecurrenceFields from '../RecurrenceFields'
import type { RecurrenceDraft } from '../../types/reminder'

vi.mock('react-i18next', () => {
  const i18n = { language: 'en', changeLanguage: () => Promise.resolve() }
  return {
    useTranslation: () => ({ t: (key: string) => key, i18n }),
    Trans: ({ children }: { children: React.ReactNode }) => children,
    initReactI18next: { type: '3rdParty', init: () => {} },
  }
})
vi.mock('../../hooks/useUnitPreference', async () => {
  const { METRIC_UNITS: units } = await import('../../__tests__/factories')
  const unitPreference = () => ({ system: 'metric', showBoth: false, gallonStandard: 'us', units })
  return { useUnitPreference: unitPreference, useAccountUnitPreference: unitPreference }
})

const EMPTY: RecurrenceDraft = {}

// Every value the fields send out, so a test can tell a switch sent nothing.
const sent = vi.fn()

function Form({ tracks }: { tracks: boolean }): React.ReactElement {
  const [value, setValue] = useState<RecurrenceDraft>(EMPTY)
  const onChange = (next: RecurrenceDraft): void => {
    sent(next)
    setValue(next)
  }
  return (
    <>
      <RecurrenceFields idPrefix="r" value={value} onChange={onChange} tracksDistance={tracks} tracksHours={tracks} />
      <output>{`${value.interval_km} km, ${value.interval_hours} h`}</output>
    </>
  )
}

const km = () => document.getElementById('r-interval-km') as HTMLInputElement | null
const hours = () => document.getElementById('r-interval-hours') as HTMLInputElement | null
const held = () => screen.getByRole('status').textContent
const hideSwitchShow = (view: ReturnType<typeof render>): void => {
  view.rerender(<Form tracks={false} />)
  expect(km()).toBeNull()
  expect(hours()).toBeNull()
  act(() => {
    setActiveDecimalSeparator('comma')
  })
  view.rerender(<Form tracks />)
}

afterEach(() => {
  act(() => {
    setActiveDecimalSeparator(null)
  })
  sent.mockClear()
})

describe('RecurrenceFields: boxes a refresh hid', () => {
  it('come back in the new notation, the same numbers', () => {
    const view = render(<Form tracks />)
    fireEvent.change(km() as HTMLInputElement, { target: { value: '1.250' } })
    fireEvent.change(hours() as HTMLInputElement, { target: { value: '12.5' } })
    expect(held()).toBe('1.25 km, 12.5 h')
    hideSwitchShow(view)

    expect(km()).toHaveValue('1,250')
    expect(hours()).toHaveValue('12,5')
    expect(held()).toBe('1.25 km, 12.5 h')
  })

  it('send nothing out when their numbers read the same after the switch', () => {
    const view = render(<Form tracks />)
    fireEvent.change(km() as HTMLInputElement, { target: { value: '1.250' } })
    fireEvent.change(hours() as HTMLInputElement, { target: { value: '12.5' } })
    sent.mockClear()
    hideSwitchShow(view)

    expect(km()).toHaveValue('1,250')
    expect(sent).not.toHaveBeenCalled()
  })

  it('text the hint was up for is read the new way, and its number goes out again', () => {
    const view = render(<Form tracks />)
    // Read as 1250 under a period, with the hint up.
    fireEvent.change(km() as HTMLInputElement, { target: { value: '1,250' } })
    fireEvent.change(hours() as HTMLInputElement, { target: { value: '2,500' } })
    expect(held()).toBe('1250 km, 2500 h')
    hideSwitchShow(view)

    expect(km()).toHaveValue('1,250')
    expect(hours()).toHaveValue('2,500')
    expect(held()).toBe('1.25 km, 2.5 h')
  })
})
