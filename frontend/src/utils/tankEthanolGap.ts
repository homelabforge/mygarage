import type { TFunction } from 'i18next'

/**
 * How long after the fill LiveLink's reading starts, in words (R23): minutes under
 * an hour, whole hours under two days, then whole days, so the 7-day cap never
 * reads as thousands of minutes.
 */
export function tankGapText(minutes: number, t: TFunction): string {
  if (minutes < 60) return t('forms:fuel.tankEthanolGapMinutes', { count: minutes })
  if (minutes < 48 * 60) return t('forms:fuel.tankEthanolGapHours', { count: Math.floor(minutes / 60) })
  return t('forms:fuel.tankEthanolGapDays', { count: Math.floor(minutes / (24 * 60)) })
}
