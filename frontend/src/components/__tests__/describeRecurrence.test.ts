import { describe, expect, it } from 'vitest'
import i18next, { type TFunction } from 'i18next'
import formsEn from '../../locales/en/forms.json'
import { describeRecurrence } from '../RecurrenceFields'

// The shipped English bundle through a real i18next instance. Save as pack
// hands over its 'vehicles' t and the reminder list a 'forms' one, so the
// helper's keys have to resolve from either (the t mock would echo any key).
const english = async (ns: 'vehicles' | 'forms'): Promise<TFunction> => {
  const instance = i18next.createInstance()
  await instance.init({
    lng: 'en',
    ns: ['forms', 'vehicles'],
    defaultNS: ns,
    resources: { en: { forms: formsEn, vehicles: {} } },
    interpolation: { escapeValue: false },
  })
  return instance.t
}

describe('describeRecurrence', () => {
  it.each(['vehicles', 'forms'] as const)('reads the short intervals with a %s t', async (ns) => {
    const t = await english(ns)
    const rule = { interval_km: 8000, interval_months: 12, interval_days: 10, interval_hours: 50 }
    expect(describeRecurrence(rule, (km) => `${km} km`, t)).toBe('8000 km / 12 mo / 10 d / 50 hr')
  })
})
