import { describe, expect, it, vi } from 'vitest'
import { renderHook } from '@testing-library/react'

import type { MountedPosition } from '../../../types/tire'
import vehiclesEn from '../../../locales/en/vehicles.json'

// t reads the shipped English, so a missing key throws instead of passing on
// the raw key. Same mock as useWheelLayoutText.
vi.mock('react-i18next', () => {
  const t = (key: string): string => {
    const found = key.split('.').reduce<unknown>(
      (node, part) => (node && typeof node === 'object' ? (node as Record<string, unknown>)[part] : undefined),
      vehiclesEn,
    )
    if (typeof found !== 'string') throw new Error(`no English string for ${key}`)
    return found
  }
  const i18n = { language: 'en', changeLanguage: () => Promise.resolve() }
  return { useTranslation: () => ({ t, i18n }) }
})

import { useTirePositionLabels } from '../useTirePositionLabels'

const EXPECTED: Record<MountedPosition, string> = {
  FL: 'Front Left',
  FR: 'Front Right',
  RL: 'Rear Left',
  RR: 'Rear Right',
  F: 'Front',
  R: 'Rear',
  RLO: 'Rear Left Outer',
  RLI: 'Rear Left Inner',
  RRI: 'Rear Right Inner',
  RRO: 'Rear Right Outer',
  SL: 'Left',
  SR: 'Right',
  ML: 'Middle Left',
  MR: 'Middle Right',
  SPARE: 'Spare',
}

describe('useTirePositionLabels', () => {
  it('names every corner in English, the trailer ones included', () => {
    const { result } = renderHook(() => useTirePositionLabels())
    for (const position of Object.keys(EXPECTED) as MountedPosition[]) {
      expect(result.current.labelFor(position)).toBe(EXPECTED[position])
    }
  })
})
