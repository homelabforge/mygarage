import type { TFunction } from 'i18next'

import type { SelectOption } from '@/components/ui'
import type { TankContents } from '@/types/livelink'

/**
 * What a preset sensor's tank can hold, as the Add sensor form and each
 * sensor's block offer it. Keyed by the generated union, so a value the server
 * adds fails tsc here until it has words.
 */

export const TANK_CONTENTS_TEXT: Readonly<Record<TankContents, { readonly labelKey: string }>> = {
  propane: { labelKey: 'settings:integrations.tankContentsNames.propane' },
  fresh_water: { labelKey: 'settings:integrations.tankContentsNames.fresh_water' },
  grey_water: { labelKey: 'settings:integrations.tankContentsNames.grey_water' },
  black_water: { labelKey: 'settings:integrations.tankContentsNames.black_water' },
}

/** The preset's contents as select options, in the order it offers them. */
export function tankContentsOptions(offered: readonly TankContents[], t: TFunction): SelectOption[] {
  return offered.map((contents) => ({ value: contents, label: t(TANK_CONTENTS_TEXT[contents].labelKey) }))
}

/** A select's value back as one of the offered contents, or undefined for anything else. */
export function offeredContents(offered: readonly TankContents[], value: string): TankContents | undefined {
  return offered.find((contents) => contents === value)
}
