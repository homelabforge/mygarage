import { describe, expect, it } from 'vitest'
import i18next, { type TFunction } from 'i18next'
import commonEn from '../../locales/en/common.json'
import { readingSourceLabel, syncedHint } from '../readingSource'

// The shipped English bundle through a real i18next instance, bound to
// 'vehicles' like the lists, so a key that isn't namespace-qualified can't
// resolve by accident.
const english = async (): Promise<TFunction> => {
  const instance = i18next.createInstance()
  await instance.init({
    lng: 'en',
    ns: ['common', 'vehicles'],
    defaultNS: 'vehicles',
    resources: { en: { common: commonEn, vehicles: {} } },
    interpolation: { escapeValue: false },
  })
  return instance.t
}

describe('readingSourceLabel', () => {
  it.each([
    ['manual', 'Manual'],
    ['livelink', 'LiveLink'],
    ['webhook', 'Webhook'],
    ['fuel', 'Fill-up'],
    ['service_visit', 'Service'],
    // The pre-v2.27 spelling still sits in old rows.
    ['service', 'Service'],
    ['def', 'DEF purchase'],
    ['tire', 'Tire'],
    ['tire_mount', 'Tire'],
    ['tire_rotation', 'Tire'],
    ['tire_set', 'Tire'],
    ['something_new', 'Manual'],
  ])('calls a %s row %s', async (source, label) => {
    expect(readingSourceLabel(source, await english())).toBe(label)
  })
})

describe('syncedHint', () => {
  it.each([
    ['fuel', 'Synced from a fill-up. Editing the fill-up updates this reading.'],
    ['service_visit', 'Synced from a service visit. Editing the service visit updates this reading.'],
    ['service', 'Synced from a service visit. Editing the service visit updates this reading.'],
    ['def', 'Synced from a DEF purchase. Editing the DEF purchase updates this reading.'],
    ['tire', 'Synced from a tire event. Editing the tire event updates this reading.'],
    ['tire_mount', 'Synced from a tire event. Editing the tire event updates this reading.'],
    ['tire_dismount', 'Synced from a tire event. Editing the tire event updates this reading.'],
  ])('names the %s that owns the row', async (source, hint) => {
    expect(syncedHint({ source, synced: true }, await english())).toBe(hint)
  })

  it.each([
    // Nothing owns a hand entry.
    ['manual', false],
    // A rotation, or a deleted set's fit, has a tire source but nothing to edit.
    ['tire_rotation', false],
    ['tire_set', false],
    ['fuel', false],
    // No owner kind to name, so no hint even if the flag says synced.
    ['livelink', true],
    // Owned, but no edit of a set fit, retire or lone dismount moves the row.
    ['tire_set', true],
    ['tire_retire', true],
    ['tire_lone_dismount', true],
  ])('says nothing for a %s row with synced=%s', async (source, synced) => {
    expect(syncedHint({ source, synced }, await english())).toBeNull()
  })
})
