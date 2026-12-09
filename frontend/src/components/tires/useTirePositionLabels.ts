import { useMemo } from 'react'
import { useTranslation } from 'react-i18next'

import type { MountedPosition, TirePosition } from '../../types/tire'

interface TirePositionLabels {
  /** "Front Left" and so on, or "In storage" for a tire on no corner. */
  labelFor: (position: TirePosition) => string
}

/**
 * The names of the tire corners, for the Tires tab and the tire check.
 *
 * Spelled out as literal t() calls rather than t(`…positions.${p}`):
 * validate-i18n-usage scans for string literals, so a computed key is
 * invisible to it and a typo would ship a raw `tireList.positions.RL` to the
 * user. The Record type keeps the map exhaustive. The chips use these too
 * since #272: "RLI" means nothing to anyone, "Rear Left Inner" does.
 */
export function useTirePositionLabels(): TirePositionLabels {
  const { t } = useTranslation('vehicles')

  // Stable per language, so a caller can memo on it.
  return useMemo(() => {
    const positionLabels: Record<MountedPosition, string> = {
      FL: t('tireList.positions.FL'),
      FR: t('tireList.positions.FR'),
      RL: t('tireList.positions.RL'),
      RR: t('tireList.positions.RR'),
      F: t('tireList.positions.F'),
      R: t('tireList.positions.R'),
      RLO: t('tireList.positions.RLO'),
      RLI: t('tireList.positions.RLI'),
      RRI: t('tireList.positions.RRI'),
      RRO: t('tireList.positions.RRO'),
      SL: t('tireList.positions.SL'),
      SR: t('tireList.positions.SR'),
      ML: t('tireList.positions.ML'),
      MR: t('tireList.positions.MR'),
      SPARE: t('tireList.positions.SPARE'),
    }

    /**
     * A name for a tire's current position, including when it has none.
     *
     * `position` is nullable since v3.3.0, and a stored tire still has to be
     * identifiable in a list, a drawer title and an aria-label. Typed against
     * `MountedPosition` so `positionLabels[null]` cannot type-check anywhere:
     * every caller comes through here and gets the storage wording instead of
     * an `undefined` rendered into the UI.
     */
    const labelFor = (position: TirePosition): string =>
      position ? positionLabels[position] : t('tireList.inStorage')

    return { labelFor }
  }, [t])
}
