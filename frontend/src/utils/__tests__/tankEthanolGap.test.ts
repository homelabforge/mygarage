/**
 * The gap in the LiveLink offer (R23): minutes under an hour, whole hours under
 * 48, days from there on. Read in the shipped English.
 */
import { describe, expect, it } from 'vitest'
import type { TFunction } from 'i18next'
import { enT } from '@/__tests__/i18nEn'
import { tankGapText } from '../tankEthanolGap'

const t = enT('forms', { strict: true }) as unknown as TFunction

describe('tankGapText', () => {
  it.each([
    [0, '0 min'],
    [59, '59 min'],
    [60, '1 h'],
    [125, '2 h'],
    [2879, '47 h'],
    [2880, '2 days'],
    [10079, '6 days'],
  ])('%i minutes reads "%s"', (minutes, words) => {
    expect(tankGapText(minutes, t)).toBe(words)
  })
})
