/**
 * The fraction digits of the user's currency, for money boxes: 2 for dollars, 0 for yen.
 */
import { useMemo } from 'react'
import { useCurrencyPreference } from './useCurrencyPreference'
import { currencyFractionDigits } from '../utils/currency'

export function useCurrencyDigits(): number {
  const { currencyCode, locale } = useCurrencyPreference()
  return useMemo(() => currencyFractionDigits(currencyCode, locale), [currencyCode, locale])
}
