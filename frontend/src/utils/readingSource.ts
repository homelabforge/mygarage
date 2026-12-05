import type { TFunction } from 'i18next'
import type { OdometerSource } from '../types/odometer'

/**
 * Where an odometer or hours reading came from, for the lists and the edit forms.
 *
 * `source` is free text on the backend, so a value this file doesn't know
 * reads as a hand entry. Hours rows use a subset of the odometer sources.
 */

type ReadingKind = 'manual' | 'livelink' | 'webhook' | 'fuel' | 'service_visit' | 'def' | 'tire'

const LABEL_KEYS: Record<ReadingKind, string> = {
  manual: 'common:readingSource.manual',
  livelink: 'common:readingSource.livelink',
  webhook: 'common:readingSource.webhook',
  fuel: 'common:readingSource.fuel',
  service_visit: 'common:readingSource.service_visit',
  def: 'common:readingSource.def',
  tire: 'common:readingSource.tire',
}

// Only these kinds own a reading, so only these get a hint.
const HINT_KEYS: Partial<Record<ReadingKind, string>> = {
  fuel: 'common:readingSource.hint.fuel',
  service_visit: 'common:readingSource.hint.service_visit',
  def: 'common:readingSource.hint.def',
  tire: 'common:readingSource.hint.tire',
}

// The tire rows an edit of the tire event moves. A set fit, a retire or a lone
// dismount has no such edit, so it gets no hint.
const HINTED_TIRE_SOURCES: ReadonlySet<string> = new Set(['tire', 'tire_mount', 'tire_dismount'])

// Keyed by OdometerSource, so a value added to that union won't compile until it's
// placed here. A backend string the union doesn't list just reads as Manual.
const KIND_OF: Record<OdometerSource, ReadingKind> = {
  manual: 'manual',
  livelink: 'livelink',
  webhook: 'webhook',
  fuel: 'fuel',
  def: 'def',
  // The pre-v2.27 spelling of a visit, still in old rows.
  service: 'service_visit',
  service_visit: 'service_visit',
  tire: 'tire',
  tire_mount: 'tire',
  tire_dismount: 'tire',
  tire_retire: 'tire',
  tire_lone_dismount: 'tire',
  tire_rotation: 'tire',
  tire_set: 'tire',
}

function readingKind(source: string): ReadingKind {
  return Object.hasOwn(KIND_OF, source) ? KIND_OF[source as OdometerSource] : 'manual'
}

/** The Source column's label for a reading. */
export function readingSourceLabel(source: string, t: TFunction): string {
  return t(LABEL_KEYS[readingKind(source)])
}

/**
 * The form's line for a reading a record still owns, or null.
 *
 * A rotation or a deleted set's fit keeps its tire source but has no owner
 * left to edit, so `synced` decides, not the source.
 */
export function syncedHint(record: { source: string; synced: boolean }, t: TFunction): string | null {
  if (!record.synced) return null
  const kind = readingKind(record.source)
  if (kind === 'tire' && !HINTED_TIRE_SOURCES.has(record.source)) return null
  const hintKey = HINT_KEYS[kind]
  if (!hintKey) return null
  return t('common:readingSource.syncedHint', { source: t(hintKey) })
}
