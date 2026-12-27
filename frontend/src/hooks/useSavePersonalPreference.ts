/**
 * Save one of this person's display preferences: to the account when signed
 * in (`PUT /auth/me`, whose reply gives the user that field, then a reload), or to this
 * browser when there is no account (auth mode none). Null clears one that can
 * be unset, so it goes back to its default.
 *
 * A signed-in save also writes a new value (the time and a random part) to
 * `PERSONAL_PREFS_SAVED_KEY`. The real `storage` event only reaches the
 * browser's other tabs, and AuthContext there reloads the user, so they show
 * the change without a page reload.
 *
 * The browser write is announced with a `storage` event, since the real one
 * only reaches OTHER tabs and readers such as `useTimeFormat` listen for it. It
 * carries what a real one does: the key keeps unrelated listeners (the
 * unit-preference store) from re-reading on every change, and without the new
 * value and storage area a storage-syncing listener (TanStack Query Devtools)
 * reads it as a removal and deletes the value just written.
 */

import { useCallback } from 'react'
import { useAuth } from '@/contexts/AuthContext'
import api from '@/services/api'
import type { components } from '@/types/api.generated'
import { PERSONAL_PREFS_SAVED_KEY } from '@/utils/personalPrefsPing'

type User = components['schemas']['UserResponse']

/** The `PUT /auth/me` fields a display preference is saved as. */
export type PersonalPreferenceField =
  | 'time_format'
  | 'date_format'
  | 'decimal_separator'
  | 'language'
  | 'currency_code'
  | 'dashboard_sort'
  | 'country'
  | 'inspection_auto_schedule'

/** The ones null can clear: nullable on the account. The rest 422 on null. */
export type ClearablePreferenceField = 'decimal_separator'

export interface SavePersonalPreference {
  (field: ClearablePreferenceField, value: string | null, storageKey: string): Promise<void>
  (field: PersonalPreferenceField, value: string, storageKey: string): Promise<void>
}

// The time plus a random part, so no two saves write the same value, even from
// two tabs in one millisecond (the same value again fires no event).
// getRandomValues, because randomUUID only exists over HTTPS.
function pingValue(): string {
  const noise = crypto.getRandomValues(new Uint32Array(1))[0]
  return `${Date.now()}-${noise.toString(36)}`
}

export function useSavePersonalPreference(): SavePersonalPreference {
  const { isAuthenticated, refreshUser, applySaved } = useAuth()
  return useCallback(
    async (field: PersonalPreferenceField, value: string | null, storageKey: string): Promise<void> => {
      if (isAuthenticated) {
        const response = await api.put<User>('/auth/me', { [field]: value })
        // The saved field from the reply, so every reader moves even if the reload fails.
        applySaved(response.data, field)
        // Tell the other tabs before our own reload, so a reload that fails here
        // still reaches them. The server has the value already.
        try {
          localStorage.setItem(PERSONAL_PREFS_SAVED_KEY, pingValue())
        } catch {
          // Storage blocked: the other tabs catch up on their next reload.
        }
        await refreshUser()
        return
      }
      // A cleared one is removed, and its event says so with a null, like a real removal.
      if (value === null) localStorage.removeItem(storageKey)
      else localStorage.setItem(storageKey, value)
      window.dispatchEvent(
        new StorageEvent('storage', { key: storageKey, newValue: value, storageArea: localStorage })
      )
    },
    [isAuthenticated, refreshUser, applySaved]
  )
}
