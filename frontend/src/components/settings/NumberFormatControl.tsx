/**
 * Comma or period as the decimal mark, for this person (#332). Lives in Quick
 * Settings, beside Date Format.
 *
 * It's one setting for both directions: what number boxes read and what the
 * app shows. Nothing stored means the language's own mark, and the segment
 * that matches it shows as pressed.
 *
 * Every language gets the choice: a German phone with a US keypad, or an
 * English speaker in Europe, both need the other mark.
 */

import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { toast } from 'sonner'
import { languageToLocale, type DecimalSeparator } from '@/constants/i18n'
import { useDecimalSeparator } from '@/hooks/useDecimalSeparator'
import { useSavePersonalPreference } from '@/hooks/useSavePersonalPreference'
import { formatWithMark, localeDecimalMark } from '@/utils/numberFormatCache'
import { segmentClass } from './choiceStyles'

// Each choice is labelled with what it looks like, in the reader's language.
const SAMPLE = 1234.56
const SAMPLE_OPTIONS: Intl.NumberFormatOptions = { minimumFractionDigits: 2, maximumFractionDigits: 2 }

export default function NumberFormatControl(): React.ReactElement {
  const { t, i18n } = useTranslation('settings')
  const { decimalSeparator: stored } = useDecimalSeparator()
  const save = useSavePersonalPreference()
  // Shows the choice until the save settles.
  const [pending, setPending] = useState<DecimalSeparator | null>(null)
  const [saving, setSaving] = useState(false)
  const locale = languageToLocale(i18n.language)
  const own: DecimalSeparator = localeDecimalMark(locale) === ',' ? 'comma' : 'period'
  const separator = pending ?? stored ?? own

  const choose = async (choice: DecimalSeparator): Promise<void> => {
    setSaving(true)
    setPending(choice)
    try {
      await save('decimal_separator', choice, 'decimal_separator')
      toast.success(t('preferences.numberSaved'))
    } catch {
      toast.error(t('preferences.numberError'))
    } finally {
      // Once the save settles the stored value wins, so a later change elsewhere shows.
      setPending(null)
      setSaving(false)
    }
  }

  const segment = (value: DecimalSeparator): React.ReactElement => (
    <button
      type="button"
      aria-pressed={separator === value}
      disabled={saving}
      onClick={() => void choose(value)}
      className={segmentClass(separator === value, saving)}
    >
      {formatWithMark(SAMPLE, locale, SAMPLE_OPTIONS, value === 'comma' ? ',' : '.')}
    </button>
  )

  return (
    <div>
      <span className="ui-eyebrow mb-2 block">{t('numberFormat.label')}</span>
      <div role="group" aria-label={t('numberFormat.label')} className="flex gap-2">
        {segment('period')}
        {segment('comma')}
      </div>
    </div>
  )
}
