/**
 * Hook to access the user's decimal mark preference (#332).
 *
 * Read through `usePersonalPreference`: the account's value when signed in,
 * else this browser's copy, else null, which means the language's own mark.
 */

import { asDecimalSeparator, type DecimalSeparator } from '@/constants/i18n'
import { usePersonalPreference } from './usePersonalPreference'

export type { DecimalSeparator }

/**
 * Get the user's decimal mark preference from AuthContext or localStorage.
 *
 * @returns Object containing decimalSeparator ('period' | 'comma' | null)
 */
export function useDecimalSeparator(): { decimalSeparator: DecimalSeparator | null } {
  return {
    decimalSeparator: usePersonalPreference('decimal_separator', 'decimal_separator', asDecimalSeparator),
  }
}
