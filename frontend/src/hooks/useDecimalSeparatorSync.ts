/**
 * Publishes this person's decimal mark to the formatters and the parser, which
 * live outside React and can't read a hook.
 *
 * Same trick as useDateFormatSync: the formatters run during render and nothing
 * re-renders them when the module value changes, so a change is announced as a
 * language change. The language itself is unchanged.
 */
import { useLayoutEffect } from 'react'
import { useTranslation } from 'react-i18next'
import { setActiveDecimalSeparator } from '../constants/i18n'
import { useDecimalSeparator } from './useDecimalSeparator'

export function useDecimalSeparatorSync(): void {
  const { i18n } = useTranslation()
  const { decimalSeparator } = useDecimalSeparator()

  // Layout effect, so a comma page re-renders before the first paint instead
  // of flashing period numbers.
  useLayoutEffect(() => {
    if (setActiveDecimalSeparator(decimalSeparator)) {
      i18n.emit('languageChanged', i18n.language)
    }
  }, [decimalSeparator, i18n])
}
