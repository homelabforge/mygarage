import { describe, expect, it, vi } from 'vitest'
import { renderHook } from '@testing-library/react'

import type { MountedPosition } from '../../../types/tire'

// t reads the shipped English, so a missing key throws instead of passing on
// the raw key.
vi.mock('react-i18next', async () => (await import('@/__tests__/i18nEn')).reactI18nextEn({ strict: true }))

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
